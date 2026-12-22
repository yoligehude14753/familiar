# Adapter configuration and limits

Run `python3 -I scripts/inspect_project.py PROJECT` to read a supplied Remotion project's `package.json`. It reports declared Remotion dependencies, render-script names, and lockfile existence. It does not execute an npm script or infer that dependencies are installed.

Run `python3 -I scripts/prepare_chart_data.py CSV --name-column COLUMN --value-column COLUMN --source CITATION --unit UNIT` to prepare JSON fields `CHART_DATA` and `CHART_CONFIG.dataSource/unit` for the inspected `templates/data-ranking.md` interface. This template groups data, layout configuration, branding, and timing separately. The adapter calculates rank from numeric values, orders ties by CSV row order, rejects empty names, duplicate names, negative/nonfinite values and all-zero data, and preserves an input hash. It does not implement animation, generate a chart, or render media. Review and bind the constants in an authorized Remotion composition.

The source plugin's `skills/video-generator/SKILL.md` lines 692–702 documents the positional render interface `npx remotion render src/index.ts COMPOSITION_ID OUTPUT.mp4`. Its README lines 263–272 declares the `render` script as `remotion render`. Neither command was run. No flags were inferred. The referenced generated `remotion-videos` project is absent under the source plugin, so a real entrypoint, composition ID, lockfile and installed runtime must come from the actual project before execution.

The historical CSV at `wb-code-video/materials/running-2026.csv` is explicitly described as fictional in its own brief. It was read only for a data-mapping check, not copied as a public fixture and not used to claim a new render. The old output is Pillow/ffmpeg and cannot evidence Remotion. Verify the intended dimensions and timings in the real composition rather than blindly copying the template defaults or historical brief.

The README says MIT but its referenced LICENSE file is absent. No template code or original media is redistributed here. Permission remains unknown until an actual grant is obtained. Tests contain small values for adapter control flow only and are not a production benchmark.
