# Work contract

Input: a Remotion project explicitly selected for the deliverable, a storyboard, and structured data with documented columns, units and expected values. Output: editable Remotion composition source and a rendered video only after the project's declared renderer actually succeeds.

The local source project `~/.workbuddy/plugins/marketplaces/cb_teams_marketplace/plugins/remotion-video-generator` contains a README, scene-planner and other skills, templates, and a validator. Its README describes a Remotion workflow. The contract review found the scene-planner to be ordinary brief-to-template planning and did not establish a special renderer implementation. No source code is copied here because redistribution rights were not verified.

A separate historical demo exists at `~/Documents/pam-wt-inspiration/inspiration/catalog/demos/wb-code-video`. Its `run.md` documents a Pillow and ffmpeg renderer, not Remotion. Its `verify.md` documents its own data, video and frame checks. That project is useful as an example of explicit data invariants and independent output checks, but its media, data, and successful output are not copied or presented as a Remotion fixture.

Inspect the supplied project's actual scripts and lockfile before rendering. This package does not invent a Remotion CLI invocation.
