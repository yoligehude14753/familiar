# 数据动画工作室

Use this skill when the requested deliverable is editable video code and a rendered data or narrated animation, and the selected implementation is Remotion. Keep this route distinct from HyperFrames. Do not translate the project to another renderer unless the user changes that choice.

## Freeze the data contract

Read `references/work-contract.md`, `references/adapter.md`, and `references/acceptance.md`. Use `scripts/prepare_chart_data.py` to map approved CSV columns into ranked data and, with `--props-out`, into input props for the RunningRanking composition. The script prints totals, leader and the summary sentence so they can be compared with an independent calculation.

Record the source file, columns, units, missing-value policy, sort and tie rules, and expected totals or rankings. Link every visualized value to its source. Confirm duration, dimensions, frame rate, audio, and caption requirements. Do not make up values to fill gaps.

## Inspect the Remotion project

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by catalog.json, including subfolders, then run the packaged script from that skill folder. Fix inputs or arguments on failure instead of writing a replacement script. Write final deliverables to the workspace `outputs/<task>/` folder, because Familiar registers only files in `outputs/` as the run's deliverables.
Inspect the actual project manifest and lockfile before choosing commands. Run `scripts/inspect_project.py PROJECT` to confirm Remotion dependencies, render scripts and lockfile. Follow the project's own pinned versions. The bundled `fixtures/remotion-project` is a minimal real project pinned to Remotion 4.0.540 with a package-lock.json.

## Implement and verify

Build the composition in the supplied project and preserve editable source. Check timeline bounds, data values, ordering and totals against an independent calculation. Render with `python3 -I scripts/render_project.py --project PROJECT --props PROPS.json --output OUT.mp4 --expected EXPECTED.json --key NAME`, which copies the project to a temp directory, runs `npm ci`, calls `remotion render` and probes the result with ffprobe. Then inspect representative frames and the complete video. Report code checks, render completion, technical media checks, and visual review separately.

Do not describe charts as simulation or claim an external engine ran. A project manifest or historical MP4 is not evidence of a successful current rerender.

## Available connectors

No connector is required to inspect local project files. External data, media, model, or voice services require explicit configuration and any needed cost or privacy approval.

## Websites

Do not scrape websites for datasets or assets unless the user authorizes the specific sources. Record attribution and reuse rights independently from source availability.

## Alternatives for better results

Provide a small, rights-cleared dataset with hand-checked expected results and an existing Remotion project. If no project or rendering runtime is available, return the data contract and shot plan only, with rendering marked blocked.
