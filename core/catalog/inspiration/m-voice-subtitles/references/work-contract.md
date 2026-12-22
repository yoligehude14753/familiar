# Work contract

Inputs are finalized narration, authorized picture or video, authorized voice and music, caption style and delivery specification. Outputs are a mixed video and synchronized subtitle file or burned captions.

The local source checkout at `qd-voiceover-captions/generalize/scripts/build_general.py` has no arguments and hardcodes a coffee-shop onboarding script, three image names, a macOS `say` voice, local music and output naming. It requires NumPy, FFmpeg with drawtext, FFprobe and a bundled font. `check_general.py` checks that exact output. The package adapter exposes that exact fixed scenario only. It is not a parameterized general input contract.
