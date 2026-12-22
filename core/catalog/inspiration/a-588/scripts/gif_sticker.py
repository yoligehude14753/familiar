#!/usr/bin/env python3
# Inspect a real GIF or encode an authorized frame sequence with the existing GIFBuilder.
# Run: python3 scripts/gif_sticker.py inspect FILE --size 128 --max-bytes 204800
# Needs Pillow for inspection, plus the source project, numpy and imageio for encoding.
import argparse
import importlib.util
import json
from pathlib import Path
from PIL import Image, ImageChops, ImageStat


def inspect(path, size, max_bytes):
    with Image.open(path) as image:
        if image.format != 'GIF':
            raise ValueError('Expected GIF input')
        frames, durations = [], []
        loop = image.info.get('loop')
        for i in range(image.n_frames):
            image.seek(i)
            frames.append(image.convert('RGB').copy())
            durations.append(image.info.get('duration', 0))
        seam = ImageStat.Stat(ImageChops.difference(frames[-1], frames[0])).mean
        checks = {
            'dimensions': image.size == (size, size),
            'byte_limit': path.stat().st_size <= max_bytes,
            'animated': len(frames) > 1,
            'positive_frame_delays': all(d > 0 for d in durations),
            'infinite_loop': loop == 0,
        }
        return {'operation': 'inspect_existing_gif', 'bytes': path.stat().st_size,
                'dimensions': list(image.size), 'frames': len(frames),
                'durations_ms': durations, 'duration_ms': sum(durations), 'loop': loop,
                'seam_mean_absolute_rgb_difference': sum(seam) / len(seam),
                'checks': checks, 'technical_pass': all(checks.values()),
                'visual_loop_acceptance': 'requires continuous human playback review',
                'new_generation': False, 'familiar_run': False}


def encode(args):
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    paths = [(args.manifest.parent / p).resolve() for p in manifest['frames']]
    if len(paths) < 2 or not all(p.is_file() for p in paths):
        raise ValueError('Need at least two existing authorized frame files')
    # Exact source interface inspected in core/gif_builder.py, not a replacement renderer.
    module_path = args.source / 'core' / 'gif_builder.py'
    spec = importlib.util.spec_from_file_location('source_gif_builder', module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    builder = module.GIFBuilder(width=args.size, height=args.size, fps=args.fps)
    for path in paths:
        with Image.open(path) as frame:
            builder.add_frame(frame.copy())
    builder.save(args.output, num_colors=args.colors, optimize_for_emoji=args.size <= 128,
                 remove_duplicates=False)
    result = inspect(args.output, args.size, args.max_bytes)
    result.update(operation='encode_authorized_frames', new_generation=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    check = commands.add_parser('inspect')
    check.add_argument('file', type=Path)
    build = commands.add_parser('encode')
    build.add_argument('--source', type=Path, required=True)
    build.add_argument('--manifest', type=Path, required=True)
    build.add_argument('--output', type=Path, required=True)
    build.add_argument('--fps', type=int, default=15)
    build.add_argument('--colors', type=int, default=128)
    for command in [check, build]:
        command.add_argument('--size', type=int, required=True)
        command.add_argument('--max-bytes', type=int, required=True)
    args = parser.parse_args()
    try:
        if args.size <= 0 or args.max_bytes <= 0:
            raise ValueError('Size and byte limit must be positive')
        if args.command == 'encode' and (not 1 <= args.fps <= 50 or not 8 <= args.colors <= 256):
            raise ValueError('Use 1..50 fps and 8..256 colors')
        result = inspect(args.file, args.size, args.max_bytes) if args.command == 'inspect' else encode(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['technical_pass'] else 1
    except (OSError, ValueError, KeyError, ImportError) as error:
        print(json.dumps({'operation': args.command, 'error': str(error), 'familiar_run': False}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
