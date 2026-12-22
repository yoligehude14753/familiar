# Clip builder interface

`scripts/long_video.py` loads `parse_srt`, `tc`, `wrap`, `build_clip` and the layout constants from `scripts/source_build.py` (vendored copy of the self-made b2-long-video-clips `output/build.py`, sha256 fc05a30761c801546c6f2d94fcf2ec35aaf19e31c92b0d468111ae42fc818572, only the fictional channel name in the clip list header removed). Plan mode derives padded ranges with source `PAD=0.2`. Cut mode stream-copies each range with ffmpeg and writes per-clip SRT. Render mode calls source `build_clip` and needs ffmpeg with drawtext.
