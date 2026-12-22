# Adapter configuration and limits

Run `python3 -I scripts/inspect_project.py PROJECT/production/composition` to inspect an existing authorized HyperFrames project. The adapter reads `package.json`, `hyperframes.json`, and `index.html`, returns the project's declared scripts, timed element attributes, source hash, and local media existence. It never invokes those scripts. A source-file hash is not a render-output hash.

The exact inspected source contains `check` = `npx --yes hyperframes@0.8.3 check` and `render` = `npx --yes hyperframes@0.8.3 render`. These are recorded observations, not permission to run or silently upgrade a private project. For a new production, enter the active HyperFrames skill, use an authorized workspace copy, verify the selected CLI version there, and obtain the required rendering resources. Do not render from this catalog directory.

Run `python3 -I scripts/prepare_brief.py BRIEF.json` for the planning-input gate. Required keys are `audience`, `promise`, `duration_seconds`, `aspect_ratio`, and nonempty `claims`. Each claim must include `evidence`. The gate checks structure and evidence references only. A path or string in `evidence` does not prove the claim or rights. Accepted aspect ratios are `16:9`, `9:16`, `1:1`, and `4:3`. A successful exit means planning fields are present, never that production passed.

The item-specific production sequence is to bind each product claim to an authorized real screen recording or fact source, propose the pacing and shots, generate only missing approved assets through the existing media pipeline, assemble in HyperFrames, and review the full export. The historical expense promo's boundary is especially important: preparing a draft and pressing submit must not be narrated as an already approved transaction.

There is no public fixture. Tests use small in-memory values only to check adapter behavior and are not demo inputs or capability proof. Do not expose source inspections, local file URIs, or project material as public media.
