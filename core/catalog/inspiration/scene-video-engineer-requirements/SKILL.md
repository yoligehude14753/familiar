# 芯片需求管理台

Use this skill to maintain architecture requirements and candidate constraints when the project supplies the real architecture baseline, change request, applicable performance thresholds, and an approved engineering workspace. It is not a chip design or verification engine. The package checker handles Markdown evaluation tables like the PicoRV32 README. For other formats, produce no executable result until a checker is identified and tested.

## Prepare the evidence

Read `references/work-contract.md`, `references/acceptance.md`, and `references/feasibility.md` before handling project material. Confirm the owner, project, architecture revision, source date, scope, and permitted use for every input. Keep the original files unchanged. Stop when the relevant source or its authorization is missing.

## Locate each change

Compare the submitted change with the named baseline. For every proposed addition, removal, or revision, quote or precisely locate the source statement and preserve its file and section identifier. Record the baseline and change versions. Do not infer a requirement from a scene, an example, or an unstated convention.

## Separate constraints from questions

Track each candidate constraint with its source, status, applicable architecture version, metric, value, unit, and any stated condition. Keep conflicting statements side by side with their sources and mark them unresolved until an authorized owner confirms precedence. Missing units, versions, ranges, or scope remain questions, not hard constraints. Do not invent conversions or values.

## Run the checker

Run `python3 -I scripts/diff_requirements.py --baseline <old.md> --change <new.md> --thresholds <thresholds.json> --config <synth_top.v> --out <dir>`. It lists every changed table cell with baseline and change line numbers, checks that each MHz figure equals the floor of 1000 divided by the period, evaluates each threshold on both revisions, and reports README feature claims that the synthesis top file does not set as unresolved conflicts.

## Report the comparison

- When running inside Familiar, point `--out` at the workspace `outputs/<task>/` folder and keep the final report, waveforms, models or renders under `outputs/`, because Familiar registers only files in `outputs/` as the run's deliverables.
Return a change log and a candidate constraint set that links every item to its source. List unresolved conflicts, missing fields, assumptions, and unverified checks separately. Claim a constraint check only when the named engineering tool actually ran on the identified inputs and its output was inspected. Preserve the prior approved baseline until a responsible owner accepts a revision.

## Available connectors

Only local files and `python3` are used. No architecture repository or requirement-management connection is connected. Do not claim that local notes were synchronized.

## Websites

Do not upload architecture documents, requirements, or performance thresholds to a website without project authorization and data-handling approval.

## Alternatives for better results

Provide an authorized, versioned architecture baseline and change request, identify the requirement format and checker, and supply a small owner-approved case with known expected differences. Keep unresolved conflicts visible until the owner records a decision.
