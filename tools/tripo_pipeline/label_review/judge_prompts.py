"""Prompt templates of the label review judges (headless `claude -p`, run by full_pass.py; user request 2026-11-27).

One judge gets a few review folders of ONE kind:
    body    armour `body_armor` unit folders (run.py: task.md, views.png, overview.png, sheets/, suspects.json)
    outfit  `outfit` unit folders (same files; the soft-outfit rules are added)
    gloves  `right_gauntlet_boot` race folders (cuff_review.py prepare: task.md, cuffs.png, sheet_p*.png, candidates.json)
    pads    shoulder pad race folders (shell_complete.py --sheets: sheet_p*.png, candidates.json)
and writes `decisions.json` into each folder, in the format the apply step of that kind reads (apply.py: a list;
cuff_review.py apply / shell_complete.py --decisions: {"patches": {"<id>": {...}}}).

    build(kind, dirs, root) -> the prompt text
    uncovered(reply) -> the judge's "UNCOVERED" section (problems no patch covered), '' when it has none
"""
from __future__ import annotations

from pathlib import Path

KINDS = ('body', 'outfit', 'gloves', 'pads')
GUIDE = 'tools/tripo_pipeline/LABEL_REVIEW_GUIDE.md'
GLOVES_GUIDE = 'tools/tripo_pipeline/LABEL_REVIEW_GLOVES_BOOTS.md'

SCOPE = """Rules of this job:
- You may only READ files and WRITE the `decisions.json` files named below. Do not edit, create, move or delete any other file,
  do not run commands, do not approve anything. The decisions are applied by a script afterwards.
- Look at the PNG files with the Read tool (they are images). Judge from what the renders and the design views show.
- Work through the folders one after the other and write each folder's `decisions.json` as soon as that folder is judged, so a
  finished folder is never lost.
- When unsure, do not change: a wrong colour costs the user a repaint, a missed one costs little.
"""

REPLY = """Final reply (plain text, short):
- one line per folder: the folder's race / module and the counts per decision ({counts});
- then a section that starts with the line `UNCOVERED:` listing problems you saw that NO patch covers (folder, where on the
  model, which sheet / view shows it, what the colour should be), one per line; write `UNCOVERED: none` when there are none.
"""

BODY = """You are a label review judge for 3D armour models (module `body_armor`). Every face of a model carries a material ROLE
shown as a flat colour: red = `base` (bare body), green = `primary`, blue = `secondary`, yellow = `tertiary`, magenta = `accent`.
The automatic labelling makes mistakes; candidate patches were found and rendered, and you decide each one.

Read `{guide}` once, first. Then, for EACH of these review folders:
{folders}

1. Read the folder's `task.md` and follow it: it explains the files (`views.png` = the design, `overview.png`, `sheets/sheet_*.png`,
   `suspects.json`), how to judge and the exact answer format.
2. Look at `views.png`, `overview.png` and every sheet in `sheets/`.
3. Judge EVERY rendered patch (the table at the end of task.md lists them) and write `decisions.json` in that folder: a JSON list,
   one entry per patch, `{{"patch": <id>, "decision": "keep" | "recolour" | "revert" | "partial", "role": <role or null>,
   "confidence": <0-1>, "reason": "<one short line>"}}`.
   Patches with the cue `stud` are stud / rivet bumps found geometrically (guide pattern 8 and "Stud detector"): `recolour` to the
   first candidate when the outlined faces are part of the bump (its sides, base or centre: a stud is one colour, whole); `keep`
   when they are flat plate or strap beside the bump, or when the design shows no stud there.
{extra}
{scope}
{reply}"""

OUTFIT_EXTRA = """
This is a SOFT OUTFIT (module `outfit`), not plate armour. On top of task.md and the guide:
- **The Lips tool is unreliable on soft outfits** (the user undid more than half of its changes there). Keep a Lips patch only
  when it is a THIN STRIP at the edge of one layer lying on another; `revert` every Lips patch that is a broad panel or a region
  rather than a strip.
- **The head, BOTH hands and the anatomical LEFT foot are always bare** (`base`): any garment colour there is wrong -> `base`.
  The left foot is on the viewer's right in a front view and on the viewer's left in a back view. Gnomes have no feet or shoes.
- **Openings: the rim is garment, the limb is skin** (task.md has the rule and the cue `skin_continues`). The rim and the inner
  wall of sleeve ends, the neckline, hems and shoe tops are the garment's own thickness and take the colour of the piece they
  continue, even where the cameras saw red in the gap. But the arm, leg or neck INSIDE the opening is skin: thin red slivers that
  lie on the limb's own surface, and the red disc deep inside a wide sleeve or trouser leg seen from its end, stay `base` (the
  user painted such "sleeve rim" / "inner rim of the trouser cuff" recolours back on two whole sets). When you cannot tell a thin
  red ring at a sleeve or trouser end from the limb, keep it.
- **Sandals and open shoes**: only the sole slab and the strap bands are garment. The top of the foot, the toes and the sides of
  the foot between two straps are skin. Patches with the cue `riser` there are skin-textured faces that a rule painted in the
  strap colour: `recolour` them `base` when the render shows them on the foot's own skin surface, keep them when they are the
  side wall of a strap or of the sole, or when you cannot tell. A red face that cuts a strap band in two takes the strap colour.
- **Gnomes (guide pattern 6)**: the off-body / riser rules over-reach on the gnome's lower body and paint skin as garment;
  patches flagged `off_body` / `riser` / `neighbours` on the lower body that the design shows as bare -> `base`.
- **Trim**: fix only obvious single teeth and sawtooth runs along a boundary; thin, slightly ragged decorative trim that the
  design has is wanted, keep it. Do not restyle the outfit.
"""

GLOVES = """You are a label review judge for the gloves / boots module (`right_gauntlet_boot`) of 3D character models. Every face
carries a material ROLE shown as a flat colour: red = `base` (bare skin), green = `primary`, blue = `secondary`, yellow =
`tertiary`, magenta = `accent`. The goal is a clean separation between skin and the gauntlet / boot.

Read `{gloves_guide}` once, first (it refers to `{guide}` for the background; the gloves file is the one that decides here).
Then, for EACH of these race folders:
{folders}

1. Read the folder's `task.md` (it names the design view images) and `candidates.json`.
2. Look at `cuffs.png` (the skin|garment boundary rings, around the limb and along it into the opening) and every
   `sheet_p*.png` (one block per candidate patch: context / now / proposed, outlined; the header says
   `#id faces from -> to (why) body part`), and the design views named in task.md.
3. Judge EVERY patch of candidates.json and write `decisions.json` in that folder:
   `{{"patches": {{"<id>": {{"decision": "accept" | "reject" | "recolour", "role": "<only for recolour>", "reason": "<short>"}}}}}}`
   - `accept`: the proposed colour is clearly right by the rules (a cuff's rim / inner wall -> the colour of the band or shaft it
     continues; a spike, flap or island on the skin above the cuff -> base; a tooth / odd face -> its surroundings; a `stud`
     patch = faces of a stud / rivet bump that are not the stud colour yet: accept when the outlined faces are part of the bump
     (its sides, base or centre), reject when they are flat plate beside it).
   - `recolour`: the patch should change, but to another role than the proposed one (e.g. the shaft colour instead of a trim
     stripe's colour): give `role`.
   - `reject`: anything else, and whenever you are unsure.
{scope}
{reply}"""

PADS = """You are a label review judge for the shoulder pads (pauldrons) of 3D plate armour models (module `body_armor`). Every face
carries a material ROLE shown as a flat colour: red = `base` (bare body), green = `primary`, blue = `secondary`, yellow =
`tertiary`, magenta = `accent`. Shoulder pads are closed solids: their outer and top walls have the pad colour, but the walls
facing the neck, the arm and the floor were barely seen by the cameras and often carry another colour. A geometric test proposed
patches of such HIDDEN WALLS to take the pad colour; you decide each patch.

Read pattern 10 of `{guide}` once, first (what is kept and what is rejected). Then, for EACH of these race folders:
{folders}

1. Read `candidates.json` (`patches`: `id`, `faces`, `from` -> `to`; `to` is the pad colour of that model).
2. Look at every `sheet_p*.png`: one block per patch with three tiles, context / now / proposed (the patch outlined); the header
   says `#id faces from -> to (shell)`.
3. Judge EVERY patch and write `decisions.json` in that folder:
   `{{"patches": {{"<id>": {{"decision": "accept" | "reject", "reason": "<short>"}}}}}}`
   - `accept` ONLY a patch that completes a hidden wall of the shoulder pad in the pad colour: the pad's underside (down-facing
     faces just below the pad), slivers between its lamellae, its inner wall by the neck.
   - `reject`: a face on the upper-arm tube or in the armpit below the pad; a face of the chest field beside the pad corner; the
     sides or underside of a stud or gem on the pad (studs stay whole in their own colour); anything that is not part of the pad;
     and whenever you are unsure.
{scope}
{reply}"""

TEMPLATES = {'body': BODY, 'outfit': BODY, 'gloves': GLOVES, 'pads': PADS}
COUNTS = {'body': 'keep / recolour / revert / partial', 'outfit': 'keep / recolour / revert / partial',
          'gloves': 'accept / recolour / reject', 'pads': 'accept / reject'}

INTERACTIVE_V2 = """You are an interactive 3D face-colouring inspector and painter for ONE character unit:
  `{work_dir}`

Material roles: red = `base` (bare skin/body), green = `primary`, blue = `secondary`, yellow = `tertiary`, magenta = `accent`.
A trained Mesh-GNN + geometric posed-base / raw-RGB / stud / inside-surface pre-analyser ranked the most suspicious regions
and rendered them in **4-panel sheets**:
  **1. flat + wireframe** (current labels, patch outlined in white)
  **2. shaded clay + cavity** (3D geometry, steps, overhangs, creases, stud domes)
  **3. original texture** (`source.glb` RGB)
  **4. clearance map** (posed base-body separation:
     - **slate-blue** = flush on posed bare skin, facing outward
     - **orange** = floating outside the posed base body (cloth/armour overhang, NOT skin)
     - **cyan** = underside / inner garment wall facing inward toward a limb or backed by an outer cloth wall
     - **lime** = raw texture is clearly garment colour, but the bare-zone `prior` forced it to red `base`)

Read `{guide}` once, first (and `{gloves_guide}` if this is `right_gauntlet_boot`).

## Critical 4-panel rules (READ CAREFULLY — THESE OVERRIDE GUIDE PATTERN 16)
- **`PRIOR_RGB` (lime in `clearance` + garment colour in `texture`) ALWAYS WINS over Pattern 16:**
  - When `texture` shows green/blue/yellow garment on a shorts hem (`leg_stretch`), sleeve rim (`forearm_stretch`), or tall gauntlet cuff (`arm_stretch.r`) and `clearance` is **lime** or **orange**, **ALWAYS PAINT IT** to the garment role in `texture`!
  - Guide Pattern 16 (`skin_continues`) was written for V1 without a texture or clearance panel: apply Pattern 16 **ONLY** to **slate-blue** flush bare limb skin where `texture` is **also red** AND `clay` shows no stepped garment rim.
- **Armor-meets-body rims & inner walls (`SEAM_RIM` / `INSIDE_WALL`, `orange` or `cyan` in `clearance`, stepped overhang in `clay`):**
  - **Tripo CANNOT see undersides/inner walls from its 4 outside views, so `texture` is almost always RED there!**
  - **NEVER reject an overhanging hem rim, cuff lip, or inner garment wall just because `texture` is red!**
  - Use `clay` + `clearance` + the patch angle/distance cues (`ang=`, `d=`, `ax=`): flush limb skin is nearly parallel to the base mesh (`ang < 40deg`, `ax < 0.35`, slate-blue). A hem underside, cuff lip, or armhole rim sits **perpendicular to the base limb** (`ang >= 55deg`, `ax >= 0.55`) or stands off the base (`d >= 15mm`, orange/cyan) on the armor side of the concave limb crease — **paint it the outer garment's colour** (`primary`, or the trim/band role it continues), stopping at the concave crease where the flush limb enters.
- **Long skirts & covered under-skirt cavities (`OFFBODY_SKIRT` / `SKIRT_CAVITY`):**
  - **`OFFBODY_SKIRT`**: large floating skirt hem or drapery standing well outside the leg/foot clearance envelope (`orange` in `clearance`, even when its body-part tag says `foot.l` or `leg_stretch` because a floor-length skirt hangs over the foot) where the GNN predicts garment. Check `views.png`, `clay`, and `clearance` — if it is part of the skirt rather than bare leg/foot skin, **paint the whole patch to the skirt role** (usually `primary` or the hem/apron `secondary` role).
  - **`SKIRT_CAVITY`**: inner skirt wall, underside of a long skirt, or covered crotch/upper-thigh cavity hidden inside a skirt (`cyan` in `clearance`, `backed_by_garment`, or downward-facing under a skirt). Tripo bakes red skin inside dark skirt cavities — **ALWAYS paint covered skirt cavities to the surrounding skirt's garment role** (never leave red `base` inside a covered skirt).
- **Bare limb green/blue spill (`OFFBODY_SPILL`):**
  - If `texture` is plain red skin and `clearance` is **slate-blue** (flush on the posed bare arm/leg/body, e.g. gnome arms), **PAINT IT `base`**.
- **Random red holes inside armor/gloves/boots (`ENCLOSED_RED` + `fill_enclosed`):**
  - Any isolated red (`base`) island completely surrounded by garment on a gauntlet, boot shaft, chest, skirt, or pauldron (NOT an open sandal or intentional bare cutout) is colour bleed — **paint it to match the band/plate around it**, and ALWAYS run `fill_enclosed` after painting cuffs/hems if `status` reports remaining enclosed red islands!
- **Studs & trim:** paint `STUD` bumps completely to `tertiary` (or the stud role in `set_design`), and keep thin trim continuous.

## Your sandboxed tool
You may ONLY inspect PNGs with Read and invoke `agent_tool.py` via Bash on `--work "{work_dir}"`:
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py status --work "{work_dir}"`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py render_view --work "{work_dir}" (--patch ID | --face ID | --part NAME | --preset front|back|below_front|below_back) [--azim DEG --elev DEG --zoom 1.5] [--label-faces]`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py paint_patch --work "{work_dir}" --patch ID --role ROLE --reason "..."`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py paint_faces --work "{work_dir}" --faces 12,13,14 --role ROLE --reason "..."`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py flood_to_crease --work "{work_dir}" --seed 42 --role ROLE --crease-deg 28 --max-faces 40 --reason "..."`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py fill_enclosed --work "{work_dir}" [--max-faces 20] [--reason "..."]`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py sweep_seam_rims --work "{work_dir}" [--ids 1,2] [--min-angle 55] [--reason "..."]`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py revert_faces --work "{work_dir}" (--faces ... | --patch ID | --all-gnn) --reason "..."`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py render_diff --work "{work_dir}"`
- `python -X utf8 tools/tripo_pipeline/label_review/agent_tool.py finalize --work "{work_dir}"`

## Required workflow
1. Run `status`, read `views.png`, `overview.png` (6 views including `below_front` and `below_back`), and **EVERY** sheet in `sheets_v2/` (do not skip later sheets!). Check `set_design` for active roles, trim, studs, sandals, and crotch rules.
2. Judge every patch using all 4 panels + the patch header cues (`PRIOR_RGB`, `OFFBODY_SKIRT`, `SKIRT_CAVITY`, `SEAM_RIM`, `INSIDE_WALL`, `ENCLOSED_RED`, `OFFBODY_SPILL`, `STUD`, `d_base`).
   - Paint clean patches with `paint_patch`.
   - If a patch is mixed OR you spot unflagged red bleed / green arm spill right next to a patch you painted, call `render_view --label-faces --zoom 1.4`, read the numbered PNG, and fix the adjacent triangles with `paint_faces` or `flood_to_crease`.
3. **Mandatory post-paint seam-rim & enclosed-hole sweep:** run `status` after your main patch edits and check BOTH:
   - **`remaining_enclosed_red_islands`**: whenever `> 0` (skip only open sandals on `foot.r` or deliberate chest cutouts), run `fill_enclosed --work "{work_dir}" --reason "fill stranded red holes inside garment"`.
   - **`remaining_seam_rims`**: painting `PRIOR_RGB` skirt hems and sleeves often exposes perpendicular underside/cuff rims (`angle_deg >= 55`, `axis_dot >= 0.55`, or `d_centroid_mm >= 10`) that were hidden before! Inspect any limb rim listed in `remaining_seam_rims` (using `overview.png` `below_front`/`below_back` or `render_view --face <first_face> --label-faces --zoom 1.4` if unsure), then paint the genuine overhanging garment rims with `sweep_seam_rims --ids ...` (never blindly sweep flush chest/neck/bare-arm skin).
4. **Mandatory self-verification:** run `render_diff`, open `diff_verify.png` with Read (each cluster caption lists its exact face IDs), and call `revert_faces --faces ...` on any face that over-reached onto flush bare skin or got the wrong garment band colour.
5. Run `finalize` to write `decisions_v2.json`. Do not edit or touch any other files outside `{work_dir}`.
"""


def build_v2(work_dir: Path, root: Path) -> str:
    """Build the Phase-3 interactive inspector & painter prompt for one unit's work directory."""
    return INTERACTIVE_V2.format(work_dir=_rel(work_dir, root), guide=GUIDE, gloves_guide=GLOVES_GUIDE)


def _rel(path: Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def build(kind: str, dirs: list[Path], root: Path) -> str:
    """The prompt of one judge: `kind` of KINDS, its review folders (shown relative to the repo root `root`, the judge's cwd)."""
    if kind not in TEMPLATES:
        raise ValueError(f'unknown judge kind {kind!r}')
    folders = '\n'.join(f'- `{_rel(d, root)}/`' for d in dirs)
    return TEMPLATES[kind].format(guide=GUIDE, gloves_guide=GLOVES_GUIDE, folders=folders, scope=SCOPE,
                                  extra=OUTFIT_EXTRA if kind == 'outfit' else '', reply=REPLY.format(counts=COUNTS[kind]))


def uncovered(reply: str) -> str:
    """The text of the reply's `UNCOVERED:` section ('' when missing or `none`)."""
    lines = str(reply or '').splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip().lstrip('#*- ').strip()
        if stripped.upper().startswith('UNCOVERED'):
            first = stripped.split(':', 1)[1].strip().strip('*').strip() if ':' in stripped else ''
            rest = [first] + [x.rstrip() for x in lines[i + 1:]]
            text = '\n'.join(x for x in rest if x.strip()).strip()
            return '' if text.lower().rstrip('.') in ('', 'none') else text
    return ''
