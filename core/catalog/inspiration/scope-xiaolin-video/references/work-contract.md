# Work contract

Input: a finance or technology topic, reference material, dated factual sources, target duration and authorized presenter assets. Output: a horizontal explainer video plus editable narration, beat sheet, chart sources and project files.

Facts and figures in the narration must map to a dated source. The beat sheet carries timing, narration, visual direction and cues. Any presenter likeness or voice must be original or explicitly authorized. The upstream project provides a documented `build_timeline.py` interface taking positional `episode.json`, `timings.json` and `engine/public` paths, with optional `--assets`, `--host`, `--bgm`, `--from`, `--to` and `--badge` arguments. This package adapter forwards those exact arguments and generates a timeline only.
