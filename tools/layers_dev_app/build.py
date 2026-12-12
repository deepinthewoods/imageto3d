"""The layer builder as a tool (pipeline v2, phase 2): per-module API, fingerprint, validated atomic publish, CLI.

    python tools/layers/build.py module <module_dir> --lod 0p2 [--out DIR] [--cpu] [--force] [--expect-source-sha256 HEX] [--mirror left:1.0]
                                                                [--arm-align hand] [--stitch weld|strip|socket|garment]
                                                                [--stitch-pack]
    python tools/layers/build.py bare <race> [--out DIR] [--cpu] [--force]
    python tools/layers/build.py parity <ref_dir> <ref_set> <new_dir> [--lod 0p2] [--json FILE]

    build_module(module_dir, lod, out_root=None, gpu=True, force=False, expect_source_sha256=None, mirror=None) -> dict    every slot of one module at one LOD
    build_bare(race, out_root=None, gpu=True, force=False) -> dict                 the game body's own layers of a race

What is built is the prototype's layer code (layers.py / geodiv.py / shell_slots.py / pieces.py, moved here from experiments/shell_slots_20261122/);
this file adds the contract around it:

  * a fingerprint (sha256 over the code AND every repo-local file the build imports, the body caches, the module's identity (set/job/race/module),
    its fit + LOD files and the LOD) names the build: build_id = '<lod>-<fp[:12]>' ('bare-<fp[:12]>' for bare layers). A published build whose pointer
    carries the same fingerprint and that VALIDATES (build.json, every required slot's GLB + JSON, every GLB parsed whole, the morph target 'fill')
    is returned as it is (status 'current'); `force` skips that and builds anyway (CPU / GPU comparisons).
  * the build is written into <out_root>/.attempt-<tag>-<fp12>-<pid>/, checked (every required slot of the module, see REQUIRED SLOTS below), then,
    under the exclusive lock <out_root>/.publish.lock: the fingerprint is recomputed (changed inputs: the attempt is discarded, status 'failed',
    'inputs changed during build', retryable), a valid build with the same fingerprint is adopted when one is already there, otherwise the attempt is
    renamed to <out_root>/<build_id>/ and the per-LOD pointer <out_root>/current_<lod>.json ('current_bare.json') is replaced atomically. A damaged
    existing build folder is never rewritten: the new build gets the id '<lod>-<fp12>-r<n>'. A failure writes <out_root>/last_failure.json (only from a
    worker whose inputs are still the current ones) and leaves the pointers and every earlier build as they were. Old builds are never deleted here.

REQUIRED SLOTS (a missing one fails the build, e.g. 'no garment found for lower_leg.r (boot)'): outfit -> outfit (+ outfit_above_knee and
outfit_above_ankle where the body has legs / feet: the outfit above each shoe join, user 2026-11-28); body_armor -> torso;
right_gauntlet_boot -> lower_arm.l/.r + lower_leg.l/.r, the leg slots only where the race's game body has legs (layers.slots(), the gnome has none);
bare -> head, torso, lower_arm.l/.r (+ lower_leg.l/.r and foot.l/.r where the body has legs / feet). `required_slots(kind, race)` gives that list
from the race's game body cache (leg / foot faces present or not); a stored build must name EXACTLY that list (validate_build).
OPTIONAL SLOTS (`optional_slots(kind, race)`): an outfit's SHOES, lower_leg.l/.r (knee join) and foot.l/.r (ankle join). They are built only
when the right leg has footwear below that join (a barefoot outfit has none), always as a pair; build.json lists the built ones as `optional`
and its slot map is exactly required + optional. A gauntlet module's optional pair is lower_arm_handfit.r/.l (the gloves with the hand turned onto
the game hand, geodiv.fit_glove_hand; always attempted, absent when the fit is skipped or fails; `metrics.hand_fit` says what happened) and,
only where the race has legs, lower_leg_footfit.r/.l (the boots with the boot foot moved onto the game foot, geodiv.fit_boot_foot; the same rules,
`metrics.foot_fit`); the app's per-race checkboxes pick which gloves / boots are used.
CONTRACT: build.json `contract` (CONTRACT = 2 since the shoe joins). A build without the key is contract 1, from before 2026-11-28 (an outfit
is the single `outfit` layer, bare layers have no foot.l/.r): it is validated against the contract-1 lists and stays a valid publication, so
the sets approved before the change keep loading; a rebuild publishes contract 2.
CONTRACT 3 (2026-12-03, the outfit hand joins; README "Outfit hand joins"): an outfit's OPTIONAL slots add its generated arm ends forearm_gen.r/.l and
hand_gen.r/.l on a body with both whole arms (body_arm_sides; each on its own: no left / right pair rule, ARM_END_LIMBS, never mirrored_from_right),
and the bare layers require hand.l/.r where the body has hands. Contract-2 records (outfit layers with their own hands, bare without hand.*) stay
valid. build.json `metrics.hands` (layers.pick_hands + pieces) and `metrics.arm_fit` (geodiv.fit_outfit_arms) record what the outfit build did.
CONTRACT 4 (user 2026-12-10, the arm ends of the other side; README "Outfit hand joins"): an outfit's OPTIONAL slots add, on the same bodies, the
reflections of its arm ends: forearm_gen_fromr.l / hand_gen_fromr.l (the right arm's, worn on the left; listed in `metrics.mirrored_from_right`) and
forearm_gen_froml.r / hand_gen_froml.r (the left arm's, worn on the right; `metrics.mirrored_from_left`), each on its own like the arm ends
(ARM_END_MIRROR_SLOTS; `metrics.hands.mirrored` says which were built). Nothing else changed: contract-3 records (no mirrored arm ends) stay valid.

MIRROR (user 2026-11-29; outfit_mirror.py): `--mirror none | left[:snap[:hand_join]] | right[:snap]` (build_module `mirror` = the same spec, or a choice
dict) builds an OUTFIT unit as its anatomical-left / right half plus the reflection (the shoes always from the right; snap = the centre
snap in % of the model's height; with Left the hand join `wrist` (default, no suffix: 'left:1.0'), `elbow` or `mirrored`: 'left:1.0:elbow' = the
right forearm + hand at the elbow ring, 'left:1.0:mirrored' = the left half's own hand; Right has none). The choice is part of the fingerprint ('mirror=left:1.0'; nothing is added without one, so an unmirrored
unit keeps the fingerprint and build id it would have had) and is recorded as build.json `mirror` (the spec) and `metrics.mirror`.

ARM ALIGN (user 2026-12-10; README "Hand-aligned arm fit"): `--arm-align hand` (build_module `arm_align='hand'`) builds the OPTIONAL variant of an
UNMIRRORED outfit unit whose arm fit anchors on the visible bare hand (geodiv.fit_outfit_arms `anchor='hand'`). It is a build of its own BESIDE
the unit's normal build: the option is part of the fingerprint ('arm_align=hand'; nothing is added without it), the build id is
'<lod>__hand-<fp[:12]>', the pointer `current_<lod>__hand.json` and the failure file `last_failure__hand.json` (`variant_tag`, `pointer_name`,
`failure_name`); `current_<lod>.json` and `last_failure.json` are never touched by it. build.json records `arm_align: 'hand'` (absent on every
other build) and `metrics.arm_fit.mode: 'hand'`. Not with a Mirror choice and not for another kind (a failed result, nothing written).

STITCH (user 2026-12-11; README "Stitch methods"): `--stitch weld | strip | socket | garment` (build_module `stitch`) picks how the LIMB pieces
(the gloves / boots of a right_gauntlet_boot module, an outfit's shoes) end at their joint; `weld` (the default, also None) is the build as it has
always been. Another method is part of the fingerprint ('stitch=strip'; nothing is added for weld, so a default build keeps its fingerprint) and is
recorded as build.json `stitch` and `metrics.stitch` ({slot: {method, constants, counts}}); absent on a welded build. A 'garment' build also
writes the limb under each piece (<slot>_under.glb / .json): recorded as build.json `under` = {slot: {glb, json, faces, size, sha256}}
(not slots of the contract; absent on every other build). Phase 1: for scratch builds
(`--out`); the pointer and build id are the unit's normal ones, so do not publish one into a unit's own layers folder. Not for body_armor.

STITCH PACK (user 2026-12-11: "just do all of them and have them selectable quickly in the web app"; README "Stitch pack"): `--stitch-pack`
(build_module `stitch_pack`) builds, BESIDE the unit's normal build and never in place of it, ONE extra build that holds only the unit's LIMB
pieces, once per non-weld method (PACK_METHODS), from one shared run of the layer code (`pack_layers`). Its tag is '<lod>__stitch': build id
'<lod>__stitch-<fp[:12]>', pointer `current_<lod>__stitch.json`, failure file `last_failure__stitch.json`; the unit's own pointer and failure
file are never touched. Its fingerprint is `stitch_pack_fingerprint(the unit's normal fingerprint)`, so a pack is stale exactly when the
unit's normal build is. Its slots have the layer code's own pack names '<slot>__<method>' (`pack_key`; files <slot>__<method>.glb /
.json), and the limb under a garment-only piece '<slot>__garment_under' (no morph target). build.json says `stitch_pack: true`, `methods`, `slots` (glb, json, faces,
size, sha256 as in every build), `metrics.stitch` ({pack slot: {method, ...}}), `metrics.skipped` ({pack slot: why}) and `metrics.pack`
(seconds per method, what the shared run reused); it has NO `contract` / `required` / `optional` (`validate_pack` is its contract: only
pack slots of the kind's limb pieces, at least one). A method that fails for a piece is skipped (the others are still published); a pack
with no piece at all is a failed build. With the unit's Mirror choice (`--mirror`, part of the normal fingerprint) as for the normal
build; never with `--arm-align` (the arm fit does not change a shoe) or `--stitch`. Not for body_armor.

RADIAL MORPHS (user 2026-12-05; limb_morphs.py): the gloves of a right_gauntlet_boot build (lower_arm.*, lower_arm_handfit.*) have one more morph
target 'glove_size' (slimmer across the arm's bones, never shorter) and its boots (lower_leg.*, lower_leg_footfit.*) 'boot_top' (the shaft above the
knee ring flared out of the thigh). build.json `metrics.glove_size[slot]` / `metrics.boot_top[slot]` = the stats of a slot that has the target
(what the app reads for its Glove size / Boot tops sliders), `metrics.limb_morphs_skipped` = why a slot has none. No other kind is changed.
KNEE SIZE (user 2026-12-05; limb_morphs.py): the torso of a body_armor build of a plate set with knee cops has the morph target 'knee_cop' (each
knee cop scaled about its knee joint); `metrics.knee_cop.torso` = its stats (the app's Knee size slider), a module without knee cops has no key.

SHOULDER SPLIT (user 2026-12-03; layers.SHOULDER_SPLIT_RACES = gnome_female): the outfit layers and the body armour's torso of those races have a
SECOND morph target 'fill_shoulders' after 'fill' (fill = (1 - w) D, fill_shoulders = w D: the shoulder + neck region's share of the Amount move);
'fill' stays required everywhere, check_glb accepts any further targets. build.json `metrics.shoulders[slot]` = the region stats of such a slot
(its presence is what the app reads as "this slot has the Shoulders slider"), `metrics.inside_shoulders[slot]` = the region's inside curve
(`metrics.inside[slot]` is then the rest's).

SOURCE DIGEST: `--expect-source-sha256` (the sha256 of reduced/lod_error_<lod>.glb the 3D approval pinned) is checked before anything is built and
again under the publish lock; a mismatch is a failure 'source changed' (not retryable: the approval no longer describes this file).

POINTER REPAIR: a pointer whose content is not exactly the build.json of the valid build it names (cleared slot map, a copied pointer) is never
trusted: the build is re-adopted from its own build.json under the publish lock (status 'current'), before anything is built. The generation the
damaged pointer names is tried first (when it validates), then the newest valid '-r<n>' generation down to the base id (phase 3 re-check R9).

SLOT DIGESTS (phase 3 re-check R3): every slot entry of build.json (and so of the pointer) records the GLB's `size` and `sha256`, computed at
publication; `validate_build` (default `digests=True`) requires them and checks the bytes. A build whose bytes changed (a truncated slot) or that
has no digests (built before they were recorded) is invalid: never 'current', never adopted; the next build gets a fresh '-r<n>' id.

ADOPTION RECHECK (phase 3 re-check R9): every adoption path (current reuse, pointer repair, adopting an identical winner after a build, adopting
after a failed build) runs under the publish lock and rechecks the expected source digest and the fingerprint first (`_inputs_problem`).

One build per process is the production use (the layer lane starts a fresh process per task); repeated in-process calls are safe too (the
game-body caches are dropped when the body cache files change). The CLI prints the result dict as JSON on its LAST stdout line on every path
(argument errors, bad inputs, build failures); exit 0 for 'ok' / 'current', 1 for 'failed'.
"""
import argparse
import ast
import contextlib
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import time
import traceback
import zipfile
from pathlib import Path

for _v in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):      # one build per process; the callers run several processes
    os.environ.setdefault(_v, '1')

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
BASE_CACHE = ROOT / 'tools' / 'preview' / 'cache' / 'bases'
BARE_ROOT = ROOT / 'tools' / 'preview' / 'cache' / 'layers'
LODS = ('0p4', '0p2', '0p1', '0p8c', '0p4c', '0p2c', '0p1c')                # tools/tripo_pipeline/lod_levels.ALL (a literal: no new import in the fingerprint closure)
MORPH = 'fill'
FP_SCHEMA = 3                                                       # bump with a change of what the fingerprint covers
# Every repo-local file the build path loads (checked by test_build.test_fingerprint_dependency_closure against sys.modules + spec_from_file_location).
CODE_DEPS = ('tools/layers/layers.py', 'tools/layers/geodiv.py', 'tools/layers/shell_slots.py', 'tools/layers/pieces.py', 'tools/layers/build.py',
             'tools/layers/outfit_mirror.py', 'tools/layers/backfaces.py', 'tools/layers/visibility.py', 'tools/layers/limb_morphs.py',
             'tools/tripo_pipeline/body_fit.py', 'tools/tripo_pipeline/align_body.py', 'tools/tripo_pipeline/fit_lab.py',
             'tools/tripo_pipeline/gpu_geometry.py', 'tools/tripo_pipeline/rewear.py', 'tools/tripo_pipeline/portable.py',
             'tools/outfit_studio/core/transform.py', 'experiments/body_mask_20261104/bm_core.py')
MODULE_KINDS = ('outfit', 'body_armor', 'right_gauntlet_boot')
LEG_SLOTS = ('lower_leg.l', 'lower_leg.r')
FOOT_SLOTS = ('foot.l', 'foot.r')
ABOVE_KNEE, ABOVE_ANKLE = 'outfit_above_knee', 'outfit_above_ankle'   # the outfit above each shoe join (layers.ABOVE)
CONTRACT = 4                                                        # what a build written now holds (see CONTRACT in the module doc)
CONTRACTS = (1, 2, 3, 4)
SLOT_MIN = {'outfit': ('outfit',), 'body_armor': ('torso',), 'right_gauntlet_boot': ('lower_arm.l', 'lower_arm.r'),
            'bare': ('head', 'torso', 'lower_arm.l', 'lower_arm.r')}
HANDFIT_SLOTS = ('lower_arm_handfit.r', 'lower_arm_handfit.l')       # a gauntlet module's optional hand-fitted gloves (layers.HANDFIT, geodiv.fit_glove_hand)
FOOTFIT_SLOTS = ('lower_leg_footfit.r', 'lower_leg_footfit.l')       # ... and foot-fitted boots, only where the race has legs (layers.FOOTFIT, geodiv.fit_boot_foot)
HAND_SLOTS = ('hand.l', 'hand.r')                                    # the bare game hands (contract 3: the outfit hand joins' Game hands at the wrist)
ARM_END_SLOTS = ('forearm_gen.r', 'forearm_gen.l', 'hand_gen.r', 'hand_gen.l')   # an outfit's generated arm ends (layers.ARM_END_SLOTS, contract 3), each on its own
ARM_END_FROM_RIGHT = ('forearm_gen_fromr.l', 'hand_gen_fromr.l')    # the arm ends of the other side (layers.ARM_END_MIRRORED, contract 4): the right arm's reflected
ARM_END_FROM_LEFT = ('forearm_gen_froml.r', 'hand_gen_froml.r')     # onto the left, the left arm's onto the right; each on its own
ARM_END_MIRROR_SLOTS = ARM_END_FROM_RIGHT + ARM_END_FROM_LEFT
ARM_END_LIMBS = ('forearm_gen', 'hand_gen', 'forearm_gen_fromr', 'hand_gen_fromr', 'forearm_gen_froml', 'hand_gen_froml')   # (no left / right pair rule: a long sleeve can leave one forearm with nothing of its own)
SLOT_ALLOWED = {'outfit': ('outfit', ABOVE_KNEE, ABOVE_ANKLE), 'body_armor': ('torso',),
                'right_gauntlet_boot': ('lower_arm.l', 'lower_arm.r') + LEG_SLOTS + HANDFIT_SLOTS + FOOTFIT_SLOTS,
                'bare': ('head', 'torso', 'lower_arm.l', 'lower_arm.r') + LEG_SLOTS + FOOT_SLOTS + HAND_SLOTS}
SLOT_PROTOTYPE = {'outfit': ('outfit',), 'right_gauntlet_boot': ('lower_arm.l', 'lower_arm.r') + LEG_SLOTS, 'bare': ('head', 'torso', 'lower_arm.l', 'lower_arm.r') + LEG_SLOTS}   # what the prototype built (parity)
SLOT_LABEL = {'outfit': 'outfit', 'torso': 'armour', 'lower_arm': 'glove', 'lower_leg': 'boot', 'head': 'head', 'foot': 'shoe',
              'lower_arm_handfit': 'glove (hand fitted)', 'lower_leg_footfit': 'boot (foot fitted)', ABOVE_KNEE: 'outfit above the knee', ABOVE_ANKLE: 'outfit above the ankle',
              'hand': 'hand', 'forearm_gen': 'outfit forearm', 'hand_gen': 'outfit hand',
              'forearm_gen_fromr': 'outfit forearm (from the right)', 'hand_gen_fromr': 'outfit hand (from the right)',
              'forearm_gen_froml': 'outfit forearm (from the left)', 'hand_gen_froml': 'outfit hand (from the left)'}
RACE_RE = re.compile(r'[a-z][a-z0-9_]*')
BUILD_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')               # a build id (a single folder name)
SHA256_RE = re.compile(r'[0-9a-f]{64}')
LEG_PARTS = {'l': ('leg_stretch.l', 'foot.l'), 'r': ('leg_stretch.r', 'foot.r')}     # geodiv.lower_leg: the parts of a lower_leg slot
FOOT_PARTS = {'l': ('foot.l',), 'r': ('foot.r',)}                                    # layers.slots(): the part of a foot slot
ARM_PARTS = {s: (f'arm_stretch.{s}', f'forearm_stretch.{s}', f'hand.{s}') for s in 'lr'}   # layers.arm_parts: an arm with hand (ALL three parts)
ATTEMPT_STALE_S = 3600.0                                            # an '.attempt-*' older than this with no live owner process is abandoned
ATTEMPT_MAX_S = 24 * 3600.0                                         # ... and one older than this is abandoned whoever owns the pid (a reused pid)
LOCK_TIMEOUT_S = 300.0
SOURCE_CHANGED = 'source changed: the LOD GLB is not the one the 3D approval pinned (send the set back to 3D)'
ARM_ALIGN = ('hand',)                                               # the optional variants of an outfit unit's arm fit (layers.ARM_ALIGN; see ARM ALIGN in the module doc)
STITCH_METHODS = ('weld', 'strip', 'socket', 'garment')             # layers.STITCH_METHODS: how the limb pieces end at their joint (see STITCH in the module doc)
STITCH_KINDS = ('right_gauntlet_boot', 'outfit')                    # the kinds with limb pieces (layers.STITCH_LIMBS)
VARIANT_SEP = '__'                                                  # '<lod>__<variant>': the tag of a variant build (its pointer, build id, attempt folder, failure file)
STITCH_PACK = 'stitch'                                              # the variant name of a unit's stitch pack (tag '<lod>__stitch'; STITCH PACK in the module doc)
PACK_METHODS = STITCH_METHODS[1:]                                   # the methods a pack holds: every one but weld (the unit's normal build)
PACK_SEP = '__'                                                     # '<slot>__<method>': a pack's slot name (layers.PACK_SEP)
PACK_UNDER = '_under'                                               # '<slot>__garment_under': the limb under a garment-only piece (layers.UNDER_SUFFIX)
PACK_LIMBS = {'right_gauntlet_boot': ('lower_arm.l', 'lower_arm.r', 'lower_leg.l', 'lower_leg.r', 'lower_arm_handfit.r', 'lower_arm_handfit.l',
                                      'lower_leg_footfit.r', 'lower_leg_footfit.l'),
              'outfit': ('lower_leg.l', 'lower_leg.r', 'foot.l', 'foot.r')}        # the limb pieces of each kind (layers.stitch_of)
PACK_SLOT_RE = re.compile(r'(?P<slot>[a-z_]+\.[lr])__(?P<method>' + '|'.join(PACK_METHODS) + ')(?P<under>_under)?')


# ----------------------------------------------------------------------------------------------- fingerprint

def _file_hash(p):
    """sha256 of a file, or 'absent'. Source files are hashed with LF line endings (a CRLF checkout must not change the fingerprint)."""
    p = Path(p)
    if not p.is_file():
        return 'absent'
    b = p.read_bytes()
    if p.suffix in ('.py', '.json'):
        b = b.replace(b'\r\n', b'\n')
    return hashlib.sha256(b).hexdigest()


def _combine(parts):
    h = hashlib.sha256()
    for k, v in parts:
        h.update(f'{k}={v}\n'.encode())
    return h.hexdigest()


def code_parts():
    return [(f'code/{rel}', _file_hash(ROOT / rel)) for rel in CODE_DEPS]


def _code(code):
    """The code part of a fingerprint: `code_parts()` now, or the recorded list `code` ([[key, hash], ...]) of an EARLIER state of the code
    (tools/layers/restamp.py: what a build's fingerprint was before a code change that cannot have changed its output)."""
    return code_parts() if code is None else [(str(k), str(v)) for k, v in code]


def module_race(module_dir):
    return Path(module_dir).resolve().parts[-2]


def module_identity(module_dir):
    """'<set>/<job>/<race>/<module>': the pinned job a build belongs to (part of the fingerprint: the same bytes in another job or kind are another build)."""
    return '/'.join(Path(module_dir).resolve().parts[-4:])


def mirror_spec(mirror):
    """The canonical spec ('left:1.0', 'left:1.0:elbow') of a Mirror choice given as a spec string or a choice dict; None for no mirror. ValueError for a bad one."""
    import outfit_mirror
    if isinstance(mirror, dict):
        return outfit_mirror.spec(outfit_mirror.normalise(mirror.get('side'), mirror.get('snap'), mirror.get('hand_join')))
    return outfit_mirror.spec(outfit_mirror.parse(mirror))


def arm_align_spec(arm_align):
    """The canonical value of the arm-align option: None (no variant: None, '', 'none', False) or one of ARM_ALIGN ('hand'). ValueError for anything else."""
    if arm_align is None or arm_align is False or arm_align in ('', 'none'):
        return None
    if isinstance(arm_align, str) and arm_align in ARM_ALIGN:
        return arm_align
    raise ValueError(f'arm_align must be one of {ARM_ALIGN} (or none), got {arm_align!r}')


def stitch_spec(stitch):
    """None (the default method 'weld', also for None / '' / 'none') or the stitch method's name; ValueError for anything else."""
    if stitch is None or stitch is False or stitch in ('', 'none', 'weld'):
        return None
    if isinstance(stitch, str) and stitch in STITCH_METHODS:
        return stitch
    raise ValueError(f'stitch must be one of {STITCH_METHODS}, got {stitch!r}')


def pack_key(slot, method, under=False):
    """The name of a stitch pack's slot: '<slot>__<method>', the limb under a garment-only piece '<slot>__<method>_under'."""
    return f'{slot}{PACK_SEP}{method}{PACK_UNDER if under else ""}'


def stitch_pack_fingerprint(fingerprint):
    """The fingerprint of a unit's stitch pack: sha256 of its normal build's fingerprint + ':stitch-pack' (the app: builds.pack_fingerprint)."""
    return hashlib.sha256(f'{fingerprint}:stitch-pack'.encode()).hexdigest()


def variant_tag(lod, arm_align=None):
    """The tag of a module build: the LOD, or '<lod>__<variant>' for a variant build (`arm_align`). It names the pointer, the build id's first
    part, the attempt folder and the failure file, so a variant never shares any of them with the unit's normal build."""
    arm_align = arm_align_spec(arm_align)
    return f'{lod}{VARIANT_SEP}{arm_align}' if arm_align else lod


def pointer_name(tag):
    """'current_<tag>.json': current_0p2.json, current_bare.json, current_0p2__hand.json."""
    return f'current_{tag}.json'


def failure_name(tag):
    """'last_failure.json' for a normal build (a LOD or 'bare'), 'last_failure__<variant>.json' for a variant build's tag."""
    variant = str(tag or '').partition(VARIANT_SEP)[2]
    return f'last_failure{VARIANT_SEP}{variant}.json' if variant else 'last_failure.json'


def mirror_choice(module_dir):
    """The saved Mirror choice of a module folder (`<module>/mirror_choice.json`, written by the 3D tab): {'side', 'snap'} (+ 'hand_join' for Left's elbow / mirrored) or None. Outfit
    modules only (the file of another kind is ignored); an unreadable file counts as none here (the build itself reads it strictly: post_select)."""
    import outfit_mirror
    return outfit_mirror.read_choice(module_dir) if Path(module_dir).name == 'outfit' else None


def fingerprint_module(module_dir, lod, mirror=None, code=None, arm_align=None, stitch=None):
    """sha256 over the code (CODE_DEPS), the module identity and kind, the race's game body caches, the module's fit/align.json, the LOD GLB
    (+ colours npz), reduced/manifest.json and the LOD; with a Mirror choice (`mirror` = its spec, user 2026-11-29) also that spec. Without one
    nothing is added: the fingerprint of an unmirrored unit is what it was. `code`: see `_code` (restamp.py only). `arm_align` ('hand', user
    2026-12-10): the hand-aligned variant build's fingerprint ('arm_align=hand' is added; without it nothing is). `stitch` (user 2026-12-11): a
    limb stitch method other than 'weld' is added ('stitch=strip'); for weld / None nothing is."""
    module_dir = Path(module_dir).resolve()
    race = module_race(module_dir)
    red = module_dir / 'reduced'
    parts = [('schema', FP_SCHEMA), ('identity', module_identity(module_dir)), ('kind', module_dir.name)] + _code(code) + [
        (f'bases/{race}.npz', _file_hash(BASE_CACHE / f'{race}.npz')),
        (f'bases/{race}_rig.npz', _file_hash(BASE_CACHE / f'{race}_rig.npz')),
        ('fit/align.json', _file_hash(module_dir / 'fit' / 'align.json')),
        (f'reduced/lod_error_{lod}.glb', _file_hash(red / f'lod_error_{lod}.glb')),
        (f'reduced/lod_error_{lod}_colors.npz', _file_hash(red / f'lod_error_{lod}_colors.npz')),
        ('reduced/manifest.json', _file_hash(red / 'manifest.json')),
        ('lod', lod)]
    spec = mirror_spec(mirror) if mirror else None
    if spec:
        parts.append(('mirror', spec))
    arm_align = arm_align_spec(arm_align)
    if arm_align:
        parts.append(('arm_align', arm_align))
    stitch = stitch_spec(stitch)
    if stitch:
        parts.append(('stitch', stitch))
    return _combine(parts)


def fingerprint_bare(race, code=None):
    return _combine([('schema', FP_SCHEMA), ('kind', 'bare'), ('race', race)] + _code(code) +
                    [(f'bases/{race}.npz', _file_hash(BASE_CACHE / f'{race}.npz')), (f'bases/{race}_rig.npz', _file_hash(BASE_CACHE / f'{race}_rig.npz'))])


# ----------------------------------------------------------------------------------------------- files

def _write_json_atomic(path, obj):
    path = Path(path)
    tmp = path.with_name(f'{path.name}.tmp-{os.getpid()}')
    try:
        tmp.write_text(json.dumps(obj, indent=1, default=float), encoding='utf-8')
        for k in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:                                   # Windows: a reader has the target open for a moment
                if k == 9:
                    raise
                time.sleep(0.1 * (k + 1))
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


def _rename_dir(src, dst):
    for k in range(10):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if k == 9:
                raise
            time.sleep(0.2 * (k + 1))


def _pid_alive(pid):
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    if os.name == 'nt':
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)         # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259                                          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@contextlib.contextmanager
def _publish_lock(out_root, timeout=LOCK_TIMEOUT_S):
    """Exclusive per-output-root lock (<out_root>/.publish.lock; msvcrt byte lock on Windows, fcntl.flock elsewhere): the OS drops it when the
    process dies. Waits up to `timeout` seconds, then raises TimeoutError."""
    f = open(Path(out_root) / '.publish.lock', 'a+b')
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f'publish lock {Path(out_root) / ".publish.lock"} is held by another process') from None
                time.sleep(0.05)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                if os.name == 'nt':
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


def _clean_abandoned(out_root, keep=None):
    """Remove '.attempt-*' folders (and stray '*.tmp-<pid>' files) of builders that are gone: older than ATTEMPT_STALE_S with no live pid in the name, or
    older than ATTEMPT_MAX_S. Called under the publish lock."""
    now = time.time()
    for p in list(Path(out_root).glob('.attempt-*')) + list(Path(out_root).glob('*.tmp-*')):
        if keep is not None and p == keep:
            continue
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        m = re.search(r'-(\d+)$', p.name)
        pid = int(m.group(1)) if m else None
        if age > ATTEMPT_MAX_S or (age > ATTEMPT_STALE_S and (pid is None or not _pid_alive(pid))):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    p.unlink()


# ----------------------------------------------------------------------------------------------- GLB / build validation

_CT_SIZE = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
_NCOMP = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def check_glb(path, need_morph=False):
    """Parse a layer GLB completely: header and length, JSON chunk, BIN chunk length, buffers / views / accessors in range, every primitive's accessors
    and morph targets, material indices. Returns (problems [str], info {'faces', 'targets'}); with need_morph also the target MORPH on every mesh."""
    problems, info = [], {'faces': 0, 'targets': []}
    try:
        b = Path(path).read_bytes()
    except OSError as error:
        return [f'unreadable ({error})'], info
    if len(b) < 28:
        return ['truncated (shorter than a GLB header)'], info
    magic, version, total = struct.unpack_from('<4sII', b, 0)
    if magic != b'glTF' or version != 2:
        return ['not a glTF 2 binary'], info
    if total != len(b):
        return [f'length field {total} != file size {len(b)} (truncated?)'], info
    n, kind = struct.unpack_from('<II', b, 12)
    if kind != 0x4E4F534A or 20 + n + 8 > len(b):
        return ['bad JSON chunk'], info
    try:
        js = json.loads(b[20:20 + n])
    except ValueError:
        return ['JSON chunk does not parse'], info
    off = 20 + n
    blen, bkind = struct.unpack_from('<II', b, off)
    if bkind != 0x004E4942:
        return ['bad BIN chunk'], info
    if off + 8 + blen != len(b):
        return [f'BIN chunk length {blen} does not match the file ({len(b) - off - 8} bytes there)'], info
    bufs, views, accs = js.get('buffers') or [], js.get('bufferViews') or [], js.get('accessors') or []
    if len(bufs) != 1 or not 0 < bufs[0].get('byteLength', 0) <= blen:
        return [f'buffer length {bufs[0].get("byteLength") if bufs else None} does not fit the BIN chunk ({blen})'], info
    for i, v in enumerate(views):
        if v.get('buffer', 0) != 0 or v.get('byteOffset', 0) < 0 or v.get('byteOffset', 0) + v.get('byteLength', -1) > bufs[0]['byteLength'] or v.get('byteLength', -1) <= 0:
            problems.append(f'bufferView {i} outside the buffer')
    for i, a in enumerate(accs):
        v = views[a['bufferView']] if isinstance(a.get('bufferView'), int) and 0 <= a['bufferView'] < len(views) else None
        if v is None or a.get('componentType') not in _CT_SIZE or a.get('type') not in _NCOMP or a.get('count', 0) <= 0:
            problems.append(f'accessor {i} invalid')
            continue
        need = a.get('byteOffset', 0) + a['count'] * _CT_SIZE[a['componentType']] * _NCOMP[a['type']]
        if need > v.get('byteLength', 0):
            problems.append(f'accessor {i} runs past its bufferView')
    if problems:
        return problems[:6], info

    def acc_ok(i):
        return isinstance(i, int) and 0 <= i < len(accs)
    meshes = js.get('meshes') or []
    if not meshes:
        return ['no mesh'], info
    nmat = len(js.get('materials') or [])
    for mesh in meshes:
        names = (mesh.get('extras') or {}).get('targetNames', [])
        info['targets'] = list(names)
        if need_morph and MORPH not in names:
            problems.append(f'no morph target {MORPH!r}')
        for p in mesh.get('primitives') or []:
            pos = (p.get('attributes') or {}).get('POSITION')
            if not acc_ok(pos) or accs[pos]['count'] % 3:
                problems.append('primitive without a usable POSITION accessor')
                continue
            if 'material' in p and not (isinstance(p['material'], int) and 0 <= p['material'] < nmat):
                problems.append('primitive material out of range')
            tg = p.get('targets') or []
            if len(tg) != len(names):
                problems.append('primitive morph targets do not match targetNames')
            for t in tg:
                if not acc_ok(t.get('POSITION')) or accs[t['POSITION']]['count'] != accs[pos]['count']:
                    problems.append('morph target POSITION does not match the primitive')
            if 'indices' in p:
                problems.append('indexed primitive (layers are written unindexed)')
            info['faces'] += accs[pos]['count'] // 3
    if not info['faces'] and not problems:
        problems.append('no faces')
    return problems[:6], info


# ----------------------------------------------------------------------------------------------- required slots of a race

_NPY_INT = {'i1': 'b', 'u1': 'B', 'i2': 'h', 'u2': 'H', 'i4': 'i', 'u4': 'I', 'i8': 'q', 'u8': 'Q'}


def _npy_1d(raw):
    """A 1-D numeric or unicode array of a .npy file as a list (stdlib only: the v2 server imports this module and has no numpy). Raises ValueError."""
    if raw[:6] != b'\x93NUMPY':
        raise ValueError('not a .npy array')
    major = raw[6]
    if major == 1:
        hlen, start = struct.unpack_from('<H', raw, 8)[0], 10
    elif major in (2, 3):
        hlen, start = struct.unpack_from('<I', raw, 8)[0], 12
    else:
        raise ValueError(f'unsupported .npy version {major}')
    header = ast.literal_eval(raw[start:start + hlen].decode('latin-1'))
    if not isinstance(header, dict) or header.get('fortran_order') or len(header.get('shape') or ()) != 1:
        raise ValueError('not a 1-D C-order array')
    descr, n, data = str(header.get('descr')), int(header['shape'][0]), raw[start + hlen:]
    order = '>' if descr[:1] == '>' else '<'
    body = descr.lstrip('<>|=')
    if body in _NPY_INT:
        fmt = f'{order}{n}{_NPY_INT[body]}'
        if struct.calcsize(fmt) > len(data):
            raise ValueError('truncated array')
        return list(struct.unpack_from(fmt, data))
    if body.startswith('U') and body[1:].isdigit():
        width = int(body[1:]) * 4
        if width * n > len(data):
            raise ValueError('truncated array')
        codec = 'utf-32-be' if order == '>' else 'utf-32-le'
        return [data[i * width:(i + 1) * width].decode(codec).rstrip('\x00') for i in range(n)]
    raise ValueError(f'unsupported dtype {descr!r} (object arrays are never read)')


_LEGS = {}


def _body_sides(race):
    """(leg sides, foot sides, hand sides, arm-with-hand sides) of the race's game body, from the faces of <BASE_CACHE>/<race>.npz (an arm side
    needs faces of all three of ARM_PARTS). Cached by the file's size and mtime. ValueError when the cache is missing or unreadable."""
    path = Path(BASE_CACHE) / f'{race}.npz'
    try:
        st = path.stat()
    except OSError:
        raise ValueError(f'missing game body cache {path}') from None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key in _LEGS:
        return _LEGS[key]
    try:
        with zipfile.ZipFile(path) as z:
            part, names = _npy_1d(z.read('part.npy')), _npy_1d(z.read('part_names.npy'))
    except (OSError, KeyError, ValueError, SyntaxError, zipfile.BadZipFile, struct.error, UnicodeDecodeError) as error:
        raise ValueError(f'cannot read the game body cache {path}: {type(error).__name__}: {error}') from None
    used = set(part)
    sides = tuple(tuple(s for s in 'lr' if any(i in used for i, n in enumerate(names) if n in parts[s])) for parts in (LEG_PARTS, FOOT_PARTS))
    has = lambda want: any(i in used for i, n in enumerate(names) if n == want)   # noqa: E731
    sides += (tuple(s for s in 'lr' if has(f'hand.{s}')), tuple(s for s in 'lr' if all(has(want) for want in ARM_PARTS[s])))
    _LEGS[key] = sides
    return sides


def body_leg_sides(race):
    """The sides ('l' / 'r') whose lower leg the race's game body has (faces of leg_stretch.<s> or foot.<s>; the gnome has none)."""
    return _body_sides(race)[0]


def body_foot_sides(race):
    """The sides whose foot the race's game body has (faces of foot.<s>): the ankle join of an outfit's shoes."""
    return _body_sides(race)[1]


def body_arm_sides(race):
    """The sides whose arm (upper arm, forearm and hand) the race's game body has: the outfit hand joins and the bare hands (contract 3)."""
    return _body_sides(race)[3]


def _race_checked(race):
    if not isinstance(race, str) or not RACE_RE.fullmatch(race):
        raise ValueError(f'invalid race {race!r}')
    return race


def required_slots(kind, race, contract=CONTRACT):
    """The EXACT list of slots a build of `kind` ('outfit' | 'body_armor' | 'right_gauntlet_boot' | 'bare') must have on `race` (layers.slots():
    the leg / foot slots only where the race's game body has them). `contract` 1 = the lists of builds made before the shoe joins
    (2026-11-28): outfit -> outfit only, bare without foot.l/.r; contract 2 = before the hand joins (2026-12-03): bare without hand.l/.r.
    ValueError for an unknown kind / contract or an unreadable body cache."""
    if kind not in SLOT_MIN:
        raise ValueError(f'unknown kind {kind!r}')
    if contract not in CONTRACTS:
        raise ValueError(f'unknown contract {contract!r}')
    if kind == 'body_armor' or (kind == 'outfit' and contract == 1):
        return list(SLOT_MIN[kind])
    legs, feet, hands, _arms = _body_sides(_race_checked(race))
    if kind == 'outfit':
        return list(SLOT_MIN[kind]) + ([ABOVE_KNEE] if legs else []) + ([ABOVE_ANKLE] if feet else [])
    return list(SLOT_MIN[kind]) + [f'lower_leg.{s}' for s in legs] + ([f'foot.{s}' for s in feet] if kind == 'bare' and contract >= 2 else []) + \
        ([f'hand.{s}' for s in hands] if kind == 'bare' and contract >= 3 else [])


def optional_slots(kind, race, contract=CONTRACT):
    """The slots a build of `kind` MAY have besides the required ones: an outfit's shoes (lower_leg.l/.r at the knee join, foot.l/.r at the
    ankle join, where the body has them), built only when the right leg has footwear there, and (contract 3, a body with both arms) its
    generated arm ends forearm_gen.r/.l and hand_gen.r/.l (each on its own, no pair rule) and (contract 4) their reflections for the other side
    (ARM_END_MIRROR_SLOTS, the same rule); a gauntlet module's hand-fitted gloves
    (lower_arm_handfit.r/.l, built when the hand fit worked, as a pair) and, where the race has legs, foot-fitted boots (lower_leg_footfit.r/.l,
    the same). Empty for every other kind and for contract 1."""
    if contract < 2:
        return []
    if kind == 'right_gauntlet_boot':
        legs = _body_sides(_race_checked(race))[0]
        return list(HANDFIT_SLOTS) + (list(FOOTFIT_SLOTS) if 'l' in legs and 'r' in legs else [])
    if kind != 'outfit':
        return []
    legs, feet, _hands, arms = _body_sides(_race_checked(race))
    return [f'lower_leg.{s}' for s in legs] + [f'foot.{s}' for s in feet] + (list(ARM_END_SLOTS) if contract >= 3 and len(arms) == 2 else []) +         (list(ARM_END_MIRROR_SLOTS) if contract >= 4 and len(arms) == 2 else [])


def contract_problems(rec):
    """Why the slot lists of a build record (build.json / a pointer) are not its kind's contract on its race ([] = they are): `contract`
    (absent = 1), `required` EXACTLY required_slots, `optional` (absent = none) inside optional_slots and in complete left / right pairs, and
    the slot map exactly required + optional. The one rule for the builder (validate_build) and the app (v2/builds.pointer_problem)."""
    kind, contract = rec.get('kind'), rec.get('contract', 1)
    if isinstance(contract, bool) or contract not in CONTRACTS:
        return [f'unknown contract {contract!r}']
    required, optional = rec.get('required'), rec.get('optional', [])
    if not isinstance(required, list) or not required or not all(isinstance(k, str) for k in required):
        return ['build.json has no required slot list']
    if not isinstance(optional, list) or not all(isinstance(k, str) for k in optional):
        return ['build.json optional is not a slot list']
    problems = _required_problems(kind, required)
    try:
        want, may = required_slots(kind, rec.get('race'), contract), optional_slots(kind, rec.get('race'), contract)
    except ValueError as error:
        return problems + [f'required slots unknown: {error}']
    if sorted(required) != sorted(want):
        problems.append(f"required slots {sorted(required)} are not the {kind} slots of {rec.get('race')} {sorted(want)}")
    extra = sorted(set(optional) - set(may))
    if extra or len(set(optional)) != len(optional) or set(optional) & set(required):
        problems.append(f'optional slots not allowed for {kind}: {", ".join(extra) or ", ".join(sorted(optional))}')
    for limb in sorted({k.rsplit('.', 1)[0] for k in optional} - set(ARM_END_LIMBS)):
        if sum(f'{limb}.{s}' in optional for s in 'lr') == 1:
            problems.append(f'only one {limb} slot (a shoe / glove pair is both or neither)')
    slots = rec.get('slots') if isinstance(rec.get('slots'), dict) else {}
    extra = sorted(set(map(str, slots)) - set(required) - set(optional))
    if extra:
        problems.append(f'slots outside the required list: {", ".join(extra)}')
    return problems


def _required_problems(kind, required):
    """The module kind's contract on the list of required slots: at least SLOT_MIN, nothing outside SLOT_ALLOWED, the leg slots both or neither."""
    if kind not in SLOT_MIN:
        return [f'unknown kind {kind!r}']
    req = set(required or [])
    out = []
    miss = [k for k in SLOT_MIN[kind] if k not in req]
    if miss:
        out.append(f'required slots missing from the build contract: {", ".join(miss)}')
    extra = sorted(req - set(SLOT_ALLOWED[kind]))
    if extra:
        out.append(f'slots not allowed for {kind}: {", ".join(extra)}')
    if sum(k in req for k in LEG_SLOTS) == 1:
        out.append('only one leg slot required (both or neither)')
    return out


def slot_digest_problem(glb, entry):
    """None when the slot GLB `glb` has exactly the size and sha256 its build.json entry records (phase 3 re-check R3), else why not."""
    size, digest = entry.get('size'), entry.get('sha256')
    if not isinstance(size, int) or isinstance(size, bool) or not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        return 'no recorded size / sha256 (built before slot digests were recorded)'
    try:
        actual = Path(glb).stat().st_size
        if actual != size:
            return f'size {actual} != recorded {size}'
        if _sha256(glb) != digest:
            return 'sha256 differs from the recorded one'
    except OSError as error:
        return f'unreadable ({error})'
    return None


def validate_build(build_dir, fp=None, expect_id=None, expect=None, name=None, digests=True):
    """Problems ([str], empty = valid) of a build folder: build.json present and ok (matching `fp` / `expect_id` when given, and every key of `expect`,
    e.g. {'kind', 'race', 'module', 'lod'}), the required slots are EXACTLY required_slots(kind, race) and the slot map has no other slot, every
    slot entry names its own file in this folder, every required slot has its GLB (parsed whole, morph target 'fill' for module layers, faces) and
    its JSON. `name` = the build id the folder is published under (default: the folder's name; an attempt folder is checked before its rename).
    `digests` (default on): every slot entry must record the GLB's `size` and `sha256` and the file must still have exactly those bytes (a build
    from before the digests were recorded is not valid any more: it is rebuilt under a fresh '-r<n>' id).
    The slot lists follow the record's own `contract` (contract_problems): a contract-1 build (before the shoe joins) stays valid, and the
    optional slots a record lists (an outfit's shoes) are checked like the required ones."""
    build_dir = Path(build_dir)
    name = name or build_dir.name
    rec = _read_json(build_dir / 'build.json')
    if not isinstance(rec, dict):
        return ['build.json missing or unreadable']
    if rec.get('stitch_pack') is True or (expect or {}).get('stitch_pack'):      # a stitch pack: its own contract (never a unit's build)
        return validate_pack(build_dir, rec, fp, expect_id, expect, name, digests)
    problems = []
    if rec.get('status') != 'ok':
        problems.append(f"build.json status {rec.get('status')!r}")
    if expect_id is not None and rec.get('build_id') != expect_id:
        problems.append(f"build.json build_id {rec.get('build_id')!r} != {expect_id!r}")
    if fp is not None and rec.get('fingerprint') != fp:
        problems.append('build.json fingerprint differs')
    for key, value in (expect or {}).items():
        if rec.get(key) != value:
            problems.append(f'build.json {key} {rec.get(key)!r} != {value!r}')
    kind = rec.get('kind')
    required, optional = rec.get('required'), rec.get('optional', [])
    bad_contract = contract_problems(rec)
    problems += bad_contract
    if not isinstance(required, list) or not all(isinstance(k, str) for k in required) or not isinstance(optional, list) or \
            not all(isinstance(k, str) for k in optional) or (bad_contract and not required):
        return problems
    slots = rec.get('slots') if isinstance(rec.get('slots'), dict) else {}
    for k in list(required) + [k for k in optional if k not in required]:
        if k not in slots:
            problems.append(f'slot {k}: not in build.json')
            continue
        entry = slots[k] if isinstance(slots[k], dict) else {}
        if entry.get('glb') != f'{name}/{k}.glb':
            problems.append(f"slot {k}: glb path {entry.get('glb')!r} is not this build's own {name}/{k}.glb")
            continue
        g, j = build_dir / f'{k}.glb', build_dir / f'{k}.json'
        if g.is_symlink() or j.is_symlink():
            problems.append(f'slot {k}: glb/json is a link')
            continue
        if not g.is_file() or not j.is_file() or not isinstance(_read_json(j), dict):
            problems.append(f'slot {k}: glb/json missing or unreadable')
            continue
        if digests:
            bad_digest = slot_digest_problem(g, entry)
            if bad_digest:
                problems.append(f'slot {k}: glb {bad_digest}')
                continue
        bad, info = check_glb(g, need_morph=kind != 'bare')
        if bad:
            problems.append(f'slot {k}: glb {"; ".join(bad)}')
        elif info['faces'] != entry.get('faces'):
            problems.append(f"slot {k}: glb has {info['faces']} faces, build.json says {entry.get('faces')}")
    return problems


def validate_pack(build_dir, rec, fp=None, expect_id=None, expect=None, name=None, digests=True):
    """`validate_build` for a stitch pack (STITCH PACK in the module doc): build.json ok and `stitch_pack: true` (matching `fp` / `expect_id`
    / every key of `expect`; a pack is never valid where a unit's build is expected: `expect` without `stitch_pack`), a kind with limb pieces,
    at least one slot, every slot a pack slot of that kind's limb pieces ('<slot>__<method>', '<slot>__garment_under' only beside its piece)
    naming its own files in this folder, each GLB with the recorded size / sha256, parsed whole, with the morph target 'fill' (not asked of
    an under-limb) and the recorded faces, and its JSON."""
    build_dir = Path(build_dir)
    name = name or build_dir.name
    problems = []
    if rec.get('status') != 'ok':
        problems.append(f"build.json status {rec.get('status')!r}")
    if rec.get('stitch_pack') is not True:
        problems.append('build.json is not a stitch pack')
    elif expect is not None and not expect.get('stitch_pack'):
        problems.append('build.json is a stitch pack, not a unit build')
    if expect_id is not None and rec.get('build_id') != expect_id:
        problems.append(f"build.json build_id {rec.get('build_id')!r} != {expect_id!r}")
    if fp is not None and rec.get('fingerprint') != fp:
        problems.append('build.json fingerprint differs')
    for key, value in (expect or {}).items():
        if rec.get(key) != value:
            problems.append(f'build.json {key} {rec.get(key)!r} != {value!r}')
    kind = rec.get('kind')
    slots = rec.get('slots')
    if kind not in PACK_LIMBS:
        problems.append(f'a stitch pack of kind {kind!r}')
        return problems
    if not isinstance(slots, dict) or not slots:
        problems.append('a stitch pack without a slot')
        return problems
    for k in sorted(map(str, slots)):
        hit = PACK_SLOT_RE.fullmatch(k)
        if not hit or hit['slot'] not in PACK_LIMBS[kind]:
            problems.append(f'slot {k}: not a pack slot of {kind}')
            continue
        if hit['under'] and pack_key(hit['slot'], hit['method']) not in slots:
            problems.append(f'slot {k}: an under-limb without its piece')
            continue
        entry = slots[k] if isinstance(slots[k], dict) else {}
        if entry.get('glb') != f'{name}/{k}.glb':
            problems.append(f"slot {k}: glb path {entry.get('glb')!r} is not this build's own {name}/{k}.glb")
            continue
        g, j = build_dir / f'{k}.glb', build_dir / f'{k}.json'
        if g.is_symlink() or j.is_symlink():
            problems.append(f'slot {k}: glb/json is a link')
            continue
        if not g.is_file() or not j.is_file() or not isinstance(_read_json(j), dict):
            problems.append(f'slot {k}: glb/json missing or unreadable')
            continue
        if digests:
            bad_digest = slot_digest_problem(g, entry)
            if bad_digest:
                problems.append(f'slot {k}: glb {bad_digest}')
                continue
        bad, info = check_glb(g, need_morph=not hit['under'])
        if bad:
            problems.append(f'slot {k}: glb {"; ".join(bad)}')
        elif info['faces'] != entry.get('faces'):
            problems.append(f"slot {k}: glb has {info['faces']} faces, build.json says {entry.get('faces')}")
    return problems


# ----------------------------------------------------------------------------------------------- process state

def _gpu_configure(gpu):
    """BODY_FIT_GPU must be set before body_fit is imported; when it already is (a second build in this process) its switches are set directly."""
    if gpu:
        os.environ['BODY_FIT_GPU'] = '1'
    else:
        os.environ.pop('BODY_FIT_GPU', None)
    bf = sys.modules.get('body_fit')
    if bf is not None:
        bf._GPU_PARTS = {'rays', 'closest', 'raster'} if gpu else set()
        bf._GPU_ON = bool(bf._GPU_PARTS)


def _gpu_used(gpu):
    """True when the GPU path was enabled and no GPU error switched the process back to the CPU (body_fit prints that to stderr)."""
    bf = sys.modules.get('body_fit')
    return bool(gpu and bf is not None and getattr(bf, '_GPU_ON', False) and 'gpu_geometry' in sys.modules)


_BODY_STAMPS = {}


def _body_stamp(race):
    out = []
    for x in (f'{race}.npz', f'{race}_rig.npz'):
        try:
            st = (BASE_CACHE / x).stat()
            out.append((st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return tuple(out)


def _reset_caches(race):
    """Drop the in-memory game-body caches of `race` (body_fit._BODIES, geodiv._GAME_BODY, layers._LAYER_BODY, fit_lab._PLANES) when the body cache files
    changed (size, mtime) since the last build of this race in this process: a repeated build must never use the old body."""
    stamp = _body_stamp(race)
    if _BODY_STAMPS.get(race) == stamp:
        return
    _BODY_STAMPS[race] = stamp
    for mod, name in (('body_fit', '_BODIES'), ('layers', '_LAYER_BODY'), ('fit_lab', '_PLANES'), ('geodiv', '_GAME_BODY')):
        cache = getattr(sys.modules.get(mod), name, None)
        if isinstance(cache, dict):
            for k in [k for k in cache if k == race or (isinstance(k, tuple) and k and k[0] == race)]:
                del cache[k]


def _peak_mb():
    try:
        import psutil
        mi = psutil.Process().memory_info()
        return round(getattr(mi, 'peak_wset', mi.rss) / 2 ** 20, 1)
    except Exception:  # noqa: BLE001
        return None


def _rel(p):
    p = Path(p).resolve()
    try:
        return p.relative_to(ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def _now():
    return time.strftime('%Y-%m-%dT%H:%M:%S%z')


def _race_problem(race):
    """None when `race` is a single identifier with game body caches, else why not (checked before anything is written)."""
    if not isinstance(race, str) or not RACE_RE.fullmatch(race):
        return f'invalid race {race!r} (a single lowercase identifier is required)'
    for x in (f'{race}.npz', f'{race}_rig.npz'):
        if not (BASE_CACHE / x).is_file():
            return f'missing game body cache {BASE_CACHE / x}'
    return None


# ----------------------------------------------------------------------------------------------- the build

class _Job:
    """What one build is: tag ('0p2' | 'bare'), lod, race, kind, fingerprint and the way to recompute it, and how to run the layer code."""

    def __init__(self, tag, lod, race, kind, module_path, fp, fp_fn, gpu, force, run, source_ok=None, arm_align=None, pack=False):
        self.tag, self.lod, self.race, self.kind, self.module_path = tag, lod, race, kind, module_path
        self.arm_align = arm_align                                   # None, or the variant ('hand'): `tag` is then '<lod>__hand'
        self.pack = pack                                             # True: the unit's stitch pack (`tag` '<lod>__stitch'; its own record and contract)
        self.fp, self.fp_fn, self.gpu, self.force, self.run = fp, fp_fn, gpu, force, run
        self.source_ok = source_ok                                   # None, or () -> bool: the pinned source GLB is still the one asked for
        self.base_id = f'{tag}-{fp[:12]}'
        self.bare = kind == 'bare'

    def expect(self):
        """What build.json of a build of this job must say (validate_build `expect`)."""
        return {'kind': self.kind, 'race': self.race, 'module': self.module_path, 'lod': self.lod} | ({'arm_align': self.arm_align} if self.arm_align else {}) \
            | ({'stitch_pack': True} if self.pack else {})


def _pointer(out_root, tag):
    return Path(out_root) / pointer_name(tag)


def _failure_path(out_root, tag):
    return Path(out_root) / failure_name(tag)


def _previous_build(out_root, tag):
    rec = _read_json(_pointer(out_root, tag))
    return rec.get('build_id') if isinstance(rec, dict) and rec.get('status') == 'ok' else None


def _failure(out_root, job_or_none, error, *, module_path=None, lod=None, tag=None, fp=None, build_id=None, seconds=None, gpu=None, tb=None, **extra):
    tag = tag or (job_or_none.tag if job_or_none else None)
    fail = {'status': 'failed', 'build_id': build_id, 'fingerprint': fp if job_or_none is None else job_or_none.fp,
            'lod': lod if job_or_none is None else job_or_none.lod, 'module': module_path if job_or_none is None else job_or_none.module_path,
            'error': error, 'traceback': tb, 'time': _now(), 'seconds': seconds, 'gpu': gpu, 'peak_rss_mb': _peak_mb(),
            'previous_build': _previous_build(out_root, tag) if tag and out_root else None}
    fail.update(extra)
    return dict(fail, out_root=str(out_root) if out_root else None)


def _write_failure(out_root, fail, tag=None):
    """last_failure.json (a variant build: its own file, `failure_name`) under the publish lock (best effort)."""
    try:
        Path(out_root).mkdir(parents=True, exist_ok=True)
        with _publish_lock(out_root, 30.0):
            _write_json_atomic(_failure_path(out_root, tag), {k: v for k, v in fail.items() if k != 'out_root'})
    except Exception as error:  # noqa: BLE001
        fail['failure_file_error'] = f'{type(error).__name__}: {error}'


def _fail_early(out_root, module_path, lod, message, tag, write=True):
    fail = _failure(out_root, None, message, module_path=module_path, lod=lod, tag=tag)
    if write:
        _write_failure(out_root, fail, tag)
    return fail


def _record(res, build_id, job, seconds, gpu_used, folder):
    """The build record (build.json = the pointer). Every slot carries the `size` and `sha256` of its GLB in `folder` (the attempt, before its
    rename): the publication is bound to those exact bytes (phase 3 re-check R3)."""
    if job.pack:
        return _pack_record(res, build_id, job, seconds, gpu_used, folder)
    slots = {}
    for k, st in sorted(res['slots'].items()):
        glb = Path(folder) / f'{k}.glb'
        slots[k] = {'glb': f'{build_id}/{k}.glb', 'json': f'{build_id}/{k}.json', 'faces': st['faces'], 'size': glb.stat().st_size,
                    'sha256': _sha256(glb)}
    warnings = [f'{k}: {w}' for k, st in sorted(res['slots'].items()) for w in st.get('warnings', [])] + [str(w) for w in res.get('warnings') or []]
    wc = {k: st['wall_crossings_left'] for k, st in sorted(res['slots'].items()) if st.get('wall_crossings_left') is not None}
    flat = [x for v in wc.values() for x in v]
    optional = sorted(k for k in res.get('optional') or [] if k in res['slots'] and k not in res['expected'])      # an outfit's built shoes
    mirrored = sorted(k for k in res['slots'] if k.endswith('.l') and (res['module'] == 'right_gauntlet_boot' or k in optional) and k not in ARM_END_SLOTS)
    metrics = {'wall_crossings_left': max(flat) if flat else (None if not job.bare else 0), 'wall_crossings_left_by_slot': wc,
               'boundary_edges': {k: st['boundary_edges'] for k, st in sorted(res['slots'].items())},
               'ring_vertices_merged': {k: st['ring_original_merged'] for k, st in sorted(res['slots'].items()) if st.get('ring_original_merged')},
               'ring_vertices_inserted': {k: st['ring_line_vertices'] for k, st in sorted(res['slots'].items()) if st.get('ring_line_vertices')},
               'skipped': dict(res['skipped']), 'mirrored_from_right': mirrored}
    from_left = sorted(k for k in res['slots'] if k in ARM_END_FROM_LEFT and k in optional)      # an outfit's right arm ends made from its left arm (contract 4)
    if from_left:
        metrics['mirrored_from_left'] = from_left
    # the inside curve of every slot (layers.inside_curve, user 2026-12-02): the app's automatic Amount and worst-fit-first order read it
    inside = {k: st['inside'] for k, st in sorted(res['slots'].items()) if isinstance(st.get('inside'), dict)}
    if inside:
        metrics['inside'] = inside
    # the shoulder split (layers.SHOULDER_SPLIT_RACES, user 2026-12-03): the slots whose GLB has the second target 'fill_shoulders', their region
    # stats, and the Shoulders slider's inside curve (the app's 'shoulders' amount group; `inside` of such a slot is then the rest's)
    shoulders = {k: st['shoulders'] for k, st in sorted(res['slots'].items()) if isinstance(st.get('shoulders'), dict)}
    if shoulders:
        metrics['shoulders'] = shoulders
        metrics['inside_shoulders'] = {k: st['inside_shoulders'] for k, st in sorted(res['slots'].items())
                                       if k in shoulders and isinstance(st.get('inside_shoulders'), dict)}
    # the radial morphs of the armour gloves / boots (limb_morphs.py, user 2026-12-05): the slots whose GLB has the target 'glove_size' /
    # 'boot_top' with their stats (the presence of a slot is what the app reads as "this slot has the slider"; a boot's entry carries the
    # `inside` curve of its Boot tops auto value), and why a slot that should have one has none
    # ('knee_cop': the Knee size morph of a knee-cop plate set's torso, the same record)
    for name in ('glove_size', 'boot_top', 'knee_cop'):
        made = {k: st[name] for k, st in sorted(res['slots'].items()) if isinstance(st.get(name), dict) and st[name].get('status') == 'ok'}
        if made:
            metrics[name] = made
        missed = {k: st[name].get('reason') for k, st in sorted(res['slots'].items()) if isinstance(st.get(name), dict) and st[name].get('status') != 'ok'}
        if missed:
            metrics.setdefault('limb_morphs_skipped', {})[name] = missed
    # the back-face fix of every slot (layers.BACKFACE_FIX, backfaces.py, user 2026-12-02): flips, backing faces, back pixels before / after
    backs = {k: st['backfaces'] for k, st in sorted(res['slots'].items()) if isinstance(st.get('backfaces'), dict)}
    if backs:
        metrics['backfaces'] = backs
    if res.get('hand_fit'):                                          # a gauntlet module's hand fit (geodiv.fit_glove_hand): status, angle, offsets
        metrics['hand_fit'] = res['hand_fit']
    if res.get('foot_fit'):                                          # ... and its foot fit (geodiv.fit_boot_foot), only on a body with legs
        metrics['foot_fit'] = res['foot_fit']
    if res.get('shoes'):                                             # an outfit's default shoe choice and what it was measured from (layers.pick_shoes)
        metrics['shoes'] = res['shoes']
    if res.get('hands'):                                             # an outfit's hand joins (user 2026-12-03): active, the default join (layers.pick_hands), evidence, pieces
        metrics['hands'] = res['hands']
    if isinstance(res.get('skinfill'), dict):                        # an outfit built with the skin bridge (user 2026-12-10; layers.skin_bridge): {slot: bool},
        metrics['skinfill'] = res['skinfill']                        # always there (even empty); the app's catalog.skin_filled reads it
    if res.get('arm_fit'):                                           # an outfit's arm fit (geodiv.fit_outfit_arms): per side angles, stretches, hand offsets
        metrics['arm_fit'] = res['arm_fit']
    if res.get('yaw_fix'):                                           # a body armour / outfit module's yaw fix (layers.yaw_fix, user 2026-12-06): applied, turn, symmetry before / after
        metrics['yaw_fix'] = res['yaw_fix']
    extra = {}
    if res.get('mirror'):                                            # the unit's Mirror choice (user 2026-11-29) and what the cut did
        metrics['mirror'] = res['mirror']
        extra['mirror'] = mirror_spec(res['mirror'])
    if job.arm_align:                                                # the hand-aligned variant (user 2026-12-10): absent on every other build
        extra['arm_align'] = job.arm_align
    if res.get('stitch'):                                            # the limb pieces' stitch method (user 2026-12-11): absent on a welded build
        extra['stitch'] = res['stitch']
        metrics['stitch'] = {k: st['stitch'] for k, st in sorted(res['slots'].items()) if isinstance(st.get('stitch'), dict)}
        under = {}                                                   # a 'garment' build's under-limbs (<slot>_under.*): bound to their bytes like a slot
        for k, st in sorted(res['slots'].items()):
            stem = _under_stem(st)
            if stem and (Path(folder) / f'{stem}.glb').is_file():
                glb = Path(folder) / f'{stem}.glb'
                note = _read_json(Path(folder) / f'{stem}.json')
                under[k] = {'glb': f'{build_id}/{stem}.glb', 'json': f'{build_id}/{stem}.json', 'faces': int((note or {}).get('faces') or 0),
                            'size': glb.stat().st_size, 'sha256': _sha256(glb)}
        if under:
            extra['under'] = under
    return extra | {'build_id': build_id, 'fingerprint': job.fp, 'lod': job.lod, 'status': 'ok', 'time': _now(), 'seconds': seconds, 'slots': slots,
            'contract': CONTRACT, 'required': list(res['expected']), 'optional': optional, 'warnings': warnings, 'metrics': metrics, 'gpu': gpu_used,
            'module': job.module_path, 'race': res['race'], 'set': res['set'], 'kind': res['module'], 'peak_rss_mb': _peak_mb()}


def _pack_record(res, build_id, job, seconds, gpu_used, folder):
    """`_record` for a stitch pack (STITCH PACK in the module doc): no contract / required / optional lists; `stitch_pack: true`."""
    slots = {}
    for k, st in sorted(res['slots'].items()):
        glb = Path(folder) / f'{k}.glb'
        slots[k] = {'glb': f'{build_id}/{k}.glb', 'json': f'{build_id}/{k}.json', 'faces': st['faces'], 'size': glb.stat().st_size,
                    'sha256': _sha256(glb)}
    warnings = [f'{k}: {w}' for k, st in sorted(res['slots'].items()) for w in st.get('warnings', [])] + [str(w) for w in res.get('warnings') or []]
    wc = {k: st['wall_crossings_left'] for k, st in sorted(res['slots'].items()) if st.get('wall_crossings_left') is not None}
    flat = [x for v in wc.values() for x in v]
    metrics = {'wall_crossings_left': max(flat) if flat else None, 'wall_crossings_left_by_slot': wc,
               'boundary_edges': {k: st['boundary_edges'] for k, st in sorted(res['slots'].items()) if 'boundary_edges' in st},
               'skipped': dict(res['skipped']),
               'stitch': {k: {'method': st['method']} | (st['stitch'] if isinstance(st.get('stitch'), dict) else {})
                          for k, st in sorted(res['slots'].items()) if not st.get('under_of')},
               'pack': dict(res.get('pack') or {})}
    extra = {}
    if res.get('mirror_spec'):                                       # the unit's Mirror choice (part of the fingerprint; the shoes do not depend on it),
        extra['mirror'] = res['mirror_spec']                         # recorded as on the unit's normal build
    return extra | {'build_id': build_id, 'fingerprint': job.fp, 'lod': job.lod, 'status': 'ok', 'time': _now(), 'seconds': seconds, 'slots': slots,
            'stitch_pack': True, 'methods': list(res['methods']), 'warnings': warnings, 'metrics': metrics, 'gpu': gpu_used,
            'module': job.module_path, 'race': res['race'], 'set': res['set'], 'kind': res['module'], 'peak_rss_mb': _peak_mb()}


def _check_pack(res, job):
    """Raise unless the pack run gave at least one limb piece, only pack slots of this kind, and every under-limb beside its piece."""
    problems = []
    if res.get('module') != job.kind:
        problems.append(f"result is for {res.get('module')!r}, not {job.kind!r}")
    for k in sorted(res['slots']):
        hit = PACK_SLOT_RE.fullmatch(k)
        if not hit or hit['slot'] not in PACK_LIMBS.get(job.kind, ()):
            problems.append(f'slot {k} is not a pack slot of {job.kind}')
        elif hit['under'] and pack_key(hit['slot'], hit['method']) not in res['slots']:
            problems.append(f'under-limb {k} without its piece')
    if not res['slots']:
        why = '; '.join(f'{k}: {v}' for k, v in sorted(res['skipped'].items())[:6])
        problems.append('no limb piece was built with any stitch method' + (f' ({why})' if why else ' (the module has no limb piece)'))
    if problems:
        raise RuntimeError('build check failed: ' + '; '.join(problems))


def _pack_rename(folder, old, new, changes):
    """Give the files of the layer `old` in an attempt folder the pack slot name `new` (GLB, JSON with `changes`, the check scenes): only the
    per-method fallback of `pack_layers` needs it (the shared run writes the pack names itself)."""
    folder = Path(folder)
    os.replace(folder / f'{old}.glb', folder / f'{new}.glb')
    note = _read_json(folder / f'{old}.json')
    (folder / f'{old}.json').unlink()
    note = (note if isinstance(note, dict) else {}) | {'slot': new, 'glb': f'{new}.glb'} | changes
    (folder / f'{new}.json').write_text(json.dumps(note, default=float, indent=1), encoding='utf-8')
    for tag in ('a0', 'a100'):
        scene = folder / 'scenes' / f'{old}__{tag}.npz'
        if scene.is_file():
            os.replace(scene, folder / 'scenes' / f'{new}__{tag}.npz')


def _under_stem(st):
    """The file stem of the under-limb of a built slot (`st` = its metrics; `under` is the stem in a pack, the notes {slot: stem} otherwise), or None."""
    under = st.get('under') if isinstance(st, dict) else None
    under = under.get('slot') if isinstance(under, dict) else under
    return under if isinstance(under, str) and under else None


def pack_layers(module_dir, lod, attempt, mirror=None):
    """The layer code's part of a stitch pack: the limb pieces of `module_dir` at `lod` with every method of PACK_METHODS, written to
    `attempt` under their pack slot names. ONE function so that the way they are computed can change without the publication changing:
    with a layer code that has the shared run (`layers.module_layers(stitch=(methods...))`, layers.PACK_SEP) that one call (the files
    are written under the pack names: nothing is renamed); with an older one a run per method in a folder of its own (the same pieces,
    about three times the time), renamed. `mirror` (the unit's Mirror choice) is passed on; the shoes do not depend on it.
    Returns {race, set, module, lod, methods, slots {pack slot: metrics + method (+ under_of for an under-limb)}, skipped {pack slot: why},
    warnings, pack {shared, seconds, memo, limbs}}."""
    import layers
    kw = {'mirror': mirror} if mirror else {}
    attempt = Path(attempt)
    out = {'methods': list(PACK_METHODS), 'slots': {}, 'skipped': {}, 'warnings': [], 'pack': {'shared': hasattr(layers, 'PACK_SEP'), 'seconds': {}}}

    def take(method, slot, st, under):
        key = pack_key(slot, method)
        out['slots'][key] = {k: v for k, v in st.items() if k not in ('file', 'under')} | {'method': method}
        if under:
            note = _read_json(attempt / f'{under}.json') or {}
            out['slots'][under] = {'faces': int(note.get('faces') or 0), 'method': method, 'under_of': key}

    if out['pack']['shared']:
        res = layers.module_layers(module_dir, lod, attempt, **kw, stitch=PACK_METHODS)
        pk = res['stitch_pack']
        for method in PACK_METHODS:
            for slot, st in sorted(pk['slots'].get(method, {}).items()):
                if st.get('file') != pack_key(slot, method) or _under_stem(st) not in (None, pack_key(slot, method, under=True)):
                    raise RuntimeError(f"the layer code named {slot} / {method} {st.get('file')!r} (under {st.get('under')!r}), not {pack_key(slot, method)!r}")
                take(method, slot, st, _under_stem(st))
            for slot, why in sorted(pk['skipped'].get(method, {}).items()):
                out['skipped'][pack_key(slot, method)] = str(why)
        out['pack'] |= {'seconds': dict(pk.get('seconds') or {}), 'memo': pk.get('memo'), 'limbs': list(pk.get('limbs') or [])}
    else:
        res = None
        for method in PACK_METHODS:
            sub = attempt / f'.m-{method}'
            t0 = time.monotonic()
            res = layers.module_layers(module_dir, lod, sub, **kw, stitch=method)
            (attempt / 'scenes').mkdir(parents=True, exist_ok=True)
            for slot in sorted(k for k in res['slots'] if k in PACK_LIMBS.get(res['module'], ())):
                st = res['slots'][slot]
                moves = [(slot, pack_key(slot, method), {'pack_slot': slot})]
                under = _under_stem(st)
                if under and (sub / f'{under}.glb').is_file():
                    moves[0][2]['under'] = pack_key(slot, method, under=True)
                    moves.append((under, pack_key(slot, method, under=True), {'pack_slot': slot}))
                for old, new, changes in moves:
                    for f in (f'{old}.glb', f'{old}.json', f'scenes/{old}__a0.npz', f'scenes/{old}__a100.npz'):
                        if (sub / f).is_file():
                            os.replace(sub / f, attempt / f)
                    _pack_rename(attempt, old, new, changes)
                take(method, slot, st, moves[1][1] if len(moves) > 1 else None)
            for slot, why in sorted(res['skipped'].items()):
                if slot in PACK_LIMBS.get(res['module'], ()):
                    out['skipped'][pack_key(slot, method)] = str(why)
            shutil.rmtree(sub, ignore_errors=True)
            out['pack']['seconds'][method] = round(time.monotonic() - t0, 1)
    out['warnings'] = [str(w) for w in res.get('warnings') or []]
    out |= {k: res[k] for k in ('race', 'set', 'module', 'lod')}
    return out


def _check_result(res, job):
    """Raise unless the layer code built every REQUIRED slot of this module kind (a slot without garment is a failure, not a skip). OPTIONAL
    slots (an outfit's shoes) may be skipped, but only as a whole left / right pair."""
    if job.pack:
        return _check_pack(res, job)
    problems = []
    if res.get('module') != job.kind:
        problems.append(f"result is for {res.get('module')!r}, not {job.kind!r}")
    required = list(res.get('expected') or [])
    problems += _required_problems(job.kind, required)
    for k in required:
        if k in res['slots']:
            continue
        reason = res['skipped'].get(k)
        if reason == 'no garment in this slot':
            problems.append(f"no garment found for {k} ({SLOT_LABEL.get(k.split('.')[0], k)})")
        else:
            problems.append(f'slot {k} not built ({reason or "no result"})')
    optional = [k for k in res.get('optional') or [] if k not in required]
    for k in optional:
        twin = k[:-1] + ('l' if k.endswith('r') else 'r')
        if k in res['slots'] and twin in optional and twin not in res['slots'] and k.rsplit('.', 1)[0] not in ARM_END_LIMBS:
            problems.append(f"{SLOT_LABEL.get(k.split('.')[0], k)} {k} built without its pair {twin}")
    stray = sorted(set(res['slots']) - set(required) - set(optional))
    if stray:
        problems.append(f'slots built that the module did not declare: {", ".join(stray)}')
    if problems:
        raise RuntimeError('build check failed: ' + '; '.join(problems))


def _free_id(out_root, base):
    if not (Path(out_root) / base).exists():
        return base
    n = 1
    while (Path(out_root) / f'{base}-r{n}').exists():
        n += 1
    return f'{base}-r{n}'


def _inputs_problem(out_root, job, seconds=None):
    """Under the publish lock, before ANY adoption or publication (phase 3 re-check R9): the pinned source GLB is still the one asked for and the
    fingerprint is still the job's. Returns the failure record, or None when both hold."""
    if job.source_ok is not None and not job.source_ok():
        return _failure(out_root, job, SOURCE_CHANGED, seconds=seconds, gpu=_gpu_used(job.gpu), retryable=False)
    try:
        same = job.fp_fn() == job.fp
    except OSError:
        same = False
    if not same:
        return _failure(out_root, job, 'inputs changed during build (retry)', seconds=seconds, gpu=_gpu_used(job.gpu), retryable=True)
    return None


def _generations(out_root, job):
    """The candidate folders of this fingerprint: the generation the pointer names first (when it is one of them), then the newest recovery
    generation down to the base id (a repair never rewinds to an older generation while a newer valid one exists; re-check R9)."""
    out_root = Path(out_root)

    def gen(n):
        tail = n.rsplit('-r', 1)[1] if n != job.base_id else ''
        return int(tail) if tail.isdigit() else 0
    names = sorted([job.base_id] + [p.name for p in out_root.glob(f'{job.base_id}-r*') if p.is_dir()], key=gen, reverse=True)
    rec = _read_json(_pointer(out_root, job.tag))
    named = rec.get('build_id') if isinstance(rec, dict) else None
    if isinstance(named, str) and named in names:
        names.remove(named)
        names.insert(0, named)
    return names


def _adopt(out_root, job):
    """A VALID published build with this job's fingerprint ('<base>' or a recovery '<base>-r<n>' folder; the one the pointer names first): point the
    pointer at it (when it does not already) and return its record as status 'current'; None when there is none. Called under the publish lock,
    after `_inputs_problem`."""
    out_root = Path(out_root)
    for name in _generations(out_root, job):
        d = out_root / name
        if not d.is_dir() or d.is_symlink() or validate_build(d, fp=job.fp, expect_id=name, expect=job.expect()):
            continue
        rec = _read_json(d / 'build.json')
        ptr = _read_json(_pointer(out_root, job.tag))
        if ptr != rec:                                               # lost, damaged or copied pointer: repaired from the immutable build.json
            _write_json_atomic(_pointer(out_root, job.tag), rec)
        return dict(rec, status='current', out_root=str(out_root))
    return None


def _current(out_root, job):
    """The cheap path: the pointer names a build with this fingerprint that validates AND is exactly that build's build.json. Called under the publish
    lock, after `_inputs_problem`."""
    rec = _read_json(_pointer(out_root, job.tag))
    if not (isinstance(rec, dict) and rec.get('status') == 'ok' and rec.get('fingerprint') == job.fp and isinstance(rec.get('build_id'), str)
            and BUILD_ID_RE.fullmatch(rec['build_id'])):
        return None
    d = Path(out_root) / rec['build_id']
    if d.is_symlink() or validate_build(d, fp=job.fp, expect_id=rec['build_id'], expect=job.expect()) or _read_json(d / 'build.json') != rec:
        return None
    return dict(rec, status='current', out_root=str(out_root))


def _commit(out_root, job, attempt, res, seconds):
    """Under the publish lock: recheck the inputs, adopt an identical winner or rename the attempt into place and move the pointer."""
    out_root = Path(out_root)
    with _publish_lock(out_root):
        _clean_abandoned(out_root, keep=attempt)
        failed = _inputs_problem(out_root, job, seconds)
        if failed is not None:
            shutil.rmtree(attempt, ignore_errors=True)
            return failed
        if not job.force:
            got = _adopt(out_root, job)
            if got is not None:
                shutil.rmtree(attempt, ignore_errors=True)
                return got
        build_id = _free_id(out_root, job.base_id)
        rec = _record(res, build_id, job, seconds, _gpu_used(job.gpu), attempt)
        _write_json_atomic(attempt / 'build.json', rec)
        problems = validate_build(attempt, fp=job.fp, expect_id=build_id, expect=job.expect(), name=build_id)
        if problems:
            raise RuntimeError('build check failed: ' + '; '.join(problems))
        _rename_dir(attempt, out_root / build_id)
        _write_json_atomic(_pointer(out_root, job.tag), rec)
        lf = _read_json(_failure_path(out_root, job.tag))
        if isinstance(lf, dict) and lf.get('lod') == job.lod and lf.get('module') == job.module_path:      # (a failure of another LOD stays)
            with contextlib.suppress(OSError):
                _failure_path(out_root, job.tag).unlink()
        return dict(rec, out_root=str(out_root))


def _fail_build(out_root, job, attempt, error, t0):
    """A failed attempt: remove it and, under the lock, record the failure unless the inputs moved on or an identical valid build exists meanwhile."""
    shutil.rmtree(attempt, ignore_errors=True)
    fail = _failure(out_root, job, f'{type(error).__name__}: {error}', build_id=job.base_id, seconds=round(time.monotonic() - t0, 1),
                    gpu=_gpu_used(job.gpu), tb=''.join(traceback.format_exception(type(error), error, error.__traceback__)))
    try:
        with _publish_lock(out_root, 60.0):
            if job.fp_fn() != job.fp:
                fail['superseded'] = True                           # a newer worker owns the pointer and the failure file
            elif not job.force and _inputs_problem(out_root, job) is None and (got := _adopt(out_root, job)) is not None:
                return got
            else:
                _write_json_atomic(_failure_path(out_root, job.tag), {k: v for k, v in fail.items() if k != 'out_root'})
    except Exception as e2:  # noqa: BLE001
        fail['failure_file_error'] = f'{type(e2).__name__}: {e2}'
    return fail


def _publish(out_root, job):
    """The shared publish scheme (see the module doc). Returns the result dict; never raises except KeyboardInterrupt / SystemExit."""
    out_root = Path(out_root)
    try:
        out_root.mkdir(parents=True, exist_ok=True)
        if not job.force:
            with _publish_lock(out_root):                         # reuse / pointer repair, with the inputs rechecked under the lock (R9)
                failed = _inputs_problem(out_root, job)
                got = None if failed is not None else (_current(out_root, job) or _adopt(out_root, job))
            if failed is not None:
                return failed
            if got is not None:
                return got
        attempt = out_root / f'.attempt-{job.tag}-{job.fp[:12]}-{os.getpid()}'
        if attempt.exists():
            shutil.rmtree(attempt, ignore_errors=True)               # (our own leftover of an earlier run of this pid)
        attempt.mkdir(parents=True)
    except (OSError, TimeoutError) as error:
        return _failure(out_root, job, f'cannot set up the output folder: {type(error).__name__}: {error}')
    t0 = time.monotonic()
    err = None
    try:
        _gpu_configure(job.gpu)
        _reset_caches(job.race)
        res = job.run(attempt)
        seconds = round(time.monotonic() - t0, 1)
        _check_result(res, job)
        return _commit(out_root, job, attempt, res, seconds)
    except (KeyboardInterrupt, SystemExit):
        shutil.rmtree(attempt, ignore_errors=True)
        raise
    except BaseException as error:  # noqa: BLE001
        err = error
    return _fail_build(out_root, job, attempt, err, t0)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def build_module(module_dir, lod, out_root=None, gpu=True, force=False, expect_source_sha256=None, mirror=None, arm_align=None, stitch=None,
                 stitch_pack=False):
    """Build every layer slot of one generated module (models/<set>/<job>/<race>/<module>) at reduction level `lod` ('0p4' | '0p2' | '0p1').
    out_root defaults to <module_dir>/layers. `force` builds even when a valid build with this fingerprint is published (the old one is never touched;
    the new build gets a '-r<n>' id). Returns the build record (the pointer's content) with status 'ok' (built now), 'current' (the same fingerprint was
    already published and validates; nothing done) or 'failed' (error + traceback; the pointers and earlier builds are untouched).
    `expect_source_sha256`: the sha256 the 3D approval pinned for reduced/lod_error_<lod>.glb; checked before building and again under the publish
    lock (a mismatch fails with SOURCE_CHANGED, not retryable).
    `mirror`: the unit's Mirror choice ('left:1.0' / a choice dict; None or 'none' = unmirrored, exactly as before), outfit modules only.
    `arm_align`: 'hand' = the hand-aligned variant of an unmirrored outfit unit (user 2026-12-10; ARM ALIGN in the module doc): a build of its
    own with the pointer current_<lod>__hand.json; None / 'none' = the unit's normal build, exactly as before.
    `stitch`: the limb pieces' stitch method (user 2026-12-11; STITCH in the module doc): 'strip' | 'socket' | 'garment'; None / 'weld' = the
    build exactly as before. Not for body_armor (a failed result, nothing written).
    `stitch_pack` (user 2026-12-11; STITCH PACK in the module doc): True = build the unit's stitch pack instead (the limb pieces with every
    non-weld method, pointer current_<lod>__stitch.json); False = exactly as before. Not with `arm_align` or `stitch` (ValueError), not
    for body_armor (a failed result, nothing written).
    ValueError for a bad lod, a bad digest, a bad mirror spec, a bad arm_align, a bad stitch or a module dir that does not exist."""
    if lod not in LODS:
        raise ValueError(f'lod must be one of {LODS}, got {lod!r}')
    mirror = mirror_spec(mirror)
    arm_align = arm_align_spec(arm_align)
    stitch = stitch_spec(stitch)
    tag = variant_tag(lod, arm_align)
    if stitch_pack:
        if arm_align or stitch:
            raise ValueError('a stitch pack is built without arm_align and without stitch (it holds every method)')
        tag = f'{lod}{VARIANT_SEP}{STITCH_PACK}'
    if expect_source_sha256 is not None and not (isinstance(expect_source_sha256, str) and SHA256_RE.fullmatch(expect_source_sha256)):
        raise ValueError('expect_source_sha256 must be 64 lowercase hex digits')
    module_dir = Path(module_dir).resolve()
    if not module_dir.is_dir():
        raise ValueError(f'module dir not found: {module_dir}')
    out_root = Path(out_root) if out_root else module_dir / 'layers'
    mp_ = _rel(module_dir)
    kind, race = module_dir.name, module_race(module_dir)
    if kind not in MODULE_KINDS:
        return _fail_early(out_root, mp_, lod, f'unknown module {kind!r} (expected one of {MODULE_KINDS})', tag)
    if mirror and kind != 'outfit':
        return _fail_early(out_root, mp_, lod, f'mirror is for outfit modules only, not {kind!r}', tag)
    if arm_align and kind != 'outfit':
        return _fail_early(out_root, mp_, lod, f'arm_align is for outfit modules only, not {kind!r}', tag, write=False)
    if arm_align and mirror:
        return _fail_early(out_root, mp_, lod, 'arm_align is for unmirrored units only (a mirrored unit has its Mirror hand join)', tag, write=False)
    if (stitch or stitch_pack) and kind not in STITCH_KINDS:
        return _fail_early(out_root, mp_, lod, f'stitch is for modules with limb pieces only ({", ".join(STITCH_KINDS)}), not {kind!r}', tag, write=False)
    missing = [str(module_dir / x) for x in (f'reduced/lod_error_{lod}.glb', 'reduced/manifest.json', 'fit/align.json') if not (module_dir / x).is_file()]
    if missing:
        return _fail_early(out_root, mp_, lod, 'missing input: ' + ', '.join(missing), tag)
    problem = _race_problem(race)
    if problem:
        return _fail_early(out_root, mp_, lod, problem, tag)
    source_ok = None
    if expect_source_sha256 is not None:
        glb = module_dir / 'reduced' / f'lod_error_{lod}.glb'

        def source_ok():
            try:
                return _sha256(glb) == expect_source_sha256
            except OSError:
                return False
        if not source_ok():
            return _fail_early(out_root, mp_, lod, SOURCE_CHANGED, tag, write=False)
    fp_fn = (lambda: fingerprint_module(module_dir, lod, mirror)) if mirror else (lambda: fingerprint_module(module_dir, lod))   # (no choice: the call it was)
    if arm_align:
        fp_fn = lambda: fingerprint_module(module_dir, lod, arm_align=arm_align)   # noqa: E731
    if stitch:                                                        # (weld: the calls above, as they were)
        fp_kw = ({'mirror': mirror} if mirror else {}) | ({'arm_align': arm_align} if arm_align else {})
        fp_fn = lambda: fingerprint_module(module_dir, lod, **fp_kw, stitch=stitch)   # noqa: E731
    if stitch_pack:                                                   # the pack: the unit's normal fingerprint + 'stitch-pack'
        unit_fp = fp_fn
        fp_fn = lambda: stitch_pack_fingerprint(unit_fp())   # noqa: E731
    try:
        fp = fp_fn()
    except OSError as error:
        return _fail_early(out_root, mp_, lod, f'cannot read the inputs: {type(error).__name__}: {error}', tag)

    def run(attempt):
        import layers
        import outfit_mirror
        choice = outfit_mirror.parse(mirror)
        if stitch_pack:
            return pack_layers(module_dir, lod, attempt, choice) | ({'mirror_spec': mirror} if mirror else {})
        return layers.module_layers(module_dir, lod, attempt, **({'mirror': choice} if choice else {}),   # (no choice: the call is what it was)
                                    **({'arm_align': arm_align} if arm_align else {}), **({'stitch': stitch} if stitch else {}))
    if stitch_pack:
        return _publish(out_root, _Job(tag, lod, race, kind, mp_, fp, fp_fn, gpu, force, run, source_ok, pack=True))
    return _publish(out_root, _Job(tag, lod, race, kind, mp_, fp, fp_fn, gpu, force, run, source_ok, arm_align))


def build_bare(race, out_root=None, gpu=True, force=False):
    """Build the bare layers of one race (head, torso, lower_arm.r/l, and lower_leg.r/l + foot.r/l where the body has legs: the game body's own faces). out_root defaults
    to tools/preview/cache/layers/<race>. Same record / publish scheme as build_module (build_id 'bare-<fp[:12]>', pointer current_bare.json, no LOD).
    An invalid race (not a single identifier of an existing game body cache) returns a failed result and writes nothing."""
    problem = _race_problem(race)
    if problem:
        return _fail_early(None, f'bare:{race}', None, problem, 'bare', write=False)
    out_root = Path(out_root) if out_root else BARE_ROOT / race            # (race is a validated identifier: this stays inside BARE_ROOT)
    try:
        fp = fingerprint_bare(race)
    except OSError as error:
        return _fail_early(out_root, f'bare:{race}', None, f'cannot read the inputs: {type(error).__name__}: {error}', 'bare')

    def run(attempt):
        import layers
        return layers.bare_layers(race, attempt)
    return _publish(out_root, _Job('bare', None, race, 'bare', f'bare:{race}', fp, lambda: fingerprint_bare(race), gpu, force, run))


# ----------------------------------------------------------------------------------------------- parity

def _read_glb(path, morph=None, colours=False):
    p = str(HERE / 'checks')
    if p not in sys.path:
        sys.path.insert(0, p)
    import glbread2
    return glbread2.read(path, morph=morph, colours=colours)


def _tri_rows(V0, V1, F):
    """Per face: its corners in CYCLIC order (winding kept) starting at the corner with the smallest position key at weight 0 (so faces match whatever the
    primitive order), as a key row + the corner positions at weight 0 and 1 in that order, and the face order that sorts the keys."""
    import numpy as np
    P0, P1 = V0[F], V1[F]
    q = np.round((P0 + 4.0) * 1e5).astype(np.int64)
    kk = (q[..., 0] * 800001 + q[..., 1]) * 800001 + q[..., 2]
    o = (np.argmin(kk, axis=1)[:, None] + np.arange(3)[None]) % 3
    kk = np.take_along_axis(kk, o, 1)
    rows = np.lexsort((kk[:, 2], kk[:, 1], kk[:, 0]))

    def take(P):
        return np.take_along_axis(P, o[..., None], 1)[rows]
    return kk[rows], take(P0), take(P1), rows


def compare_glb(ref_glb, new_glb, tie_max=12, pos_tol_mm=0.05):
    """Compare two layer GLBs: face / vertex counts, per-material face counts and, with faces matched by position AND winding (the primitive order may
    differ), the vertex distance (mm) at morph weight 0 and 1, the face material names and their colour values (baseColorFactor).
    A face whose material differs only in its garment ROLE (both roles non-skin, same provenance) is a tie-break face (the old hash-seed-dependent vote
    of geodiv.relabel_off_body_skin; reported separately, at most `tie_max` of them are accepted); any other difference is real.
    Returns the measurements plus 'ok' and 'problems'."""
    import numpy as np
    sys.path.insert(0, str(HERE / 'checks'))
    import glbread2
    V0, F0, M0, C0 = _read_glb(ref_glb, colours=True)
    V0f = _read_glb(ref_glb, morph='fill')[0]
    V1, F1, M1, C1 = _read_glb(new_glb, colours=True)
    V1f = _read_glb(new_glb, morph='fill')[0]
    out = {'faces_ref': int(len(F0)), 'faces_new': int(len(F1)), 'verts_ref': int(len(V0)), 'verts_new': int(len(V1))}
    mats0 = {m: int((M0 == m).sum()) for m in sorted(set(M0.tolist()))}
    mats1 = {m: int((M1 == m).sum()) for m in sorted(set(M1.tolist()))}
    out['roles_equal'] = mats0 == mats1
    out['roles_ref'], out['roles_new'] = mats0, mats1
    out['w0_max_mm'] = out['w0_mean_mm'] = out['w1_max_mm'] = out['w1_mean_mm'] = None
    out['faces_matched'] = False
    out['tie_break_faces'] = out['role_diff_faces'] = out['colour_diff_faces'] = None
    problems = []
    if len(F0) == len(F1):
        k0, a0, a1, r0 = _tri_rows(V0, V0f, F0)
        k1, b0, b1, r1 = _tri_rows(V1, V1f, F1)
        out['faces_matched'] = bool((k0 == k1).all())
        if out['faces_matched']:
            m0, m1 = M0[r0], M1[r1]
            role0, prov0 = glbread2.split_names(m0)
            role1, prov1 = glbread2.split_names(m1)
            diff = m0 != m1
            tie = diff & (prov0 == prov1) & (role0 != 'skin') & (role1 != 'skin')
            out['tie_break_faces'] = int(tie.sum())
            out['role_diff_faces'] = int((diff & ~tie).sum())
            out['colour_diff_faces'] = int((np.abs(C0[r0] - C1[r1]).max(1) > 1e-6)[~tie].sum())
            d0 = np.linalg.norm(a0 - b0, axis=2)
            d1 = np.linalg.norm(a1 - b1, axis=2)
            out.update(w0_max_mm=float(d0.max() * 1000), w0_mean_mm=float(d0.mean() * 1000), w1_max_mm=float(d1.max() * 1000), w1_mean_mm=float(d1.mean() * 1000))
    if out['faces_ref'] != out['faces_new']:
        problems.append(f"face count {out['faces_ref']} vs {out['faces_new']}")
    elif not out['faces_matched']:
        problems.append('faces differ in position or winding')
    else:
        if out['role_diff_faces']:
            problems.append(f"{out['role_diff_faces']} faces differ in role / provenance (not a tie-break)")
        if out['tie_break_faces'] > tie_max:
            problems.append(f"{out['tie_break_faces']} tie-break role differences (more than {tie_max})")
        if out['colour_diff_faces']:
            problems.append(f"{out['colour_diff_faces']} faces differ in colour")
        if max(out['w0_max_mm'], out['w1_max_mm']) > pos_tol_mm:
            problems.append(f"vertex positions differ by {max(out['w0_max_mm'], out['w1_max_mm']):.3f} mm")
    out['ok'], out['problems'] = not problems, problems
    return out


def _json_diff(a, b, path='', out=None, tol=1e-6):
    """Leaves that differ between two notes trees (floats within tol equal); timing / bookkeeping keys are skipped."""
    out = [] if out is None else out
    skip = ('seconds', 'code_mtime', 'glb', 'module', 'module_path', 'set', 'job', 'ring_original_merged', 'ring_line_vertices')   # (the last two: added since the prototype)
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k in skip:
                continue
            if k not in a or k not in b:
                out.append(f'{path}/{k}: only in {"ref" if k in a else "new"}')
            else:
                _json_diff(a[k], b[k], f'{path}/{k}', out, tol)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f'{path}: length {len(a)} vs {len(b)}')
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                _json_diff(x, y, f'{path}[{i}]', out, tol)
    elif isinstance(a, float) or isinstance(b, float):
        try:
            if abs(float(a) - float(b)) > tol * max(1.0, abs(float(a))):
                out.append(f'{path}: {a} vs {b}')
        except (TypeError, ValueError):
            out.append(f'{path}: {a} vs {b}')
    elif a != b:
        out.append(f'{path}: {a} vs {b}')
    return out


def _parity_fail(error, **extra):
    return dict({'status': 'failed', 'error': error, 'problems': [error], 'slots': {}}, **extra)


def parity(ref_dir, ref_set, new_dir, lod=None, tie_max=12):
    """Compare a new build with the prototype's <ref_dir>/<slot>__<ref_set>.glb. new_dir is a build folder (has build.json) or an out_root with
    pointers (current_<lod>.json; `lod` picks one, else it must be the only one). Checks the expected slot set (the build's required slots must exist in
    the reference, the build and the reference must have the same slots), then per slot compare_glb (+ notes and the mirrored flag). A missing input, a
    missing / extra slot or any difference beyond the tie-break is a failure. Returns {'status': 'ok'|'failed', 'slots': {slot: result}, 'problems': [...],
    'tie_break': {slot: n}, 'build_id', 'kind', 'lod'}."""
    ref_dir, new_dir = Path(ref_dir), Path(new_dir)
    if not ref_dir.is_dir():
        return _parity_fail(f'reference folder not found: {ref_dir}')
    if not new_dir.is_dir():
        return _parity_fail(f'build folder not found: {new_dir}')
    if not (new_dir / 'build.json').is_file():
        ptrs = {p.name[len('current_'):-len('.json')]: p for p in new_dir.glob('current_*.json')}
        pick = lod if lod else (next(iter(ptrs)) if len(ptrs) == 1 else None)
        if pick is None or pick not in ptrs:
            return _parity_fail(f'no build.json in {new_dir} and no unambiguous pointer (pass --lod; found: {sorted(ptrs) or "none"})')
        rec = _read_json(ptrs[pick])
        if not isinstance(rec, dict) or not rec.get('build_id'):
            return _parity_fail(f'pointer {ptrs[pick].name} unreadable')
        new_dir = new_dir / rec['build_id']
    rec = _read_json(new_dir / 'build.json')
    if not isinstance(rec, dict):
        return _parity_fail(f'build.json missing or unreadable in {new_dir}')
    problems = [f'build: {p}' for p in validate_build(new_dir, digests=False)]      # (parity compares the bytes that are there)
    kind = rec.get('kind')
    known = SLOT_PROTOTYPE.get(kind, SLOT_ALLOWED.get(kind, ()))      # the prototype had no shoe joins: those slots have nothing to compare with
    new_slots = sorted(p.stem for p in new_dir.glob('*.glb') if p.stem in known or p.stem not in list(SLOT_ALLOWED.get(kind, ())) + list(LEG_SLOTS + FOOT_SLOTS))
    ref_slots = sorted(k for k in known if (ref_dir / f'{k}__{ref_set}.glb').is_file())
    required = [k for k in rec.get('required') or [] if k in known]
    for k in required:
        if k not in ref_slots:
            problems.append(f'required slot {k} has no reference {k}__{ref_set}.glb')
    for k in sorted(set(ref_slots) - set(new_slots)):
        problems.append(f'slot {k} is in the reference but not in the build')
    for k in sorted(set(new_slots) - set(ref_slots)):
        problems.append(f'slot {k} is in the build but not in the reference')
    if not new_slots:
        problems.append('the build has no GLB')
    slots, tie = {}, {}
    for slot in sorted(set(new_slots) & set(ref_slots)):
        ref, g = ref_dir / f'{slot}__{ref_set}.glb', new_dir / f'{slot}.glb'
        r = compare_glb(ref, g, tie_max=tie_max)
        jr, jn = _read_json(ref.with_suffix('.json')), _read_json(g.with_suffix('.json'))
        r['notes_diff'] = _json_diff(jr.get('notes'), jn.get('notes')) if jr and jn else ['no json']
        r['mirrored_flag_equal'] = bool((jr or {}).get('mirrored_from_right') == (jn or {}).get('mirrored_from_right'))
        if r['notes_diff'] and not r['tie_break_faces']:             # (a tie-break face may also change a count in the notes)
            r['ok'] = False
            r['problems'].append(f"notes differ ({len(r['notes_diff'])}: {r['notes_diff'][0][:100]})")
        if not r['mirrored_flag_equal']:
            r['ok'] = False
            r['problems'].append('mirrored_from_right differs')
        if r['tie_break_faces']:
            tie[slot] = r['tie_break_faces']
        problems += [f'{slot}: {p}' for p in r['problems']]
        slots[slot] = r
    return {'status': 'failed' if problems else 'ok', 'build_id': rec.get('build_id'), 'kind': kind, 'lod': rec.get('lod'), 'required': required,
            'slots': slots, 'tie_break': tie, 'problems': problems}


# ----------------------------------------------------------------------------------------------- CLI

class _ArgError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _ArgError(message)


def _emit(res, code=None):
    print(json.dumps(res, default=float), flush=True)
    if code is None:
        code = 0 if res.get('status') in ('ok', 'current') else 1
    return code


def main(argv=None):
    try:
        return _main(argv)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        return _emit({'status': 'failed', 'error': 'interrupted'}, 1)
    except BaseException as error:  # noqa: BLE001
        return _emit({'status': 'failed', 'error': f'{type(error).__name__}: {error}', 'traceback': traceback.format_exc()}, 1)


def _main(argv):
    ap = _Parser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('module')
    a.add_argument('module_dir')
    a.add_argument('--lod', required=True, choices=LODS)
    a.add_argument('--out')
    a.add_argument('--cpu', action='store_true')
    a.add_argument('--force', action='store_true')
    a.add_argument('--expect-source-sha256', dest='expect_source_sha256')
    a.add_argument('--mirror', help='none | left[:snap[:wrist|elbow|mirrored]] | right[:snap]: the Mirror choice of an outfit unit (snap in %% of the height)')
    a.add_argument('--arm-align', dest='arm_align', help='none | hand: the hand-aligned variant build of an unmirrored outfit unit (its own pointer current_<lod>__hand.json)')
    a.add_argument('--stitch', help='weld (default) | strip | socket | garment: the stitch method of the limb pieces (gloves, boots, shoes); for scratch builds (--out)')
    a.add_argument('--stitch-pack', dest='stitch_pack', action='store_true',
                   help="build the unit's stitch pack instead: its limb pieces with every non-weld method (its own pointer current_<lod>__stitch.json)")
    b = sub.add_parser('bare')
    b.add_argument('race')
    b.add_argument('--out')
    b.add_argument('--cpu', action='store_true')
    b.add_argument('--force', action='store_true')
    c = sub.add_parser('parity')
    c.add_argument('ref_dir')
    c.add_argument('ref_set')
    c.add_argument('new_dir')
    c.add_argument('--lod', choices=LODS)
    c.add_argument('--json')
    try:
        args = ap.parse_args(argv)
    except _ArgError as error:
        return _emit({'status': 'failed', 'error': f'argument error: {error}', 'previous_build': None}, 1)
    if args.cmd == 'parity':
        res = parity(args.ref_dir, args.ref_set, args.new_dir, lod=args.lod)
        if args.json:
            try:
                Path(args.json).write_text(json.dumps(res, indent=1, default=float), encoding='utf-8')
            except OSError as error:
                res['problems'].append(f'cannot write {args.json}: {error}')
                res['status'] = 'failed'
        return _emit(res, 0 if res['status'] == 'ok' else 1)
    if args.cmd == 'module':
        out = Path(args.out) if args.out else Path(args.module_dir) / 'layers'
        tag = args.lod + (f'{VARIANT_SEP}{STITCH_PACK}' if args.stitch_pack else f'{VARIANT_SEP}{args.arm_align}' if args.arm_align in ARM_ALIGN else '')
    else:
        out = Path(args.out) if args.out else BARE_ROOT / args.race
        tag = 'bare'
    try:
        if args.cmd == 'module':
            res = build_module(args.module_dir, args.lod, args.out, gpu=not args.cpu, force=args.force, expect_source_sha256=args.expect_source_sha256,
                               mirror=args.mirror, arm_align=args.arm_align, stitch=args.stitch, **({'stitch_pack': True} if args.stitch_pack else {}))
        else:
            res = build_bare(args.race, args.out, gpu=not args.cpu, force=args.force)
    except ValueError as error:                                       # bad arguments (no such module dir)
        res = {'status': 'failed', 'error': f'ValueError: {error}', 'previous_build': _previous_build(out, tag)}
    except Exception as error:  # noqa: BLE001
        res = {'status': 'failed', 'error': f'{type(error).__name__}: {error}', 'traceback': traceback.format_exc(), 'previous_build': _previous_build(out, tag)}
    return _emit(res)


if __name__ == '__main__':
    sys.exit(main())
