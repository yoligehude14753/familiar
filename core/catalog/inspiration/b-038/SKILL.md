# 低模场景工坊

Use this skill when a user wants a low-poly 3D scene built from part-level dimensions and placement constraints. The bundled builder reads a JSON scene spec and writes a named-part GLB and a scaled print STL. It covers the part types of the bundled cabin brief, so other scenes need new builder code before any claim of a model.

## Confirm the scene contract

Read `references/work-contract.md` and `references/acceptance.md` first. Ask for intended use, named parts, dimensions and units, placements, colors, coordinate convention, and reference materials. Separate measured requirements from assumptions. For printing, also ask for scale, nozzle and minimum feature thickness. Do not infer engineering strength or printability from a visual mesh.

## Plan parts and dependencies

- When running the demo inside Familiar, first restore the attachments under `skills/<this skill>/` into the `fixtures/` layout given by catalog.json, including subfolders, then run the packaged script from that skill folder. Fix inputs or arguments on failure instead of writing a replacement script. Write final deliverables to the workspace `outputs/<task>/` folder, because Familiar registers only files in `outputs/` as the run's deliverables.
Write the parts into a JSON spec like `fixtures/scene-spec.json`, with stable node names, dimensions, locations, colors, and the source of each value. Record assembly relationships, front direction and units. Note every value you choose yourself, such as rail section or chimney margin, so the report can list it apart from the user's numbers.

## Build and inspect

Run `uv run --no-project --with numpy==2.1.3 --with trimesh==4.5.3 --with manifold3d==3.0.0 python -I scripts/build_scene.py --spec <spec.json> --out-dir <dir>`. The script exports the GLB, unions a 1:100 print body with manifold3d after thickening thin parts, then reloads both files. It checks node names, colors, closure, triangle budget, actual roof pitch, chimney clearance over the ridge and the print plate size, and writes `report.json`. Draw a quick still with `scripts/preview_glb.py` and look at it for misplaced parts. A still from the readback is not an interactive viewer or a turntable.

## Deliver and state limits

Deliver the spec, GLB, print STL and report, with requested and chosen values listed separately and every print thickening recorded. A browser viewer and turntable need their own three.js and browser toolchain run and checks, so state plainly when they were not produced. Distinguish geometric checks from visual, print or engineering validation.

## Available connectors

No external connector is required. The builder runs in an ephemeral uv environment on the local CPU. Do not install dependencies into shared environments or use an external service without authorization.

## Alternatives for better results

For organic or highly detailed geometry, use a purpose-built 3D modeling workflow and validate topology in its native tools. For an interactive viewer, add a three.js page and a Playwright check from the same run. For manufacturing, add slicer inspection and a physical test print before making fit or strength claims.
