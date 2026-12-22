# Inspect a decided montage through the existing H3 HyperFrames source interface.
# Run: python3 -I scripts/h3_edit.py --helper /path/to/hyperframes_edit.py --manifest inputs/edit.json
# Requires ffprobe. Read-only: never calls prepare, check, render or normalize audio.
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def inspect(helper, manifest_path):
    spec = importlib.util.spec_from_file_location('inspiration_h3_source', helper)
    if spec is None or spec.loader is None:
        raise ValueError('Cannot load configured H3 helper')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    manifest = module.load_manifest(manifest_path)
    transition = float(manifest.get('transition_duration', 0.5))
    if not 0.1 <= transition <= 1.5:
        raise ValueError('transition_duration must be 0.1 to 1.5 seconds')
    clips, duration = module.build_clips(manifest, manifest_path, transition)
    return {'stage': 'source_bounds_checked', 'rendered': False,
            'acceptance': 'not_evaluated', 'duration_seconds': duration,
            'clips': [{'source': str(clip.source), 'source_in': clip.media_start,
                       'duration': clip.duration, 'timeline_start': clip.start,
                       'has_audio': clip.has_audio} for clip in clips]}


def main():
    parser = argparse.ArgumentParser(description='Read-only montage bounds adapter, not a semantic editor')
    parser.add_argument('--helper', type=Path, default=os.environ.get('H3_HYPERFRAMES_EDIT'))
    parser.add_argument('--manifest', type=Path, required=True)
    args = parser.parse_args()
    try:
        if not args.helper or not args.helper.is_file():
            raise ValueError('Set --helper or H3_HYPERFRAMES_EDIT to the inspected source')
        if args.manifest.is_absolute() or '..' in args.manifest.parts:
            raise ValueError('Manifest must be package-relative')
        manifest = (ROOT / args.manifest).resolve()
        if not manifest.is_relative_to(ROOT) or not manifest.is_file():
            raise ValueError('Manifest is missing or leaves package')
        data = json.loads(manifest.read_text(encoding="utf-8"))
        # All media stay local to this task package. H3 receives original paths.
        for value in [r.get('path') for r in data.get('clips', [])] + ([data['bgm']] if data.get('bgm') else []):
            path = Path(value)
            if path.is_absolute() or '..' in path.parts or not (manifest.parent / path).resolve().is_relative_to(ROOT):
                raise ValueError('Media paths must remain inside the package')
        print(json.dumps(inspect(args.helper.resolve(), manifest), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'stage': 'blocked', 'rendered': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
