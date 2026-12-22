# 产品宣传片工作室

Use this skill when the user requests a product, app, service, or company promo made from supplied product facts and authorized media. Do not treat a prior video, storyboard, prompt, or render receipt as execution of the current request.

## Establish the brief

Read `references/work-contract.md`, `references/adapter.md`, and `references/acceptance.md` before production. The references distinguish the inspected private project from a current authorized run.

Confirm audience, one evidence-backed promise, supporting claims, target duration, destination, aspect ratio, and whether supplied copy is verbatim. Mark every claim with its source. Ask before depicting any capability not demonstrated by authorized product evidence. Run `scripts/prepare_brief.py BRIEF.json` and stop on any listed blocker.

## Plan the shots

Map each spoken or on-screen claim to a specific source asset or an explicitly approved original shot. Record source path, time range, rights status, intended treatment, and uncertainty. Keep unverified claims out of the storyboard. Shots must be contiguous and cover the target duration. Stop before production when required footage or rights are missing.

## Produce and review

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by the fixture paths in catalog.json, including any subfolders, then run the packaged script from that skill folder. If it fails, fix the inputs or arguments instead of writing a replacement script.
- When running inside Familiar, point `--out` at the workspace `outputs/<task>/` folder and keep the final report, waveforms, models or renders under `outputs/`, because Familiar registers only files in `outputs/` as the run's deliverables.
Run `scripts/build_project.py BRIEF.json --font FONT --out PROJECT` to write an editable HyperFrames project with `index.html`, copied assets and `shot-list.json`. Then run `npx --yes hyperframes@0.9.10 check` and `npx --yes hyperframes@0.9.10 render -o OUT.mp4` inside the project. For richer motion, continue in the HyperFrames product-launch or general-video route on the same project. Do not create a parallel renderer. Render only in the user-authorized project after inputs and rights are confirmed.

Review the complete video with sound. Check claim-to-shot correspondence, continuity, readable titles, captions, safe areas, audio transitions, and export properties. Report visual inspection separately from technical checks. Preserve the editable source project and a shot list with citations.

The layout that `build_project.py` writes already sizes the copy column from the frame and photo size. Do not narrow `.copy` or shrink fonts on an estimate. If a sampled frame shows a real collision, measure the element boxes in that frame first and change only what the measurement shows. After any layout edit, render again and sample every shot, including the text-only closing shot, before reporting that copy stays on one line.

## Available connectors

No external connector is required for planning. Media generation, voice, or source capture requires the corresponding approved service and a separate confirmation when it can incur cost or expose data.

## Websites

Capture a website only when the brief authorizes it. Treat public availability as distinct from permission to reuse its assets. Cite the exact captured pages and record omitted or replaced claims.

## Alternatives for better results

For screen-accurate product demonstrations, provide current product recordings and a claim-to-evidence map. If no authorized footage or rendering environment is available, deliver the shot plan only and mark production blocked. A historic project is a reference, not a substitute for the current run.
