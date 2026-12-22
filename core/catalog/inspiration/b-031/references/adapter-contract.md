# Cut planner interface

The adapter selects `parse_ts`, `read_srt`, `snap`, `plan`, `mapper`, and `ts`, plus timing constants from the inspected `cx-talking-head-cleanup/output/_scripts/cut.py`. It injects only explicit FPS and, in decision mode, an explicit cue/reason deletion map. It does not invoke the source module's ffmpeg encoder, fixed historical DECISIONS, output paths, or historical media. This is a local source-interface adapter, not an installed Core/Familiar execution connector.
