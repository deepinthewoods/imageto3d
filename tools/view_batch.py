#!/usr/bin/env python3
"""Queue of Codex image jobs (other-race fronts, remaining views) that survives the imagegen usage limit.

    python3 tools/view_batch.py add-views <processing_views job dir> [--races r1,r2] [--priority N]
    python3 tools/view_batch.py add-fronts <set_id> --design-job <job dir with the approved race> --races r1,r2 [--extra-file f] [--priority N]
    python3 tools/view_batch.py add-concepts <briefs.json> [--after-views set_a,set_b] [--priority N]
    python3 tools/view_batch.py run [--parallel 4]        # until the queue is empty; one event line per outcome
    python3 tools/view_batch.py status

Tasks live in .codex_jobs/_batch/tasks/<name>.json, their state in .codex_jobs/_batch/status/<name>.json, so tasks
can be added while `run` is going (it rescans every loop). Each attempt is a new tools/codex_imagegen.sh job
`<name>-aNN`. When a Codex log reports `usage_limit_reached`, the queue pauses until its `resets_at` (+2 min); on the
account limit ("You've hit your usage limit ... try again at <date>") it pauses until that date or one hour, whichever
is sooner, and probes again. The task is re-run later for its missing outputs only (no attempt counted). Outputs that already exist are never
regenerated or overwritten. A finished task runs tools/check_framing.py on each output; flags are recorded and
reported, never acted on: Claude reviews every image before `workflow.py ready` (see CLAUDE.md).

A task may carry `"launcher": "monsters"` (the preview app's monster extra views): its jobs are then launched by the monster
pipeline's own script, `<monster root>/tools/codex_imagegen.sh`, with the monster root as working directory, and tracked in
`<monster root>/.codex_jobs/<job>/` (.done, exit_code, log.txt). The monster root is `characters/monsters/aaa` beside this
project, or `$IMAGETO3D_MONSTERS` (tests). Without the field (or `"launcher": "imageto3d"`) nothing changes. The runner reads a
new task field only when it is (re)started.

While .codex_jobs/_batch/PAUSE exists with "views" in its scope (tools/pipeline_supervisor.py: a manual pause; a screen-on
pause only stops conversions) no new job starts (PAUSED, once); running ones continue.

Single instance and launch reservation (DESIGN_PHASE4 I.5, review_v2_phase4 finding 10): `run` holds the OS byte lock
.codex_jobs/_batch/view_runner.lock for its whole life; a second `run` prints a message and exits 1. Before it spawns a job the
runner writes the task status {state: "launching", job, started} (the job also goes into `jobs`), and only after the spawn
`running`. On (re)start a `launching` task whose job folder (`<launcher root>/.codex_jobs/<job>`, the monster root for monster
tasks) exists, or whose launcher process still runs, is adopted as `running`; otherwise it goes back to `pending` (its unused
job entry is dropped), so a stop between the spawn and the status write can never launch a second job for the same outputs.

Task guard and withdrawal (phase 5 review finding 10): right before the spawn (after the `launching` reservation is written) the
runner re-reads the task descriptor; one that was deleted is not launched (state `cancelled`, reason `task withdrawn`), one that
changed since it was read is not launched now (back to `pending`, the next scan uses the new descriptor). A task may carry
`"guard": {"file": "<abs path of a JSON file>", "key": "<field>", "value": <expected>}`: when that file is missing or unreadable or
its `key` is not `value`, the task becomes `cancelled` (reason `guard: withdrawn`) and nothing is spawned.

Output validation (phase 5 review finding 17; recheck-before-cutover finding 15): a task may carry `"validate": "rgba_png"` and
`"provenance": ["<name>.json", ...]` (paths relative to the directory of the task's FIRST output, or absolute). The rules are the
ones of tools/png_check.py, the ONE technical validator the preview app uses too: a finished attempt counts as done only when
every output decodes as a PNG (Pillow) in mode RGBA with at least 1% fully transparent and at least 1% fully opaque pixels, and
every provenance file exists and parses as a JSON OBJECT.
- An invalid IMAGE fails the attempt (RETRY / FAILED within max_attempts, the status `error` and the event name each file and
  reason); the invalid outputs (and a bad provenance file) are set aside as `<name>.invalid-<time>` so the retry generates them
  again: an invalid output never counts as done. Before a validated task is launched, an existing output that fails the image
  checks is set aside the same way.
- Valid images with a missing / invalid PROVENANCE are NOT regenerated: only an unusable provenance file is set aside, the images
  stay, and the task becomes `failed` with `reason: "provenance"` (the status `error` names the files; event FAILED ...: provenance).
  It is repaired without a new image: once every provenance file is a JSON object again (the app's 'repair provenance', or a
  hand-written record) and the images still pass, the runner's next scan marks the task `done` (event REPAIRED).

Events (stdout and .codex_jobs/_batch/events.log): DONE <task> ok|flags=..., RETRY, FAILED, LIMIT until <time>, IDLE, PAUSED,
START, ADOPT, RESET, CANCELLED, CHANGED, INVALID, REPAIRED.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import png_check  # noqa: E402  the one technical view validator (shared with the preview app; finding 15)
MONSTERS_ENV = 'IMAGETO3D_MONSTERS'   # as tools/preview/monsters.py: the monster pipeline root (tests use a temp one)
LAUNCHERS = ('imageto3d', 'monsters')
IMAGE_BACKENDS = ('codex', 'gemini', 'both')
CONCRETE_BACKENDS = ('codex', 'gemini')
GEMINI_CAPACITY_BACKOFF = 60    # seconds; short cooldown on transient Gemini HTTP 503 capacity errors
GEMINI_QUOTA_BACKOFF = 900      # seconds; pause on Gemini 429 / RESOURCE_EXHAUSTED / quota limits
GEMINI_STAGGER_S = 6.0          # seconds between launching concurrent Gemini jobs to avoid burst 503s
BATCH = ROOT / '.codex_jobs' / '_batch'
TASKS, STATUS, EVENTS = BATCH / 'tasks', BATCH / 'status', BATCH / 'events.log'
PAUSE = BATCH / 'PAUSE'   # written by tools/pipeline_supervisor.py while the screen is on: start nothing new
VIEWS = ('front_three_quarter', 'back', 'back_three_quarter')
# Since 2026-10-28 a claimed set generates ALL FOUR views: the concept front is never a view (it lives in
# .concept_notes/ as the design reference); front.png is generated fresh as an edit of the base front.
ALL_VIEWS = ('front', 'front_three_quarter', 'back', 'back_three_quarter')
ARMOR = ('body_armor', 'right_gauntlet_boot')

RACES = {
    'dwarf_female': 'Stocky dwarf female in a T-pose: short thick legs, broad torso, large white head (the white region '
                    'includes hair/face; keep all of it white and bare).',
    'dwarf_male': 'Stocky dwarf male in a T-pose: short thick legs, broad barrel torso, large white head (includes '
                  'beard; keep all of it white and bare).',
    'elf_female': 'Slender elf female in a T-pose with long thin limbs; the white head includes the pointed ears (keep '
                  'them white and bare).',
    'elf_male': 'Slender elf male in a T-pose with long thin limbs; the white head includes the pointed ears (keep them '
                'white and bare).',
    'gnome_female': 'Gnome female: a round, egg-shaped body with NO legs and NO feet (the open bottom of the body, where '
                    'the feet were removed, is covered by the hem), short stubby arms held out and down, and a round bare '
                    'white head. There are no separate upper legs: body armour/clothing that would cover the thighs '
                    'becomes a skirt around the lower body. A hem may hang slightly below the body; never draw legs or '
                    'feet. Keep everything proportionate to this small round body. Keep the green a pure #19D228 '
                    '(hue ~125 deg) in every facet, never a yellow-green/lime.',
    'halfling_female': 'Halfling female in a T-pose: short, with LARGE bare feet and a large white head (includes hair '
                       'and ears; keep white and bare).',
    'halfling_male': 'Halfling male in a T-pose: short, with LARGE bare feet and a large white head (includes ears; '
                     'keep white and bare).',
    'human_female': 'Slim human female in a T-pose.',
    'human_male': 'Human male in a T-pose.',
    'orc_female': 'Muscular orc female in an A-POSE: the arms hang down and slightly out from the body, NOT a T-pose. '
                  'Keep the A-pose exactly; the hands are at hip height. The white head includes the boar-like snout '
                  'and ears (keep white and bare).',
    'orc_male': 'Huge muscular orc male in an A-POSE: massive arms hang down and out from the body, NOT a T-pose. Keep '
                'the A-pose exactly; the big hands are at hip height. The white head includes the tusked snout and '
                'ears (keep white and bare).',
}

COVERAGE = {
    'body_armor': 'torso and back, shoulders/upper arms ending ABOVE the elbows, waist/hips and both upper legs ending '
                  'ABOVE the knees. Forearms, hands, lower legs, feet, neck and head stay bare base. No gauntlet or boot.',
    'right_gauntlet_boot': 'exactly one gauntlet/glove on the anatomical RIGHT hand and forearm (stopping below the '
                           'elbow) and one boot on the anatomical RIGHT foot and lower leg (ending below the knee). '
                           'Torso, upper arms, thighs and the entire anatomical-LEFT arm and leg stay bare base (the '
                           'left hand and left foot stay white).',
    'outfit': 'the clothing as a whole, including footwear on the anatomical RIGHT foot only if the design has it. The '
              'head, BOTH hands and the anatomical-LEFT foot stay bare (white). No gloves, no headwear.',
}

# User rule 2026-10-25: gnomes get no footwear (their tiny feet under the round body kept drifting in the views).
# The gauntlet/boot module is a glove/gauntlet only. Since 2026-10-26 the gnome base has no feet at all (user).
GNOME_COVERAGE = {
    'body_armor': 'torso and back, shoulders/upper arms ending ABOVE the elbows, and the round lower body: this gnome has '
                  'no legs or feet, so what would cover the thighs becomes a skirt of plates, lames or tassets around the '
                  'lower body (it may hang slightly below the body). Forearms, hands, neck and head stay bare base. No '
                  'gauntlet, greaves or boots.',
    'right_gauntlet_boot':'exactly one gauntlet/glove on the anatomical RIGHT hand and forearm (stopping below the '
                           'elbow) and NO boot: gnomes get no footwear and this base has no feet. Torso, upper arms and '
                           'the entire anatomical-LEFT arm stay bare base (the left hand stays white).',
    'outfit': 'the clothing as a whole WITHOUT footwear: this gnome base has no legs or feet, so never draw legs, feet, '
              'shoes or boots. The hem covers the open bottom of the body and may hang slightly below it (a thin strip '
              'of bare red body under the hem is fine too). The head and BOTH hands stay bare (left hand white, right '
              'hand red). No gloves, no headwear.',
}


# Plate with knee cops (user request 2026-10-25; `knee_cops` in the body_armor prompts json): the green thigh plate ends just
# above the knee and a separate blue cop covers it, ending just below. Gnomes have no knee section.
KNEE_COVERAGE = ('torso and back, shoulders/upper arms ending ABOVE the elbows, waist/hips and both upper legs, plus a '
                 'separate BLUE knee cop on each knee: the green thigh plate ends just ABOVE the knee, the blue cop covers '
                 'the whole knee and ends just BELOW it (about a third of the way to the ankle). Forearms, hands, the shins '
                 'below the knee cops, feet, neck and head stay bare base. No gauntlet or boot.')
FLAG_KEYS = ('piece_colours', 'rigid_sections', 'knee_cops')   # conversion switches read by convert_job.py


def coverage(module, race, knee=False):
    if race.startswith('gnome'):
        return GNOME_COVERAGE.get(module, COVERAGE[module])
    return KNEE_COVERAGE if knee and module == 'body_armor' else COVERAGE[module]


def record_flags(notes, module, race):
    """The conversion switches set in a concept's prompts json (no knee cops for gnomes)."""
    data = load(notes / f'{module}_prompts.json', {})
    return {k: True for k in FLAG_KEYS if data.get(k) and not (k == 'knee_cops' and race.startswith('gnome'))}


CAMERAS = ('front_three_quarter is from the character\'s front-LEFT, 45 degrees around, looking DOWN from 45 degrees '
           'above (shoulders and tops visible; the anatomical-left side nearest the camera). back is level from '
           'directly behind. back_three_quarter is from the character\'s back-RIGHT, 45 degrees around, looking UP '
           'from 45 degrees below (undersides, inner legs and crotch visible, head small and partly hidden; '
           'anatomical-right side nearest the camera). Match Image 1\'s camera exactly; do not revert to a level side '
           'view.')
# Gnome back three-quarter camera. 2026-10-26..2026-11-22 it was the back-LEFT (45 degrees around, 10 below); jobs whose frozen
# .base_views snapshot still has that camera (transforms.json view_set ...back_left...) keep this text:
GNOME_CAMERAS_BACK_LEFT = ('front_three_quarter is from the character\'s front-LEFT, 45 degrees around, looking DOWN from 45 '
                 'degrees above (shoulders and tops visible; the anatomical-left side nearest the camera). back is level '
                 'from directly behind. back_three_quarter (a GNOME-ONLY camera) is from the character\'s back-LEFT, 45 '
                 'degrees around from straight behind, looking UP only slightly from 10 degrees below (almost level): '
                 'the anatomical-LEFT side is nearest the camera, the near arm reaches out to the viewer\'s left and ends '
                 'in the bare white left hand, and the anatomical-right arm is hidden behind the body. It is NOT the usual '
                 'back-right view; do not mirror it. Match Image 1\'s camera exactly.')
# Since 2026-11-23 (user: "generate the view from the other side ... we can't just flip it because some of the outfits are asymmetrical
# intentionally"): back-RIGHT, 45 degrees around, 10 degrees below, so Tripo's Right slot (studio.mjs) really shows the right side.
GNOME_CAMERAS = ('front_three_quarter is from the character\'s front-LEFT, 45 degrees around, looking DOWN from 45 '
                 'degrees above (shoulders and tops visible; the anatomical-left side nearest the camera). back is level '
                 'from directly behind. back_three_quarter (the gnome camera) is from the character\'s back-RIGHT, 45 '
                 'degrees around from straight behind, looking UP only slightly from 10 degrees below (almost level): '
                 'the anatomical-RIGHT side is nearest the camera, the near right arm reaches out to the viewer\'s right '
                 'and ends in the red right hand (or the right glove of a gauntlet module), and the white left hand is '
                 'hidden behind the body. Draw the design as it really looks from the right side: do NOT copy or mirror '
                 'the left side or the front three-quarter (designs can be asymmetric on purpose). Match Image 1\'s '
                 'camera exactly.')


# Dwarf-only front three-quarter camera (user, 2026-10-26; base_views/dwarf_*/transforms.json): 20 degrees above, not 45.
DWARF_CAMERAS = CAMERAS.replace(
    'looking DOWN from 45 degrees above (shoulders and tops visible; the anatomical-left side nearest the camera)',
    'looking DOWN from only 20 degrees above (a DWARF-ONLY camera, lower than the usual 45: the short legs and the white left '
    'foot stand clear below the body; the anatomical-left side nearest the camera)')
assert DWARF_CAMERAS != CAMERAS


def cameras(race, base_dir=None):
    """Camera text for a race; for gnomes it follows the job's frozen base snapshot (back-left before 2026-11-23, back-right since)."""
    if race.startswith('gnome'):
        view_set = ''
        if base_dir is not None and (Path(base_dir) / 'transforms.json').is_file():
            try:
                view_set = json.loads((Path(base_dir) / 'transforms.json').read_text(encoding='utf-8')).get('view_set', '')
            except (OSError, ValueError):
                view_set = ''
        return GNOME_CAMERAS_BACK_LEFT if 'back_left' in view_set else GNOME_CAMERAS
    return DWARF_CAMERAS if race.startswith('dwarf') else CAMERAS

STYLE = ('Matte papercraft cardstock, broad planes, crisp folds. Garment hues are exactly green ~#19D228 primary, blue '
         '~#1E41EB secondary, yellow ~#F5DC14 tertiary and magenta ~#E119DC accent (only those the design uses), lit '
         'with the same light direction, per-facet shading, contact shadows and crease occlusion as the base (hue '
         'assignments, not flat fills). No white/grey/black/cream/orange/other hues on the garment, no outlines, no '
         'sun or moon motifs, no weapons/props/headwear/capes, no text or watermark. Preserve exactly the base pose, '
         'proportions, camera, framing, alpha and the uncovered base colours: red body #E61923 and the white anchor '
         '#EDEDED on the head, anatomical-left hand and anatomical-left foot.')


def emit(line):
    line = f'{datetime.now():%H:%M:%S} {line}'
    print(line, flush=True)
    with EVENTS.open('a') as handle:
        handle.write(line + '\n')


def load(path, default=None):
    # utf-8-sig: Codex on Windows writes some JSON records with a UTF-8 BOM (2026-11-09)
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n')
    tmp.replace(path)


def framing_lock(base):
    out = subprocess.run([sys.executable, str(ROOT / 'tools/framing_lock.py'), str(base)],
                         capture_output=True, text=True, check=True).stdout.strip().splitlines()
    return ' '.join(line for line in out if not line.startswith('#')).strip()


def design_line(notes, module):
    """'Design: ...' (or the first prose line) and the colour roles of a concept's design record."""
    text = (notes / f'{module}_design_record.md').read_text()
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith('#')]
    design = next((l for l in lines if not l.startswith(('Colours', 'Review', 'Attempts'))), '')
    colours = next((l for l in lines if l.startswith('Colours')), '')
    return f'{design.removeprefix("Design:").strip()} {colours}'.strip()


def add_task(name, prompt, refs, outputs, priority, gate=None):
    task = {'name': name, 'priority': priority, 'prompt': prompt, 'refs': [Path(r).as_posix() for r in refs],
            'outputs': [Path(o).as_posix() for o in outputs], 'checks': [], 'max_attempts': 3}
    if gate:
        task['gate'] = gate
    for out in outputs:
        out = Path(out)
        if out.suffix == '.png':
            race = out.parent.parent.name if out.parent.name in (*ARMOR, 'outfit') else out.parent.name
            view = out.stem if out.stem in VIEWS else 'front'
            task['checks'].append([(ROOT / 'base_views' / race / f'{view}.png').as_posix(), out.as_posix()])
    if (TASKS / f'{name}.json').exists():
        print(f'exists, skipped: {name}')
        return
    save(TASKS / f'{name}.json', task)
    print(f'added {name}')


ACCOUNT_LIMIT_PROBE = 3600   # seconds; retry an account usage limit hourly instead of waiting for its date
MIN_FREE = 2 * 2**30   # don't start image jobs with less free disk (the disk filled on 2026-10-26)
# Races converted from front + back only. Gnomes were (user rule 2026-10-25) until the footless gnome base with its
# own back three-quarter camera (back-left 2026-10-26, back-right since 2026-11-23); held gnome tasks made before that keep their
# views_omitted.json markers.
TWO_VIEW_RACES = ()


def two_view_marker(module_dir):
    """Write views_omitted.json for the three-quarter views a two-view (gnome) module lacks; returns the omitted names."""
    missing = [v for v in ('front_three_quarter', 'back_three_quarter') if not (module_dir / f'{v}.png').exists()]
    if missing and not (module_dir / 'views_omitted.json').exists():
        save(module_dir / 'views_omitted.json', {'omitted': missing, 'date': datetime.now().strftime('%Y-%m-%d'),
             'reason': 'two-view race (gnome): converted from front + back; three-quarter views are not generated '
                       '(user rule 2026-10-25)'})
    return missing


def notes_file(notes: Path, module: str):
    """The claimed set's concept front (design reference) in .concept_notes/, else None."""
    for name in (f'{module}_front.png', f'{module}_concept_front.png'):
        if (notes / name).is_file():
            return notes / name
    return None


def add_views(args):
    job = Path(args.job).resolve()
    races = args.races.split(',') if args.races else sorted(
        p.name for p in job.iterdir() if p.is_dir() and not p.name.startswith('.'))
    set_id = job.name.split('--')[0]
    extra = Path(args.extra_file).read_text().strip() + '\n' if args.extra_file else ''
    for race in races:
        two_view = race.startswith(TWO_VIEW_RACES)
        notes = job / race / '.concept_notes'
        for module_dir in sorted(p for p in (job / race).iterdir() if p.is_dir() and not p.name.startswith('.')):
            module = module_dir.name
            if two_view:
                two_view_marker(module_dir)
            # The concept art is the design reference (never a view): with it, ALL views including a fresh
            # front are generated. A legacy job that still keeps its concept front AS front.png only gets the
            # views that are missing (the pre-2026-10-28 behaviour).
            in_notes = notes_file(notes, module)
            concept_front = in_notes or ((module_dir / 'front.png') if (module_dir / 'front.png').exists() else None)
            regen_front = in_notes is not None
            if two_view:
                views = ('front', 'back') if regen_front else ('back',)
            else:
                views = ALL_VIEWS if regen_front else ('front_three_quarter', 'back', 'back_three_quarter')
            if all((module_dir / f'{v}.png').exists() for v in views):
                continue
            flags = record_flags(notes, module, race)
            locks = '\n'.join(f'- {v}: {framing_lock(job / ".base_views" / race / f"{v}.png")}' for v in views)
            prompt = f'''You are generating {"the back view (this race is converted from front + back only)" if two_view and not regen_front else ("all " + ("two" if two_view else "four") + " views (a fresh front included; user rule 2026-10-28: the concept art is the design reference, never a view)" if regen_front else "the remaining three")} papercraft {"armor" if module in ARMOR else "outfit"} view{"" if two_view else "s"} for ONE module of an approved set. Follow AGENTS.md and PROMPTING_GUIDE.md exactly (read PROMPTING_GUIDE.md first, incl. "Lighting and colour", "Generate remaining views after approval" and "Automated framing check"). Use the built-in image generation tool only (no CLI/API fallback, no PIL drawing, no Blender renders, no resize/crop/pad of any image).

FRAMING LOCK - open EVERY generation prompt with the sentence for that view, before the design brief:
{locks}

Set: {set_id}, race_gender {race}, module: {module}. Base palette white_anchor_v2 ({job}/.base_views/{race}/palette.json).
Character: {RACES[race]}
Output dir: {module_dir}/
{"Generate ONLY back.png. Do NOT generate front_three_quarter.png or back_three_quarter.png (views_omitted.json in the module dir lists them; leave it as is)." if two_view and not regen_front else ("Generate ONLY front.png and back.png (views_omitted.json lists the three-quarter views; leave it as is)." if two_view else "Generate, in this order: front.png (an edit of the base front), front_three_quarter.png (use your saved front.png as an extra design reference), back.png, then back_three_quarter.png (use your saved back.png as an extra design reference).")} {("The approved concept art is " + str(concept_front) + " - the DESIGN REFERENCE ONLY: copy its garment design (parts, colours, folds, coverage), never its framing; it is an unchecked sketch and must NOT be saved or copied as a view." if concept_front else "There is no concept front to reference; follow the design line below.")}
For each view, Image 1 is the matching base view (edit target): {job}/.base_views/{race}/<view>.png; Image 2 is the approved front design. Attached refs: {"base back" if two_view else "base front_three_quarter, base back, base back_three_quarter (in that order)"}, then the approved front.

Cameras (state these explicitly in the prompts): {cameras(race, job / ".base_views" / race)}

Coverage: {coverage(module, race, flags.get('knee_cops'))} Show only this module.
Design (from the approved front's design record): {design_line(notes, module)}
{extra}{STYLE} Same parts, colours, folds and coverage as the approved concept design; infer hidden detail conservatively; no redesign. Anatomical RIGHT is viewer-left from front, viewer-right from back; follow that limb through the three-quarter views.

Each output: native size of its base view (1254x1254) RGBA with transparent background; verify the saved PNG's real size and alpha with PIL and regenerate on mismatch. Copy the chosen output from ~/.codex/generated_images/... to the target path. Never overwrite existing images: keep rejected attempts as <view>_rejected_NN.png OUTSIDE the module dir, in {notes}/{module}_<view>_rejected_NN.png (the module dir must end with exactly {"front.png and back.png plus views_omitted.json" if two_view else "the four view PNGs"}). Run python3 tools/check_framing.py {job}/.base_views/{race}/<view>.png <new image> on each and regenerate on FRAMING flags (POSE: inspect, usually regenerate; a red-body centroid note alone is acceptable for right_gauntlet_boot). Also run python3 tools/check_concept_colours.py on each saved view if it accepts it. At most 4 NEW attempts per view in THIS run (attempts recorded by earlier runs in the prompts log do not count; always make fresh attempts for missing views); if the image tool hits a usage limit, stop and report.
Scope: write only the {"back view" if two_view and not regen_front else ("two views" if two_view else ("four views" if regen_front else "three views"))} in the module dir, rejected attempts in .concept_notes/, and append the exact prompts, references, dimensions, sha256 and check results to {notes}/{module}_views_prompts.json{f" (keep its top-level keys {json.dumps(flags)})" if flags else ""}. No workflow.py changes, no folder moves, no Tripo/Hyper3D/formy3d calls, no git commits, no other edits. End with a short report: files, dimensions, check_framing results, rejected attempts, known issues.
'''
            refs = [job / '.base_views' / race / f'{v}.png' for v in views] + ([concept_front] if concept_front else [])
            add_task(f'views--{set_id}--{race}--{module}', prompt, refs,
                     [module_dir / f'{v}.png' for v in views], args.priority)


def add_fronts(args):
    design_job = Path(args.design_job).resolve()
    designs = sorted(p.name for p in design_job.iterdir() if p.is_dir() and not p.name.startswith('.'))
    design_race = 'human_male' if 'human_male' in designs else designs[0]   # the race the user approved
    design_label = design_race.replace('_', '-')
    human = design_job / design_race
    extra = Path(args.extra_file).read_text().strip() + '\n\n' if getattr(args, 'extra_file', None) else ''
    modules = sorted(p.name for p in human.iterdir() if p.is_dir() and not p.name.startswith('.'))
    notes = human / '.concept_notes'
    for race in args.races.split(','):
        base = ROOT / 'base_views' / race / 'front.png'
        out_dir = ROOT / 'concepts' / args.set_id / race
        flags = {m: record_flags(notes, m, race) for m in modules}
        outputs = [out_dir / f'{m}_front.png' for m in modules]
        items = '\n'.join(f'{i + 1}. `{out_dir}/{m}_front.png`: the base wearing ONLY the {m} module. Coverage: '
                          f'{coverage(m, race, flags[m].get("knee_cops"))} Design: {design_line(notes, m)}' for i, m in enumerate(modules))
        keys = ''.join(f' Set the top-level keys {json.dumps(f)} in `{m}_prompts.json` (the conversion reads them).'
                       for m, f in flags.items() if f)
        refs_text = '\n'.join(f'- Image {i + 2}: `{human / m / "front.png"}` - the approved {design_label} {m} front of '
                              f'this set. DESIGN REFERENCE ONLY: copy its design language (shapes, layering, colour '
                              f'roles, plainness), never its body, proportions, pose or framing.'
                              for i, m in enumerate(modules))
        prompt = f'''# Task: {args.set_id} FRONT concept{"s" if len(modules) > 1 else ""} for {race}

You are generating the front-view concept{"s" if len(modules) > 1 else ""} of the existing, user-approved set `{args.set_id}` for the base character `{race}`. Follow `AGENTS.md` and `PROMPTING_GUIDE.md` in this folder (read both first). Use the built-in image generation tool (imagegen skill) in its edit flow; never the CLI/API fallback, never other drawing tools, and never resize/crop/pad/stretch any image.

FRAMING LOCK - open every generation prompt with this sentence, before the design brief:
{framing_lock(base)}

## Attached images
- Image 1: `{base}` - the EXACT edit target (native 1254 x 1254 RGBA, transparent background). Edit this image directly.
{refs_text}

## Character
{RACES[race]}

## Outputs ({"separate images; do not combine" if len(modules) > 1 else "one image"})
{items}

Match the {design_label} design closely (it is the same set) but fitted to this body.

{extra}
## Invariants
- Strictly local wardrobe edit on Image 1's canvas. Do not redraw, rescale, move or re-pose the base figure or change the camera.
- {STYLE}
- Output natively at EXACTLY the size of Image 1 (1254 x 1254), PNG RGBA with a genuinely transparent background.

## Verify and retry (do this yourself for each image)
1. Copy the chosen output from `~/.codex/generated_images/...` to the output path. Never overwrite an existing image. Do not keep rejected attempts; count them.
2. Check the saved PNG's real size and mode with PIL.
3. One-shot (user rule 2026-10-28, concept art is never checked): generate each front ONCE and save it. Do NOT run check_framing or check_concept_colours, do NOT inspect, judge or reject the images, do NOT regenerate for style, composition, colours or framing. Verify with python3+PIL only that each saved file is the native size of its base with alpha; if (and only if) the FILE ITSELF is the wrong size or lacks alpha, generate that image once more. If the image tool hits a usage limit, stop and report.
4. Look at each kept image yourself for module coverage and anatomical side.

## Records
Write `{out_dir}/<module>_prompts.json` (set_id, race_gender, module, view front, tool, reference paths + sha256, palette copy of base_views/{race}/palette.json, swatches, exact final prompt, attempt count, dimensions, sha256, check results, notes) and `{out_dir}/<module>_design_record.md` with the lines `Design: ...`, `Colours: {{json of role -> parts}}`, `Review: ...`, `Attempts: N. <check results>` for each module.{keys}

## Scope limits
No `workflow.py` state changes, no folder moves between pipeline stages, no Tripo/Hyper3D/formy3d calls, no git commits, no edits outside `{out_dir}/`.

## Final report
Short: files written, dimensions, attempts and known issues (checks skipped by rule).
'''
        refs = [base] + [human / m / 'front.png' for m in modules]
        add_task(f'fronts--{args.set_id}--{race}', prompt, refs, outputs, args.priority)


CONCEPT_RULES = """COLOURS (hue assignments, lit and shaded exactly like the base: same light direction, per-facet shading, contact shadows, crease occlusion; a shadowed facet is a darker version of the same hue, a lit one lighter; no outlines):
   GREEN ~#19D228 = primary, the dominant/largest garment area.
   BLUE ~#1E41EB = secondary, the second large area.
   YELLOW ~#F5DC14 = tertiary, used SPARINGLY and only where the brief names it: a few LARGE pieces (a wide belt or sash, broad border bands, big buttons, one large medallion). Never small or repeated yellow detail: no rows of studs or rivets, no stitching, laces, piping, thin trim, filigree, small buckles or scattered yellow bits (user rule 2026-12-05: small details do not survive the conversion to 3D). Many designs have no yellow at all. Clean lemon yellow, never gold/orange/brown.
   MAGENTA ~#E119DC = accent: small motifs, gems, brooches only. Keep it true magenta (not hot pink).
   Use only the colours the brief names. No other garment hues: no white, grey, silver, black, cream, brown, orange, rust, purple, teal (linen, lace, fur and leather are expressed in these four hues). Keep each colour a large clean region; no gradients between colours, no specks.

INVARIANTS:
- Preserve anatomy, proportions, pose, level front camera, framing/scale/position and transparent alpha exactly.
- Base markers: red body (#E61923) where uncovered; the head, the anatomical-LEFT hand and the anatomical-LEFT foot are WHITE anchors (#EDEDED) and must stay bare, white and unchanged. No helmet/headwear (hats, hoods, veils, coifs, wimples, headdresses), mask, cape, cloak, weapons, shields, props, bags, labels or text.
- NO sun or moon symbology anywhere: no suns, sunbursts, radiating rays, halos, crescents, moons or eclipses.
- Style: medieval, simple papercraft, broad polygon planes, crisp folds and ridges, matte cardstock; no photoreal cloth, metal or leather, no shine, no glow, no fine noise or tiny patterns. Material reads through shape: mail as large embossed ring rows, quilting as raised padded ridges, fur trim as chunky faceted tufts, embroidery as raised cardstock strips.
- Motifs (only where the brief has them) are real geometry: raised/embossed or layered cardstock with visible thickness, bold and large; never painted decals.
- Output native 1254x1254 RGBA PNG (the size of Image 1). One-shot (user rule 2026-10-28, concept art is never checked): generate each concept image exactly ONCE and save it. Do NOT run check_framing or check_concept_colours, do NOT inspect, judge or reject the images, do NOT regenerate for style, composition, colours or framing. Verify with python3+PIL only that each saved file is 1254x1254 RGBA; if (and only if) the FILE ITSELF is the wrong size or lacks alpha, generate that image once more. Never resize, crop, pad or stretch."""

MODULE_RULES = {
    'outfit': 'OUTFIT = ONE image, an edit of Image 1: the whole outfit as one garment set. The head, BOTH hands and the anatomical-LEFT foot stay bare and white (sleeves end at the wrists; no gloves). Footwear only on the anatomical RIGHT foot (viewer-left in this front view) if the brief has it. Skirts and robes may be long but stay close to the legs; no hoops, no trains, nothing floating.',
    'armor': 'EACH CONCEPT = TWO SEPARATE IMAGES (an armour pair), both edits of Image 1, reading as one matching set:\n1. body_armor: torso front and back, shoulders/upper arms ENDING ABOVE THE ELBOWS, waist/hips and both upper legs ENDING ABOVE THE KNEES. Forearms, hands, lower legs, feet, neck and head stay bare base. No glove or boot in this image. Left/right symmetric.\n2. right_gauntlet_boot: exactly ONE glove/gauntlet on the anatomical RIGHT hand and forearm (ending below the elbow) and ONE boot on the anatomical RIGHT foot and lower leg (ending below the knee). Anatomical right is VIEWER-LEFT in this front view. Torso, upper arms, thighs and the whole anatomical-left arm and leg stay bare base (left hand and left foot stay white).',
}


def add_concepts(args):
    """Concept fronts from a briefs JSON (list of {set_id, category, race_gender, tradition, briefs, colours[, style]})."""
    entries = json.loads(Path(args.briefs).read_text())
    extra = Path(args.extra_file).read_text().strip() + '\n\n' if args.extra_file else ''
    # plate series bring mandatory section rules in their extra file; don't tell Codex to ignore them
    ignore = '' if 'rigid sections' in extra.lower() else ' Ignore the optional separable-pauldron / rigid-section colour rules.'
    series = Path(args.briefs).stem
    gate = {'all_views': args.after_views.split(',')} if args.after_views else None
    groups = {}
    for entry in entries:
        groups.setdefault((entry['category'], entry['race_gender']), []).append(entry)
    for (category, race), items in sorted(groups.items()):
        armor = any('body_armor' in e['briefs'] for e in items)
        rules = CONCEPT_RULES.replace('Style: medieval,', f"Style: {items[0].get('style', 'medieval')},")
        size = args.armor_per_job if armor else args.outfits_per_job
        base = ROOT / 'base_views' / race / 'front.png'
        for start in range(0, len(items), size):
            chunk = items[start:start + size]
            concepts, outputs = [], []
            for e in chunk:
                folder = ROOT / 'concepts' / e['set_id'] / race
                lines = [f'### `{e["set_id"]}` ({e.get("tradition", category)})']
                lines += [f'- {module}: {text}' for module, text in e['briefs'].items()]
                lines.append(f'- colour roles: {json.dumps(e.get("colours", {}))}')
                lines.append(f'- output folder: {folder}/')
                concepts.append('\n'.join(lines))
                outputs += [folder / f'{module}_front.png' for module in e['briefs']]
            files = ('body_armor_front.png, right_gauntlet_boot_front.png' if armor else 'outfit_front.png')
            records = ('body_armor_prompts.json, right_gauntlet_boot_prompts.json' if armor else 'outfit_prompts.json')
            prompt = f"""Front concepts for the `{series}` series: {category.replace('_', ' ')} ({race}). Use the imagegen skill / built-in image generation tool only (no CLI/API fallback, no other drawing tools). Read AGENTS.md and PROMPTING_GUIDE.md first (Lighting and colour, Motifs, framing lock, per-concept folder layout) and follow them, except where this prompt overrides them.{ignore}

Image 1 = {base} (1254x1254 RGBA, white-anchor marker base); every image is an edit of it.
Character: {RACES[race]}

{MODULE_RULES['armor' if armor else 'outfit']}

START EVERY IMAGE PROMPT WITH THIS FRAMING LOCK (measured from the base):
{framing_lock(base)}

{rules}

PER-CONCEPT LAYOUT (create folders; never overwrite an existing file; skip any concept whose PNGs already exist):
concepts/<set_id>/{race}/
 - {files} (copy the accepted outputs from ~/.codex/generated_images/...)
 - {records}: {{"set_id", "race_gender": "{race}", "module", "view": "front", "series": "{series}", "category": "{category}", "tradition", "brief", "colours": {{role: what it is in this design}}, "palette": base_views/{race}/palette.json contents, "prompt" (exact final prompt), "reference": "base_views/{race}/front.png", "size", "sha256", "attempts" (count), "check_framing", "check_concept_colours", "notes"}}
 - <module>_design_record.md per image: lines `Design: ...`, `Colours: {{json role -> parts}}`, `Review: ...`, `Attempts: N. Checks skipped (one-shot concept rule).`.
 - Save the first generated image for each concept and keep no other attempts. In the records JSON write "skipped" for the check_framing and check_concept_colours fields and the real attempt count for attempts (1 unless the file had to be regenerated for size/alpha). {"Finish both images of a concept before starting the next concept. " if armor else ""}If the image tool hits a usage limit, stop and report.

SCOPE LIMITS: no workflow.py state changes, no folder moves between stages, no Tripo/Hyper3D/formy3d calls, no git commits, no edits outside the concepts/<set_id>/ folders named below.

END with a short report: files written, verified dimensions, attempts per image, known issues (checks skipped by rule).

{extra}
## Concepts for this job (do them in order)

""" + '\n\n'.join(concepts) + '\n'
            add_task(f'concepts--{series}--{category}--{race}--{start // size + 1:02d}', prompt, [base], outputs,
                     args.priority, gate)


def check_base(base, out):
    """The base view to check `out` against: the job's frozen `.base_views/<race>/<view>.png` when `out` is a view inside a
    claimed job (the active base can change after the claim, e.g. the dwarf 20-degree front three-quarter), else `base`."""
    out = Path(out)
    frozen = out.parents[2] / '.base_views' / out.parent.parent.name / out.name if len(out.parents) > 2 else None
    return str(frozen) if frozen and frozen.is_file() else base


def read_parallel(fallback):
    """Active parallel job cap: .codex_jobs/_app/settings.json `view_parallel` (1..16), else CLI `--parallel` fallback."""
    try:
        data = json.loads((ROOT / '.codex_jobs' / '_app' / 'settings.json').read_text(encoding='utf-8-sig'))
        val = data.get('view_parallel') if isinstance(data, dict) else None
        if isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 16:
            return val
    except (OSError, ValueError):
        pass
    return fallback


def read_image_backend(override=None):
    """Active image-generation backend ('codex' | 'gemini' | 'both'): CLI override > $VIEW_IMAGE_BACKEND > .codex_jobs/_app/settings.json > 'codex'."""
    for raw in (override, os.environ.get('VIEW_IMAGE_BACKEND')):
        if isinstance(raw, str) and raw in IMAGE_BACKENDS:
            return raw
    try:
        data = json.loads((ROOT / '.codex_jobs' / '_app' / 'settings.json').read_text(encoding='utf-8-sig'))
        val = data.get('image_backend') if isinstance(data, dict) else None
        if isinstance(val, str) and val in IMAGE_BACKENDS:
            return val
    except (OSError, ValueError):
        pass
    return 'codex'


def pick_backend(mode, running_counts, pause_until_by_backend, now, next_turn=0, codex_ok=True):
    """Choose the concrete backend ('codex' | 'gemini') for the next task launch, or None when paused/unavailable.

    In `'both'` mode: balances toward whichever unpaused backend has fewer active running jobs, breaking ties
    by alternating `codex` <-> `gemini`. If one backend is on a rate-limit cooldown, routes seamlessly to the other.
    """
    if mode in CONCRETE_BACKENDS:
        if now < pause_until_by_backend.get(mode, 0):
            return None, next_turn
        if mode == 'codex' and not codex_ok:
            return None, next_turn
        return mode, next_turn
    avail = [b for b in CONCRETE_BACKENDS
             if now >= pause_until_by_backend.get(b, 0) and (b != 'codex' or codex_ok)]
    if not avail:
        return None, next_turn
    if len(avail) == 1:
        return avail[0], next_turn
    c0, c1 = running_counts.get('codex', 0), running_counts.get('gemini', 0)
    if c0 < c1:
        chosen = 'codex'
    elif c1 < c0:
        chosen = 'gemini'
    else:
        chosen = CONCRETE_BACKENDS[next_turn % len(CONCRETE_BACKENDS)]
    return chosen, (CONCRETE_BACKENDS.index(chosen) + 1) % len(CONCRETE_BACKENDS)


def limit_reset(log, now=None):
    """Epoch to resume at when the job stopped on a usage limit or server capacity error, else None. The daily Codex imagegen
    limit carries `resets_at`; the Codex account limit ("You've hit your usage limit ... try again at ...") is probed again
    after ACCOUNT_LIMIT_PROBE at the latest; Gemini / Antigravity 503 capacity and 429 quota errors back off cleanly too."""
    if not log.exists():
        return None
    text = log.read_text(errors='replace')
    found = re.findall(r'usage_limit_reached.*?resets_at\\?":\s*(\d+)', text)
    if found:
        return int(found[-1])
    base_now = now or time.time()
    if 'hit your usage limit' in text:
        probe = base_now + ACCOUNT_LIMIT_PROBE
        for month, day, year, clock in reversed(re.findall(
                r'try again at ([A-Z][a-z]{2})[a-z]* (\d{1,2})(?:st|nd|rd|th)?, (\d{4}),? (\d{1,2}:\d{2} ?[AP]M)', text)):
            try:
                at = datetime.strptime(f'{month} {day} {year} {clock.replace(" ", "")}', '%b %d %Y %I:%M%p').timestamp()
            except ValueError:
                continue
            return int(min(at, probe))
        # Same-day clock time without a date (e.g. "try again at 1:44 PM")
        for clock in reversed(re.findall(r'try again at (\d{1,2}:\d{2} ?[AP]M)\b', text)):
            try:
                t_obj = datetime.strptime(clock.replace(' ', ''), '%I:%M%p').time()
                dt_now = datetime.fromtimestamp(base_now)
                dt_at = datetime.combine(dt_now.date(), t_obj)
                if dt_at.timestamp() < base_now - 300:
                    dt_at += timedelta(days=1)
                at = dt_at.timestamp()
            except ValueError:
                continue
            return int(min(at, probe))
        return int(probe)
    low = text.lower()
    if 'no capacity available' in low or 'http 503 unavailable' in low or '503 unavailable' in low:
        return int(base_now + GEMINI_CAPACITY_BACKOFF)
    if 'authentication required' in low or 'authentication failed or timed out' in low or 'authentication timed out' in low:
        return int(base_now + GEMINI_QUOTA_BACKOFF)
    if 'resource_exhausted' in low or 'quota exceeded' in low or 'http 429' in low or 'five hour limit' in low:
        # Exact reset duration (e.g. "Your quota will reset after 1h48m41s.")
        for h_s, m_s, s_s in reversed(re.findall(r'reset after (?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?', low)):
            if h_s or m_s or s_s:
                secs = int(h_s or 0) * 3600 + int(m_s or 0) * 60 + int(s_s or 0)
                if secs > 0:
                    return int(base_now + min(secs + 60, 6 * 3600))
        return int(base_now + GEMINI_QUOTA_BACKOFF)
    return None


def gate_open(gate, cache):
    """{'all_views': [set ids]}: every module of those sets has all four views for every race with a base view."""
    key = json.dumps(gate, sort_keys=True)
    if key not in cache:
        races = sorted(p.name for p in (ROOT / 'base_views').iterdir() if (p / 'front.png').exists())
        missing = 0
        for set_id in gate.get('all_views', []):
            jobs = [j for stage in ('processing_views', 'multiview_ready', 'processing', 'completed')
                    for j in (ROOT / stage).glob(f'{set_id}--*')]
            modules = {m.name for j in jobs for m in (j / 'human_male').glob('*') if (m / 'front.png').exists()}
            for race in races:
                for module in modules or {'?'}:
                    if not any(all((j / race / module / f'{v}.png').exists() for v in ('front', *VIEWS))
                               for j in jobs):
                        missing += 1
        cache[key] = missing == 0
    return cache[key]


STAGES = ('processing_views', 'multiview_ready', 'processing', 'completed', 'failed')


def current_paths(text):
    """Point `<stage>/<set>--<id>/` paths at the stage the job is in now (jobs move on after a task is queued)."""
    def fix(match):
        job = match.group(2)
        stage = next((s for s in STAGES if (ROOT / s / job).is_dir()), match.group(1))
        return f'/{stage}/{job}/'
    return re.sub(r'/(processing_views|multiview_ready|processing|completed|failed)/([^/\s]+--[0-9a-f]{12})/', fix, text)


def pause_reason():
    try:
        return json.loads(PAUSE.read_text()).get('reason', 'PAUSE file')
    except (OSError, ValueError, AttributeError):
        return 'PAUSE file'


def views_paused():
    """PAUSE stops new image jobs only when its scope lists "views" (a manual pause; a file without a scope pauses
    everything). A screen-on pause has scope ["conversions"]: view generation keeps running (user, 2026-10-26)."""
    if not PAUSE.exists():
        return False
    try:
        scope = json.loads(PAUSE.read_text()).get('scope')
    except (OSError, ValueError, AttributeError):
        return True
    return scope is None or 'views' in scope


# Windows (2026-11-08): the .sh launcher runs under Git Bash (never WSL's bash.exe), and there is no pgrep.
SHELL = [os.environ.get('GIT_BASH') or 'C:/Program Files/Git/bin/bash.exe'] if os.name == 'nt' else []


def monsters_root():
    """`characters/monsters/aaa` beside this project (`$IMAGETO3D_MONSTERS` overrides, like tools/preview/monsters.py)."""
    override = os.environ.get(MONSTERS_ENV)
    return Path(override) if override else ROOT.parent / 'monsters' / 'aaa'


def launcher_root(task):
    """The project a task's Codex jobs run in: this one, or the monster pipeline for `"launcher": "monsters"`. Its
    `tools/codex_imagegen.sh` is the launcher, its working directory and `.codex_jobs/<job>/` the job folder."""
    launcher = task.get('launcher') or 'imageto3d'
    if launcher == 'imageto3d':
        return ROOT
    if launcher == 'monsters':
        return monsters_root()
    raise ValueError(f'unknown launcher {launcher!r} (expected one of {LAUNCHERS})')


def job_alive(job, status, root=None):
    """A job this runner did not start (runner restarted): pgrep on Linux; on Windows it checks the .done marker,
    the launcher process (after a 30 s grace period when psutil is available) and the timeout. `root` is the
    launcher's project (ROOT by default)."""
    if os.name != 'nt':
        return subprocess.run(['pgrep', '-f', f'codex_imagegen.sh {job} '], capture_output=True).returncode == 0
    if ((root or ROOT) / '.codex_jobs' / job / '.done').exists():
        return False
    try:
        started = datetime.fromisoformat(status['jobs'][-1]['started'])
    except (KeyError, IndexError, ValueError):
        return False
    elapsed = (datetime.now() - started).total_seconds()
    if elapsed >= 5400 + 600:
        return False
    if elapsed >= 30:
        try:
            import psutil  # noqa: F401
        except ImportError:
            return True
        return launcher_alive(job)
    return True


VALIDATORS = ('rgba_png',)
MIN_SHARE = png_check.MIN_SHARE   # validate rgba_png: at least this share of fully transparent AND of fully opaque pixels
PROVENANCE_REASON = 'provenance'  # status `reason` of a task whose images are valid but whose provenance record is not


def png_problem(path):
    """None when `path` passes png_check.png_problem (validate "rgba_png"), else why not."""
    return png_check.png_problem(path)


def provenance_paths(task):
    """The task's provenance files: relative names against the directory of its first output, absolute paths as they are."""
    base = Path(task['outputs'][0]).parent if task.get('outputs') else ROOT
    return [Path(name) if Path(name).is_absolute() else base / name for name in task.get('provenance') or []]


def validation_problems(task):
    """[(path, reason)] of a finished task's outputs / provenance that fail its `validate` / `provenance` rules ([] = valid).
    The rules are png_check's (image: png_problem; provenance: provenance_problem = exists and is a JSON OBJECT)."""
    problems = []
    rule = task.get('validate')
    if rule and rule not in VALIDATORS:
        problems.append((None, f'unknown validate rule {rule!r} (expected one of {VALIDATORS})'))
    elif rule == 'rgba_png':
        for out in task['outputs']:
            reason = png_problem(out)
            if reason:
                problems.append((Path(out), reason))
    for path in provenance_paths(task):
        reason = png_check.provenance_problem(path)
        if reason:
            problems.append((path, reason))
    return problems


def provenance_only(task, problems):
    """True when every problem is a provenance file's: the images themselves are usable, so nothing is generated again."""
    return png_check.provenance_only(problems, provenance_paths(task))


def set_aside(path, stamp):
    """Rename an invalid output / provenance file to `<name>.invalid-<stamp>` (kept, never deleted); returns the new name."""
    target = path.with_name(f'{path.name}.invalid-{stamp}')
    n = 1
    while target.exists():
        n += 1
        target = path.with_name(f'{path.name}.invalid-{stamp}-{n}')
    path.rename(target)
    return target.name


def reject_outputs(task, problems):
    """Set aside the files that failed validation (kept as `<name>.invalid-<stamp>`) so a retry generates the images again.
    A valid image is never set aside: when only provenance failed (provenance_only) just the unusable provenance files move and
    the images stay for the provenance repair. Returns the names set aside."""
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S')
    bad = {p for p, _ in problems if p is not None}
    moved = []
    for path in sorted(bad):
        if path.is_file():
            try:
                moved.append(set_aside(path, stamp))
            except OSError:
                pass
    return moved


def complete(task, status, name, word='DONE'):
    """Mark a task with valid outputs done: framing flags are recorded and reported, never acted on."""
    for key in ('error', 'reason'):
        status.pop(key, None)
    flags = {}
    for base, out in task['checks']:
        check = subprocess.run([sys.executable, str(ROOT / 'tools/check_framing.py'), check_base(base, out), out],
                               capture_output=True, text=True, cwd=ROOT)
        flags[Path(out).name] = [l.strip() for l in check.stdout.splitlines()
                                 if l.strip().startswith('-')] if check.returncode else []
    status['state'], status['checks'] = 'done', flags
    bad = {k: v for k, v in flags.items() if v}
    emit(f'{word} {name}: ' + (f'flags={json.dumps(bad)}' if bad else 'ok'))


def provenance_repaired(task, status):
    """A task that failed for its provenance only (reason PROVENANCE_REASON) and now validates: every provenance file is a JSON
    object again (cheap check first) and the images still pass."""
    if status.get('state') != 'failed' or status.get('reason') != PROVENANCE_REASON:
        return False
    if any(png_check.provenance_problem(path) for path in provenance_paths(task)):
        return False
    return not validation_problems(task)


def describe(problems):
    return '; '.join(f'{p.name if p is not None else "task"}: {reason}' for p, reason in problems)


def launch_withdrawn(task):
    """Right before a spawn (finding 10): (state, reason) when the task must not be launched now, else None. The descriptor is
    read again: deleted -> ('cancelled', 'task withdrawn'), changed or unreadable -> ('pending', ...). Its guard
    {file, key, value} must name an existing JSON file whose `key` equals `value`, else ('cancelled', 'guard: withdrawn')."""
    path = TASKS / f'{task["name"]}.json'
    if not path.exists():
        return 'cancelled', 'task withdrawn'
    try:
        fresh = load(path)
    except (OSError, ValueError):
        return 'pending', 'task descriptor unreadable right before the launch'
    if fresh != task:
        return 'pending', 'task descriptor changed since it was read'
    guard = fresh.get('guard')
    if guard is None:
        if fresh.get('launcher') == 'monsters':   # every app-published monster task carries its pick guard (recheck review, row 10)
            return 'cancelled', 'guard: missing (a monster task without its pick guard is never launched)'
        return None
    if not (isinstance(guard, dict) and isinstance(guard.get('file'), str) and guard['file'] and isinstance(guard.get('key'), str)
            and 'value' in guard):
        return 'cancelled', 'guard: malformed'
    try:
        data = json.loads(Path(guard['file']).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return 'cancelled', 'guard: withdrawn'
    if not isinstance(data, dict) or guard['key'] not in data or data[guard['key']] != guard['value']:
        return 'cancelled', 'guard: withdrawn'
    return None


INSTANCE_LOCK = 'view_runner.lock'
LOCK_OFFSET = 1 << 20   # Windows: the locked byte, far past the pid text (as pipeline_supervisor.py / claim_lock.py)


def acquire_instance_lock():
    """The runner's single-instance OS byte lock (BATCH/view_runner.lock); the open handle, or None when another runner
    holds it. The kernel frees it when the holder dies; the file is never deleted."""
    path = BATCH / INSTANCE_LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(LOCK_OFFSET)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            finally:
                handle.seek(0)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f'{os.getpid()}\n'.encode())
    handle.flush()
    return handle


def launcher_alive(job):
    """True when a launcher process for `job` still runs (its command line names codex_imagegen.sh / agy_imagegen and the job)."""
    if os.name != 'nt':
        return subprocess.run(['pgrep', '-f', f'(codex_imagegen\\.sh|agy_imagegen\\.sh|agy_imagegen_helper\\.py) .* {job} '],
                              capture_output=True).returncode == 0
    try:
        import psutil
    except ImportError:
        return False
    for proc in psutil.process_iter(['cmdline']):
        line = ' '.join(proc.info['cmdline'] or ()).replace('\\', '/')
        if ('codex_imagegen.sh' in line or 'agy_imagegen.sh' in line or 'agy_imagegen_helper.py' in line) and f' {job} ' in f'{line} ':
            return True
    return False


def reconcile_launching():
    """Start-up: settle every task a previous runner left in `launching` (it stopped between the reservation and the spawn
    being recorded): adopted as `running` when its job folder exists or its launcher still runs, else back to `pending`."""
    for path in sorted(STATUS.glob('*.json')):
        status = load(path)
        if not isinstance(status, dict) or status.get('state') != 'launching':
            continue
        name = path.stem
        task = load(TASKS / path.name) or {}
        jobs = status.setdefault('jobs', [])
        job = status.get('job') or (jobs[-1]['job'] if jobs else None)
        try:
            root = launcher_root(task)
        except ValueError:
            root = ROOT
        if job and ((root / '.codex_jobs' / job).exists() or launcher_alive(job)):
            if not jobs or jobs[-1].get('job') != job:
                jobs.append({'job': job, 'started': status.get('started') or datetime.now().isoformat(timespec='seconds')})
            status['state'] = 'running'
            emit(f'ADOPT {name}: {job} was launched before the runner restarted')
        else:
            if jobs and jobs[-1].get('job') == job:
                jobs.pop()
            status['state'] = 'pending'
            emit(f'RESET {name}: {job} was reserved but never launched; pending again')
        status.pop('job', None)
        status.pop('started', None)
        save(path, status)


def run(args):
    """Jobs are tracked by their .codex_jobs/<job>/.done marker, so a restarted runner adopts jobs still in flight. One
    instance only (view_runner.lock); returns 1 at once when another runner holds it."""
    handle = acquire_instance_lock()
    if handle is None:
        print(f'view_batch run is already running ({BATCH / INSTANCE_LOCK} is held); exiting', file=sys.stderr)
        return 1
    try:
        reconcile_launching()
        return _run_loop(args)
    finally:
        handle.close()


def _run_loop(args):
    procs = {}
    backend_pause = {'codex': 0.0, 'gemini': 0.0}
    next_turn = 0
    idle_reported, low_disk, paused = False, False, False
    while True:
        tasks = sorted((t for t in (load(p) for p in TASKS.glob('*.json')) if t), key=lambda t: (t['priority'], t['name']))
        statuses = {t['name']: load(STATUS / f'{t["name"]}.json') or {'state': 'pending', 'attempts': 0, 'jobs': []}
                    for t in tasks}
        for task in tasks:
            name, status = task['name'], statuses[task['name']]
            if provenance_repaired(task, status):   # finding 15: the record was repaired, the good image was never regenerated
                complete(task, status, name, word='REPAIRED')
                save(STATUS / f'{name}.json', status)
                continue
            if status['state'] != 'running':
                continue
            job = status['jobs'][-1]['job']
            try:
                root = launcher_root(task)
            except ValueError:   # the task file was edited after the job started: fall back to this project
                root = ROOT
            jobdir = root / '.codex_jobs' / job
            alive = (name in procs and procs[name].poll() is None) or (name not in procs and job_alive(job, status, root))
            if not (jobdir / '.done').exists() and alive:
                continue
            procs.pop(name, None)
            exit_code = (jobdir / 'exit_code').read_text().strip() if (jobdir / 'exit_code').exists() else 'lost'
            missing = [o for o in task['outputs'] if not Path(o).exists()]
            reset = limit_reset(jobdir / 'log.txt')
            status['jobs'][-1]['exit'] = exit_code
            if missing and reset:
                used_backend = status['jobs'][-1].get('backend') or 'codex'
                if used_backend not in CONCRETE_BACKENDS:
                    used_backend = 'codex'
                pad = 0 if used_backend == 'gemini' else 120
                backend_pause[used_backend] = max(backend_pause[used_backend], reset + pad)
                status['state'] = 'pending'
                label = 'Gemini/Antigravity capacity/limit' if used_backend == 'gemini' else 'Codex usage limit'
                emit(f'LIMIT {name}: {label}, {used_backend} paused until '
                     f'{datetime.fromtimestamp(backend_pause[used_backend]):%Y-%m-%d %H:%M}')
            elif missing:
                status['attempts'] += 1
                status['state'] = 'failed' if status['attempts'] >= task['max_attempts'] else 'pending'
                emit(f'{"FAILED" if status["state"] == "failed" else "RETRY"} {name}: missing '
                     f'{[Path(m).name for m in missing]} (job {job}, exit {exit_code})')
            elif (task.get('validate') or task.get('provenance')) and (problems := validation_problems(task)):
                moved = reject_outputs(task, problems)
                status['attempts'] += 1
                status['error'] = describe(problems)
                if provenance_only(task, problems):
                    # the images are good: never regenerated for a record (finding 15). Terminal until the provenance is repaired.
                    status['state'], status['reason'] = 'failed', PROVENANCE_REASON
                    emit(f'FAILED {name}: provenance ({status["error"]}; job {job}, exit {exit_code}); the image(s) are kept'
                         + (f'; set aside {moved}' if moved else ''))
                else:
                    status.pop('reason', None)
                    status['state'] = 'failed' if status['attempts'] >= task['max_attempts'] else 'pending'
                    emit(f'{"FAILED" if status["state"] == "failed" else "RETRY"} {name}: invalid output ({status["error"]}; job {job}, '
                         f'exit {exit_code})' + (f'; set aside {moved}' if moved else ''))
            else:
                complete(task, status, name)
            save(STATUS / f'{name}.json', status)
        running = [t for t in tasks if statuses[t['name']]['state'] == 'running']
        cache = {}
        pending = [t for t in tasks if statuses[t['name']]['state'] == 'pending'
                   and (not t.get('gate') or gate_open(t['gate'], cache))]
        gated = sum(1 for t in tasks if statuses[t['name']]['state'] == 'pending') - len(pending)
        if not running and not pending:
            if not idle_reported:
                emit(f'IDLE: queue empty' + (f' ({gated} gated task(s) waiting)' if gated else ''))
            if args.exit_when_idle and not gated:
                return
            idle_reported = True
        else:
            idle_reported = False
        free = shutil.disk_usage(ROOT).free
        if not PAUSE.exists():
            paused = False
        if views_paused():
            if not paused and pending:
                emit(f'PAUSED ({pause_reason()}); not starting jobs (running ones continue)')
                paused = True
        elif free < MIN_FREE and pending:
            if not low_disk:
                emit(f'LOW DISK: {free / 2**30:.1f} GB free (minimum {MIN_FREE // 2**30} GB); not starting jobs')
            low_disk = True
        elif pending:
            low_disk = False
            now = time.time()
            mode = read_image_backend(getattr(args, 'backend', None))
            parallel = read_parallel(args.parallel)
            running_counts = {'codex': 0, 'gemini': 0}
            for rt in running:
                rjobs = statuses[rt['name']].get('jobs') or []
                rb = (rjobs[-1].get('backend') if rjobs else None) or 'codex'
                if rb in running_counts:
                    running_counts[rb] += 1
            batch_to_launch = pending[:max(0, parallel - len(running))]
            launched_gemini = 0
            for task in batch_to_launch:
                status = statuses[task['name']]
                try:
                    root = launcher_root(task)
                except ValueError as exc:   # a misspelt launcher or a missing monster root must not crash the runner
                    status['state'] = 'failed'
                    save(STATUS / f'{task["name"]}.json', status)
                    emit(f'FAILED {task["name"]}: {exc}')
                    continue
                codex_ok = (task.get('launcher', 'imageto3d') == 'imageto3d') or (root / 'tools' / 'codex_imagegen.sh').is_file()
                if mode == 'codex' and not codex_ok:
                    status['state'] = 'failed'
                    save(STATUS / f'{task["name"]}.json', status)
                    emit(f'FAILED {task["name"]}: launcher script missing: {root / "tools" / "codex_imagegen.sh"}')
                    continue
                backend, next_turn = pick_backend(mode, running_counts, backend_pause, now, next_turn, codex_ok=codex_ok)
                if backend is None:
                    continue
                if backend == 'gemini' and launched_gemini > 0:
                    time.sleep(GEMINI_STAGGER_S)
                    now = time.time()
                if task.get('validate') == 'rgba_png':   # an invalid existing output is generated again, never kept (finding 17)
                    invalid = [(Path(o), r) for o in task['outputs'] if Path(o).exists() and (r := png_problem(o))]
                    if invalid:
                        moved = reject_outputs(task, invalid)
                        emit(f'INVALID {task["name"]}: {describe(invalid)}; set aside {moved}')
                existing = [o for o in task['outputs'] if Path(o).exists()]
                missing = [o for o in task['outputs'] if not Path(o).exists()]
                fix = current_paths if root == ROOT else str   # monster tasks name no processing_views job folders
                prompt = fix(task['prompt'])
                if existing:
                    prompt = (f'RESUME NOTE: a previous run of this task already saved {existing}. Keep those files '
                              f'unchanged (do not regenerate or overwrite them, but use them as references where the '
                              f'task says so); generate only the missing outputs: {missing}. Append to the existing '
                              f'records instead of replacing them. Attempt limits apply to THIS run only: attempts recorded by earlier runs do '
                              f'not count, so you have the full number of fresh attempts for each missing output.\n\n') + prompt
                number = len(status['jobs']) + 1
                while (root / '.codex_jobs' / f'{task["name"]}-a{number:02d}').exists():
                    number += 1   # a re-created task (e.g. a redone gnome) must not adopt an old run's finished job folder
                job = f'{task["name"]}-a{number:02d}'
                prompt_file = BATCH / 'prompts' / f'{job}.md'
                prompt_file.parent.mkdir(parents=True, exist_ok=True)
                prompt_file.write_text(prompt)
                # reservation BEFORE the spawn: a runner stopped in between is reconciled at its next start (finding 10)
                started = datetime.now().isoformat(timespec='seconds')
                status.update(state='launching', job=job, started=started)
                status['jobs'].append({'job': job, 'started': started, 'backend': backend})
                save(STATUS / f'{task["name"]}.json', status)
                withdrawn = launch_withdrawn(task)   # the descriptor and its guard, read again right before the spawn (finding 10)
                if withdrawn:
                    state, reason = withdrawn
                    status['jobs'].pop()
                    status.pop('job', None)
                    status.pop('started', None)
                    status['state'] = state
                    if state == 'cancelled':
                        status['reason'] = reason
                    save(STATUS / f'{task["name"]}.json', status)
                    prompt_file.unlink(missing_ok=True)
                    emit(f'{"CANCELLED" if state == "cancelled" else "CHANGED"} {task["name"]}: {reason}; {job} not launched')
                    continue
                try:
                    if backend == 'gemini':
                        cmd = [sys.executable, '-X', 'utf8', str(ROOT / 'tools/agy_imagegen_helper.py'), 'run',
                               '--workdir', str(root), job, str(prompt_file), *(fix(r) for r in task['refs'])]
                        env = {**os.environ, 'AGY_TIMEOUT': '5400', 'AGY_WORKDIR': str(root), 'AGY_PYTHON': sys.executable}
                    else:
                        cmd = [*SHELL, str(root / 'tools/codex_imagegen.sh'), job, str(prompt_file),
                               *(fix(r) for r in task['refs'])]
                        env = {**os.environ, 'CODEX_TIMEOUT': '5400'}
                    procs[task['name']] = subprocess.Popen(
                        cmd, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                except OSError as exc:   # nothing was started: back to pending, the reservation is dropped
                    status['jobs'].pop()
                    status['state'] = 'pending'
                    status.pop('job', None)
                    status.pop('started', None)
                    save(STATUS / f'{task["name"]}.json', status)
                    emit(f'RETRY {task["name"]}: could not start {job} ({exc})')
                    continue
                status['state'] = 'running'
                status.pop('job', None)
                status.pop('started', None)
                save(STATUS / f'{task["name"]}.json', status)
                running_counts[backend] += 1
                emit(f'START {job}' + (f' [{backend}]' if (backend != 'codex' or mode == 'both') else ''))
                if backend == 'gemini':
                    launched_gemini += 1
        time.sleep(10)


def show_status(_args):
    counts = {}
    for path in sorted(TASKS.glob('*.json')):
        state = (load(STATUS / path.name) or {}).get('state', 'pending')
        counts[state] = counts.get(state, 0) + 1
        if state in ('running', 'failed'):
            print(f'{state:8} {path.stem}')
    print(json.dumps(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    views = sub.add_parser('add-views')
    views.add_argument('job')
    views.add_argument('--races')
    views.add_argument('--extra-file', help='text added after the design line (e.g. plate section rules)')
    views.add_argument('--priority', type=int, default=2)
    fronts = sub.add_parser('add-fronts')
    fronts.add_argument('set_id')
    fronts.add_argument('--design-job', required=True)
    fronts.add_argument('--races', required=True)
    fronts.add_argument('--extra-file', help='text appended to every prompt (e.g. plate section rules)')
    fronts.add_argument('--priority', type=int, default=1)
    concepts = sub.add_parser('add-concepts')
    concepts.add_argument('briefs')
    concepts.add_argument('--after-views', help='comma-separated set ids whose all-race views must be complete first')
    concepts.add_argument('--extra-file', help='series rules added before the concept list')
    concepts.add_argument('--outfits-per-job', type=int, default=5)
    concepts.add_argument('--armor-per-job', type=int, default=3)
    concepts.add_argument('--priority', type=int, default=5)
    runner = sub.add_parser('run')
    runner.add_argument('--parallel', type=int, default=4)
    runner.add_argument('--backend', choices=IMAGE_BACKENDS, default=None, help='override settings.json image_backend (codex | gemini | both)')
    runner.add_argument('--exit-when-idle', action='store_true')
    sub.add_parser('status')
    args = parser.parse_args()
    BATCH.mkdir(parents=True, exist_ok=True)
    result = {'add-views': add_views, 'add-fronts': add_fronts, 'add-concepts': add_concepts, 'run': run,
              'status': show_status}[args.command](args)
    if args.command == 'run' and result:
        sys.exit(result)


if __name__ == '__main__':
    main()
