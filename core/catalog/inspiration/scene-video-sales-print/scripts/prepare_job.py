# Prepare a real 3D-print job up to the confirmation point: check the model, slice it, read slicer status.
# Run: python3 -I scripts/prepare_job.py --request fixtures/print-request.json [--slice --out-dir DIR]
# Slicing needs BambuStudio.app with its bundled BBL presets. Never contacts or submits to a printer.
import argparse
import hashlib
import json
import re
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = Path('/Applications/BambuStudio.app')
DEVICE_BLOCKERS = ['No printer device or verified job protocol is configured on this machine',
                   'Submission needs a separate confirmation of this exact job after a device is chosen']


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def stl_bounds(path):
    """Read a binary STL without third-party libraries and return its axis extents in file units."""
    data = path.read_bytes()
    if len(data) < 84:
        raise ValueError('STL is truncated')
    count = struct.unpack_from('<I', data, 80)[0]
    if 84 + count * 50 != len(data):
        raise ValueError('Only binary STL with a consistent triangle count is supported')
    lo, hi = [float('inf')] * 3, [float('-inf')] * 3
    for i in range(count):
        values = struct.unpack_from('<12f', data, 84 + i * 50)
        for k in range(3):
            xyz = values[3 + k * 3: 6 + k * 3]
            for axis in range(3):
                lo[axis] = min(lo[axis], xyz[axis])
                hi[axis] = max(hi[axis], xyz[axis])
    return count, [round(hi[a] - lo[a], 3) for a in range(3)]


def prepare(request, root=ROOT):
    missing = [key for key in ('model', 'unit', 'printer_model', 'material', 'slicer_profile', 'authorization_scope')
               if not isinstance(request.get(key), str) or not request[key].strip()]
    if missing:
        raise ValueError('Missing print preparation fields: ' + ', '.join(missing))
    model = Path(request['model'])
    if model.is_absolute() or '..' in model.parts:
        raise ValueError('Model must be package-relative')
    path = (root / model).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('Model is missing or outside package')
    if path.suffix.lower() not in ('.stl', '.3mf', '.step', '.stp', '.gcode'):
        raise ValueError('Unsupported model container')
    if request['unit'] not in ('mm', 'inch'):
        raise ValueError('Model unit must be explicit: mm or inch')
    record = {'stage': 'prepared_for_review', 'model': model.as_posix(), 'model_sha256': sha256(path),
              'model_bytes': path.stat().st_size, 'unit': request['unit'],
              'printer_model': request['printer_model'], 'material': request['material'],
              'slicer_profile': request['slicer_profile'], 'authorization_scope': request['authorization_scope'],
              'geometry_checked': False, 'sliced': False, 'submitted': False, 'device_status': 'unknown',
              'execution_blockers': list(DEVICE_BLOCKERS)}
    if path.suffix.lower() == '.stl':
        triangles, extents = stl_bounds(path)
        record.update(geometry_checked=True, triangles=triangles, extents=extents)
        expected = request.get('expected_model_bounds_mm')
        if expected:
            record['extents_match_request'] = all(abs(a - b) <= 0.05 for a, b in zip(extents, expected))
    return record


def flatten(profiles, kind, name):
    chain, current = [], name
    while current:
        preset = profiles / kind / f'{current}.json'
        if not preset.is_file():
            raise ValueError(f'Slicer preset not found: {kind}/{current}')
        data = json.loads(preset.read_text(encoding='utf-8'))
        chain.append(data)
        current = data.get('inherits')
    merged = {}
    for data in reversed(chain):
        merged.update(data)
    merged.pop('inherits', None)
    merged.update(name=name, **{'from': 'system', 'instantiation': 'true'})
    return merged


def read_slice_status(project):
    """Status as the slicer recorded it inside the 3MF, not a device status."""
    with zipfile.ZipFile(project) as archive:
        info = ET.fromstring(archive.read('Metadata/slice_info.config'))
        gcode = archive.read('Metadata/plate_1.gcode').decode('utf-8', 'replace')
        md5 = archive.read('Metadata/plate_1.gcode.md5').decode().strip()
    plate = info.find('plate')
    meta = {m.get('key'): m.get('value') for m in plate.findall('metadata')}
    filament = plate.find('filament')
    head = {}
    for key in ('model printing time', 'total layer number', 'max_z_height'):
        m = re.search(r'^; ' + re.escape(key) + r'\s*:\s*(.+)$', gcode, re.M)
        head[key] = m.group(1).strip() if m else None
    config = {}
    for key in ('printer_model', 'filament_type', 'nozzle_diameter', 'curr_bed_type', 'enable_support', 'layer_height'):
        m = re.search(r'^; ' + re.escape(key) + r' = (.*)$', gcode, re.M)
        config[key] = m.group(1).strip() if m else None
    return {'client_version': info.find("header/header_item[@key='X-BBL-Client-Version']").get('value'),
            'prediction_s': int(meta['prediction']), 'weight_g': float(meta['weight']),
            'outside_plate': meta['outside'] == 'true', 'support_used': meta['support_used'] == 'true',
            'filament': {'type': filament.get('type'), 'used_g': float(filament.get('used_g')),
                         'used_m': float(filament.get('used_m'))},
            'warnings': [w.get('msg') for w in plate.findall('warning')],
            'gcode_md5_matches': hashlib.md5(gcode.encode('utf-8')).hexdigest().upper() == md5.upper()
            or hashlib.md5(gcode.encode('utf-8')).hexdigest() == md5,
            'gcode_header': head, 'gcode_config': config}


def slice_job(request, out_dir, app=APP, root=ROOT):
    record = prepare(request, root)
    slicer = app / 'Contents/MacOS/BambuStudio'
    profiles = app / 'Contents/Resources/profiles/BBL'
    if not slicer.is_file():
        raise ValueError(f'Slicer not found: {slicer}')
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    settings = {}
    for kind, name in (('machine', request['printer_model']), ('process', request['slicer_profile']),
                       ('filament', request['material'])):
        data = flatten(profiles, kind, name)
        if kind == 'process' and request.get('build_plate'):
            data['curr_bed_type'] = request['build_plate']
        if kind == 'process' and request.get('supports') == 'off':
            data['enable_support'] = '0'
        settings[kind] = out / f'{kind}.json'
        settings[kind].write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    slice_dir = out / 'slice'
    cmd = [str(slicer), '--debug', '1', '--orient', '0', '--arrange', '1',
           '--load-settings', f"{settings['machine']};{settings['process']}",
           '--load-filaments', str(settings['filament']), '--slice', '0', '--outputdir', str(slice_dir),
           '--export-3mf', 'job.3mf', str((root / request['model']).resolve())]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=out, encoding="utf-8", errors="replace")
    (out / 'slicer.log').write_text(proc.stdout + proc.stderr, encoding='utf-8')
    record['slicer_exit_code'] = proc.returncode
    project = slice_dir / 'job.3mf'
    if proc.returncode != 0 or not project.is_file():
        record['stage'] = 'slice_failed'
        return record
    bare = slice_dir / 'plate_1.gcode'
    if bare.is_file():
        bare.unlink()  # identical G-code stays embedded in job.3mf
    record.update(stage='sliced_awaiting_confirmation', sliced=True, project_3mf=project.name,
                  project_3mf_sha256=sha256(project), slice_status=read_slice_status(project),
                  confirmation_needed={'model_sha256': record['model_sha256'], 'printer': request['printer_model'],
                                       'material': request['material'], 'process': request['slicer_profile'],
                                       'plate': request.get('build_plate')})
    return record


def main():
    parser = argparse.ArgumentParser(description='Prepare and optionally slice a print job. Never submits to a device.')
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--slice', action='store_true', help='slice with the local BambuStudio CLI')
    parser.add_argument('--out-dir', type=Path, help='directory for slicer outputs, required with --slice')
    parser.add_argument('--app', type=Path, default=APP)
    args = parser.parse_args()
    try:
        if args.request.is_absolute() or '..' in args.request.parts:
            raise ValueError('Request must be package-relative')
        path = (ROOT / args.request).resolve()
        if not path.is_relative_to(ROOT):
            raise ValueError('Request leaves package')
        request = json.loads(path.read_text(encoding="utf-8"))
        if args.slice:
            if not args.out_dir:
                raise ValueError('--out-dir is required with --slice')
            record = slice_job(request, args.out_dir, args.app)
        else:
            record = prepare(request)
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if record['stage'] != 'slice_failed' else 1
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print(json.dumps({'stage': 'blocked', 'submitted': False, 'device_status': 'unknown', 'error': str(exc)}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
