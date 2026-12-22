# GIF adapter runtime

The adapter imports the inspected source project file `core/gif_builder.py` and calls `GIFBuilder(width, height, fps)`, `add_frame(frame)`, and `save(path, num_colors, optimize_for_emoji, remove_duplicates)`. The source project's LICENSE.txt identifies Apache-2.0. `requirements.txt` declares Pillow, imageio, imageio-ffmpeg and numpy. The current local environment has Pillow but does not have numpy or imageio, so only inspection ran. Provide source frames through an explicit manifest. No media or third-party implementation is bundled.
