# tools/layers - the layer builder (pipeline v2, phase 2)

**Status (2026-11-25, phase 6):** this is the only layer builder. The prototype in `experiments/shell_slots_20261122/` was retired: its code, its
Mix page server (:8790) and its viewer pages were removed (commit `82e6de1` has them); only its README and its local `out/` data (the parity reference)
remain. Builds run through the preview app: **Approve** in its 3D tab queues `build_module` for every unit at the approved LOD (and `build_bare` per
race), its Aligned tab shows the result with the Amount sliders, and its Mix tab tries any built layers on.

Builds the **swappable layers** of a generated module: per slot one GLB with the garment and its own skin cut on the game body's ring loops, with
the morph target `fill` (the Amount slider). Moved here from `experiments/shell_slots_20261122/` (commit `a626d23` / tag `pre-pipeline-v2` has the
original) with the geometry code unchanged; see `PIPELINE_V2_PLAN.md` section 6 and `tools/preview/v2/DESIGN.md`.

| Module | Slots it builds (all REQUIRED) |
| --- | --- |
| `outfit` | `outfit` (everything below the neck); on a body with legs also `outfit_above_knee` and `outfit_above_ankle` (required) and the shoes `lower_leg.l/.r`, `foot.l/.r` (OPTIONAL: see "Outfit shoes"); since 2026-12-03 (contract 3) the outfit layers of an unmirrored unit end at the elbows and its arm ends `forearm_gen.r/.l`, `hand_gen.r/.l` are OPTIONAL slots of their own, and since 2026-12-10 (contract 4) so are their reflections for the other side `forearm_gen_fromr.l`, `hand_gen_fromr.l`, `forearm_gen_froml.r`, `hand_gen_froml.r` (see "Outfit hand joins") |
| `body_armor` | `torso` |
| `right_gauntlet_boot` | `lower_arm.l`, `lower_arm.r`, `lower_leg.l`, `lower_leg.r` (the `.l` ones mirrored from the right, JSON `mirrored_from_right: true`); a race whose game body has no leg slots (gnome, decided by `layers.slots()`, not by name) needs only `lower_arm.l/.r` |
| bare (per race) | `head`, `torso`, `lower_arm.l/.r`, `lower_leg.l/.r`, `foot.l/.r` (legs / feet only where the body has them), `hand.l/.r` (contract 3): the game body's own faces (no `fill` morph) |

**A required slot with no garment fails the build** (`no garment found for lower_leg.r (boot)`): a one-glove or one-boot publish, or a module whose boots
were labelled as skin, never reaches Aligned. The contract is checked twice: on the layer code's result (`build._check_result`) and again, from
`build.json`, whenever a build is reused (`build.validate_build`). Both compare with `build.required_slots(kind, race)` (phase 3 review F4): the EXACT
slot list of that kind on that race, legs taken from the race's game body cache (`tools/preview/cache/bases/<race>.npz`: faces of `leg_stretch.<s>` /
`foot.<s>`, read with a stdlib .npy reader, since the v2 server imports build.py and has no numpy). A stored build whose `required` list or slot map is
not exactly that list (both boots removed with their declaration, an extra foreign slot), whose slot path is not `<build_id>/<slot>.glb`, or whose
`kind` / `race` / `module` / `lod` is not the module's own, is invalid. The v2 server applies the same rule to pointers (`v2/builds.py`): it calls
`validate_build` itself (phase 3 re-check R3), so a publication the builder would not reuse is never published for v2 either.

## Outfit shoes (user decisions 2026-11-28)

An outfit is generated with footwear on the anatomical RIGHT foot only (the left foot is a bare white anchor). The build makes the shoes separate,
swappable layers with the armour slot code (`layers.build_layer`: whole faces, seam vertices moved onto the game body's ring, end caps where garment
runs past a ring); the wearable's `ankle_foot_piece` / `split_pair` (`tools/tripo_pipeline/wearcut.py`) is NOT used (the user: it did not work well).

| Join | Outfit layer above it | Shoes below it | Seam on the game body |
| --- | --- | --- | --- |
| knee | `outfit_above_knee` (outfit minus both lower legs) | `lower_leg.r/.l` (shin + foot, the armour boot slot) | `thigh_stretch` / `leg_stretch` border |
| ankle | `outfit_above_ankle` (outfit minus both feet) | `foot.r/.l` | `leg_stretch` / `foot` border (one clean ring on every race) |

**Both joins are built for every outfit unit of a body with legs** (the gnome has none: her outfit stays the one `outfit` layer). There is no mid-shin
join: the game bodies have no edge loop there. The right shoe is cut from the module; **the left shoe is the mirrored right one** (`gd.mirror_mesh`
across `fit_lab.mirror_plane`, exactly the armour boots' step; `mirrored_from_right: true` in the slot JSON and in `metrics.mirrored_from_right`); the
generated left shin / foot is not used for the shoe. Bare `foot.l/.r` (and the existing bare `lower_leg.l/.r`) are the **Barefoot** option.

**Which garment is the shoe** (`layers.join_garment`, per join; an outfit is ONE connected surface, so the armour rule "whole garment pieces" is
applied per colour piece = connected faces of one role):
- nothing is footwear unless the right foot is shod (`FOOT_SHOD`: at least 25 % of the foot is garment);
- footwear starts at the garment on the foot: a piece with at least half its area below the join on the right that holds some of the foot's
  garment (`FOOT_SEED`) is the shoe, whole (its top may run past the join: it overlaps the outfit layer and is end-capped, like a tall armour
  boot), and it grows over the other pieces mostly below the join that touch it (hose into the shoe at the knee join);
- everything else stays with the outfit, whole: trousers, leggings or a hem over the ankle run past the join and are end-capped, and a skirt
  panel or a leg wrap round the shin that does not touch the footwear is never a "shoe" (a barefoot outfit has no shoe layers at either join);
- except the piece that holds half the foot's garment without being mostly below the join: the footwear in one colour with what is above it (a
  tall boot at the ankle join, footed leggings). Only that piece is divided at the join, by the body part of each face;
- a small piece of another colour wholly on the right lower leg that touches only the shoe (a sock top, a cuff) goes with the shoe;
- on the LEFT, a piece mostly below the join in a colour of the right shoe is the shoe's generated twin (the left hose at the knee join, a left
  shoe the generator drew anyway): dropped, the mirrored right shoe replaces it. Other garment on the left leg stays with the outfit.
The shoe layers are **optional slots**: a barefoot outfit, or one whose footwear ends above a join, simply has no pair there (`metrics.skipped`); a
shoe layer the layer code cannot build drops its pair with a build warning and never fails the outfit.

**The default choice** (`layers.shoe_evidence` -> `layers.pick_shoes`, stored as `metrics.shoes = {join, barefoot, reason, shaft, shoe_role,
evidence}` in build.json; the app's Shoes control starts from it and shows `reason` as its tooltip). Measured on the labels the build reads (the
approved LOD, with the user's label edits when the build source is the post-select shadow module): the share of the right foot that is garment, and
the shin in 10 slices from the ankle to the knee (skin share + colour shares), plus the band just above the knee.
- **barefoot** when less than 25 % of the right foot is garment (join: ankle);
- otherwise **ankle**, so trousers, leggings and hems on the shin stay with the outfit;
- **knee** when the footwear is a boot: the shoe's colour covers at least half of every slice from the ankle up over at least 25 % of the shin and
  ends at a real top (skin or another colour above it), or reaches the knee with something else above the knee. A shoe colour that runs on above the
  knee is leggings / a one-piece: ankle.

**Contract** (`build.CONTRACT = 2` then; 3 since the hand joins, below; build.json `contract`, `required`, `optional`): see `build.py`'s module doc. A build.json without `contract` is
contract 1 (before this change: `outfit` only, bare without feet); it is validated against the contract-1 lists and stays a valid publication, so
approved / completed sets keep loading. It is stale (the code changed), and its rebuild publishes contract 2.

**Cost** (scratch builds 2026-11-28, GPU, human_male, quiet machine): an outfit unit takes about 3x as long as before (11.6 s -> 31 s, 21.7 s ->
68 s; up to 4x was measured while other jobs ran): three layers of the size of the old one (`outfit` and the two above-join layers, 5 to 25 s each)
plus the four shoe layers (about 2 s each). The full `outfit` layer is still built (the gnome's only layer, and what a contract-1 consumer expects);
no page shows it any more for a body with legs, so dropping it there would save about a third.

## Outfit arm fit (user 2026-12-03; `geodiv.fit_outfit_arms`, `geodiv.ARM_FIT`)

An outfit's arms and hands are the GENERATOR's, placed only by the body alignment (`align_body.py`: a similarity + small per-bone rotations, no
bone lengths). Measured on the published builds: the generated hand 110 / 61 mm from the game hand (peasant_outfit_09 gnome_female: the arm posed
differently), 54 / 51 mm (ragged_outfit_17 gnome_female: the arm too short), 30 / 42 mm (ragged_outfit_17 human_female: too long), 36-46 mm
(orc_male). Every outfit module (mirrored or not) now has its arms retargeted onto the game arms **before anything is cut** (`layers.module_layers`,
right after `prep`), so every outfit layer, the arm ends below, the shoes' evidence and a mirrored unit's hand join see the fitted arms.

- **Game joints** (`_arm_game_joints`): shoulder = the rig's `arm_stretch` head (else the centre of the upper arm's border with the torso); elbow and
  wrist = the centres of the game body's part borders (`_joint`: the rings the layers are cut on); hand = the area-weighted centre of the game hand.
- **Generated arm** per side: the faces labelled with that arm's parts (the module's per-face body parts, transferred from the base fit), its largest
  connected piece plus pieces within `ARM_FIT_NEAR` (8 % of the height) of it; hand = the area centre of its `hand` faces (bare skin: reliable).
- **Generated elbow**: the elbow the game arm's own bend predicts (the game arm turned and scaled about the shoulder so its hand centre is on the
  generated one), unless the section of the arm through the centre of its `arm_stretch | forearm_stretch` label border is reliable: at least
  `ARM_FIT_ELBOW_SKIN` (50 %) bare skin around the border and within `ARM_FIT_ELBOW_TRUST` (3 % of the height) of the prediction. (A sleeve's section
  centre is not the arm's: on wide gnome sleeves it lay 60-110 mm off while the hand fitted within 10 mm, and bending the arm to it turned up to 61
  faces over.) `elbow_from` / `elbow_why` say which.
- **Two-bone retarget**: the upper arm turns about the shoulder (a swing: the shortest rotation, no twist) and stretches along itself so the
  generated elbow lands on the game elbow; the forearm turns about the elbow and stretches so the generated hand centre lands on the game hand's; the
  hand beyond the wrist follows rigidly (turned, never stretched: the stretch is applied only to the part of each point along the bone, clipped to the
  bone's length). Caps: `ARM_FIT_MAX_DEG` 35 degrees per bone, stretch `ARM_FIT_STRETCH` 0.8 to 1.25 (`capped` lists what hit them; a capped elbow
  is carried along and the forearm aims from where it went).
- **Weights** (linear blend of the two bone maps): the arm against the rest of the module by distance along the mesh from either side of the
  arm's label border (`ARM_FIT_SHOULDER_BLEND` = 4 % of the height half width), so the shoulder and armpit of a garment bend instead of tearing;
  the forearm against the upper arm across the elbow plane (bisector of the two bones, `ARM_FIT_ELBOW_BLEND` = 3 %). Vertices outside the blend keep
  their exact coordinates; a side whose fit moves nothing by `ARM_FIT_MIN_MOVE_MM` is left alone (`skipped`, 'the arm already fits'); a side without
  a generated hand (`ARM_FIT_MIN_HAND_FACES`) or with a forearm under 40 % of the game's is skipped with the reason.
- **Record**: build.json `metrics.arm_fit` = `{status, sides: {r, l: {status, reason?, elbow_from, elbow_why?, shoulder_from, joints_mm {before {elbow,
  hand}, after {hand}} (generated minus game), upper / fore {angle_deg, stretch}, capped, hand_offset_mm {before, after} (area centres),
  moved_vertices, moved_mm_max, faces_turned}}, faces_turned}`. An exception skips the fit with a build warning (`arms not fitted: ...`).

**Evaluation** (2026-12-03, the module itself before / after the fit; `hand` = the vertex-mean measure of the hand-labelled faces against the game
hand's, as the survey that found the problem; `chamfer` = the mean two-way surface distance between the game hand and the generated hand faces):
24 gnome_female outfits (48 arms): hand median 33 -> 22 mm, p90 58 -> 34, max 111 -> 42; chamfer median 14 -> 11, p90 33 -> 26 (26 arms better by
more than 2 mm, 1 worse: goth_32 right 32 -> 36); turns median 2 degrees, max 15; 34 faces turned over in all (max 9 on one arm). Both test sets on
the ten other races (40 arms): hand median 14 -> 12, p90 37 -> 25, max 46 -> 30; chamfer median 6 -> 5 (3 better, none worse); 0 faces turned.
Ten other outfits of other races: hand 5-43 -> 3-38 mm, 0-1 faces turned. The area centres land within 1 mm wherever no cap hit (by
construction); the vertex-mean measure keeps 10-30 mm on low-poly hands (it weighs where the vertices are, the game hand's are on its fingers), and
the gnome hands keep a chamfer of 10-30 mm (the generated gnome hand is a different shape: the fit moves it, it does not reshape it).

## Hand-aligned arm fit (user 2026-12-10; `geodiv.fit_outfit_arms(anchor='hand')`, `build.py --arm-align hand`)

An OPTIONAL second build of an unmirrored outfit unit, made only on demand (the Aligned modal's **Align arms by hand** checkbox, per race,
default off). The normal arm fit (section above) anchors on the centre of every face LABELLED hand. On a wide sleeve the label reaches into the
sleeve end, so that centre lies well inside the sleeve and the fit pulls the arm until the sleeve end sits on the game hand: the bare hand ends
up too high (african_tribal_outfit_05_sahel_indigo_farmer human_male 0p2: 803 cm2 labelled `hand.r`, 405 cm2 of it skin; the label centre is
77 mm from the bare hand's; the bare hand was 9 mm from the game hand BEFORE the fit and `hand_gen.r` 88 mm from it after).

The variant runs the same two-bone fit with another anchor:

- **The visible hand** (`geodiv._visible_hand`): the bare skin faces labelled hand, plus the skin connected to them through skin on the
  forearm + hand labels, no further from the fingertips than the game hand is long (a bare forearm is not the hand).
- Its area centre goes onto the game hand's centre. A hand partly inside its sleeve (less than `ARM_FIT_HAND_FULL` = 85 % of the game hand's
  length visible) goes onto the centre of the game hand's END of the same length instead, so its wrist edge is not pulled out to the ring.
- The forearm bone ends at the visible hand's wrist edge, so that edge lands on the wrist ring; the hand moves rigidly as before.
- Unchanged: the caps (`ARM_FIT_MAX_DEG` 35 degrees, `ARM_FIT_STRETCH` 0.8 - 1.25), the blend at the shoulder, `faces_turned`, the elbow
  estimate, everything after the fit (cuffs, hand joins, arm ends, elbow seam, mirrored arm ends).
- **Fallback per side:** a side with too little bare hand (fewer than `ARM_FIT_HAND_MIN_FACES` = 3 skin faces, less than
  `ARM_FIT_HAND_MIN_AREA` = 15 % of the game hand's area, or less than `ARM_FIT_HAND_MIN_LEN` = 25 % of its length) is fitted the normal way;
  its note says why (`hand_fallback`, `mode: "label"`).

`metrics.arm_fit` of the variant has `mode: "hand"` and per side `mode`, `hand_skin` {faces, area_cm2, length_mm, game_length_mm, visible,
target centre | end}, `hand_offset_mm` {before, after} (now the VISIBLE hand's centre against its target), `label_hand_offset_mm` {before,
after} (the labelled hand, what the normal fit brings to 0), `wrist_edge_mm` and `hand_dir_deg` {before, after}. The normal build's notes are
exactly what they were (no `mode` key).

**Storage.** The option is a build input: `fingerprint_module(..., arm_align='hand')` adds `arm_align=hand` (nothing without it), the build id
is `<lod>__hand-<fp12>`, and the pointer is `layers/current_<lod>__hand.json` BESIDE `current_<lod>.json`, which a variant build never
reads, replaces or deletes (its failure file is `last_failure__hand.json`). `build.json` records `arm_align: "hand"`. Only unmirrored `outfit`
modules: another module, or `--mirror` with `--arm-align`, fails before anything is written. `restamp.py` reads the variant pointers as
entries of their own (`arm_align`), and the stale scan reads one only while its race's choice is on.

**Known limits (2026-12-10).** Measured on three units (both builds each): african_tribal_05 human_male 0p2: `hand_gen.r` 88 -> 7 mm from
game `hand.r` (whole layer; height exact), elbow seam 0.00 mm in both; a tight sleeve (african_ceremonial_04 human_female 0p4) is the same
build to within 0.3 mm; a robe whose labelled hand already IS the bare hand (wizard_robes_03 orc_male 0p4) gains nothing (25 -> 41 mm right,
24 -> 28 mm left). On a very low-poly hand the wrist seam's fold relax (`snap_to_rings`, `FOLD_RELAX_ITERS`) could shrink `hand_gen` once the
hand sits on the ring (african_tribal_05 `hand_gen.l`: 113 of 391 cm2 left). In this variant only, the `hand_gen` slots (own and mirrored)
therefore drop the fold relax when it would leave the layer under `RELAX_KEEP_AREA` (90 %) of its area (slot notes `seams.fold_relax_dropped`;
african_tribal_05 `hand_gen.l` keeps 342 cm2, 3.3 mm from game `hand.l`). Normal builds never use the guard.

## Outfit hand joins (user 2026-12-03; `layers.HAND_JOINS`, `ARM_END_SLOTS`, `arm_garment`, `hand_evidence`, `pick_hands`)

The arm ends of an outfit are layers of their own, like its shoes, so the app can show the game's hands (the user: "do both, with a checkbox to
switch the hand stitching off"). **Slot scheme** (chosen so the hand joins combine with the two shoe joins without another outfit layer): every
outfit layer of an UNMIRRORED unit on a body with whole arms (`arm_parts`: upper arm, forearm and hand on both sides; every race, the gnome too)
ends at the game body's **ELBOW** rings (`arm_stretch | forearm_stretch`), and the generated arm ends, after the arm fit, are two OPTIONAL slots per
side, cut with the ordinary layer code (whole faces, seam vertices moved onto the game body's rings, body strip, end caps where garment runs past a
ring, the Amount morph):

| Slot | Game parts | Rings |
| --- | --- | --- |
| `forearm_gen.r` / `.l` | `forearm_stretch.<s>` | elbow ring and wrist ring (`forearm_stretch | hand`) |
| `hand_gen.r` / `.l` | `hand.<s>` | wrist ring |

The app composes (`tools/preview/v2/catalog.py hand_pieces`, the Hands box; DESIGN_PHASE3.md section M):

| Hands choice | Arm ends shown with the outfit layer |
| --- | --- |
| Game hands, Wrist (default) | own `forearm_gen.r/.l` + the bare `hand.r/.l` |
| Game hands, Elbow | the bare `lower_arm.r/.l` (the game forearm + hand) |
| own hands (Game hands off) | own `forearm_gen.r/.l` + own `hand_gen.r/.l` (the join does not matter) |

With **Arm ends from** Right / Left (below) the own pieces of the other side are that arm's reflections instead (`forearm_gen_fromr.l` for
`forearm_gen.l`, and so on); the game pieces are the same.

so a combination of a shoe join and a hand join never needs an outfit layer of its own (3 outfit layers on a body with legs, as before, plus 4
small arm-end layers; the bare layers gain `hand.r/.l`, like `foot.r/.l` for Barefoot). Each side is cut from its own side (an outfit keeps both
hands bare: these four slots are never mirrored; the reflections are four more slots, "Arm ends from" below); a slot without faces (a long sleeve covering the whole forearm: the sleeve stays with the outfit) is simply
skipped, so there is **no pair rule** for these slots (`build.ARM_END_LIMBS`). A slot the layer code cannot build is dropped with a warning (the app
then shows the game piece). The seams meet exactly: the outfit's elbow seam, both seams of `forearm_gen` and the bare pieces share the game ring's
vertices at both Amount ends (checked on the scratch builds below: 5/5, 10/10, 11/11, 17/17 ring vertices wherever skin reaches the ring).

**Which garment goes with an arm end** (`arm_garment`; colour pieces, as `join_garment` for the shoes): a piece with at least `JOIN_WHOLE`
(50 %) of its area on one side's forearm + hand goes with that side, whole; a piece that does not reach a forearm stays with the outfit, whole (a
bodice, a skirt). Cuffs, bands and bracelets go with `forearm_gen` (shown with the Wrist join and with own hands; the Elbow join shows the game
forearm instead, without them).

**Cuffs stay with the forearm, decided for both sides together** (user report 2026-12-10; `HAND_WHOLE` = 0.8, `ARM_PAIR_NEAR` = 0.08,
`_mirror_pairs`; `notes.arm_pieces`, `notes.hand_pairs`): an arm-end piece goes with `hand_gen` only when at least `HAND_WHOLE` of its area is on
the hand (a ring, a hand wrap); anything that crosses the wrist line stays with `forearm_gen`, so `hand_gen` is the bare hand plus the pieces
almost all on it. Two arm-end pieces of the same colour, one per side, whose centres are each other's nearest across the game body's mirror
plane and within `ARM_PAIR_NEAR` x the body height there, are a left / right pair and are decided from the MEAN of their two hand shares, so a
symmetric design never ends up `forearm_gen` on one side and `hand_gen` on the other. Before, the limit was half of the piece's arm-end share,
per side: african_tribal_outfit_05_sahel_indigo_farmer human_male has the same yellow cuff across both wrists, 47 % of it on the right hand and
53 % on the left, so the right cuff went to `forearm_gen.r` and the left one to `hand_gen.l`, which Game hands at the wrist hides: the left cuff
was missing. 30 of the 467 outfit builds had such a left / right mismatch.

**Sleeves are divided** (user report 2026-12-05, `SLEEVE_SPLIT`, `SLEEVE_SPLIT_MIN` = 0.10; `notes.sleeves_split` = `{r, l}`): a piece with at
least `JOIN_WHOLE` of its area on one side's arm (upper arm + forearm + hand) AND at least `SLEEVE_SPLIT_MIN` on the upper arm AND at least
`SLEEVE_SPLIT_MIN` on forearm + hand is a SLEEVE and is divided at the elbow (per face by the body part each face carries until 2026-12-10; on the elbow plane since, "The elbow
border of a divided sleeve" below): forearm faces go to `forearm_gen.<s>`,
hand faces too (since 2026-12-10: a sleeve end past the wrist line stays with the forearm; `hand_gen.<s>` before), everything else (upper arm,
stray parts) stays with the outfit. The whole-piece rule above left a full-length sleeve
on whichever side of the 50 % threshold it happened to fall (noble_outfit_01_norman_bliaut_lord orc_female, two identical blue sleeves: right
46 % forearm + hand / 51 % upper arm stayed whole in the outfit, with `forearm_gen.r` empty, so the sleeve was end-capped where the generated cuff
ended and the game hand sat detached and at an angle; left 50.3 % / 48.1 % went whole to `forearm_gen.l`, which then spanned the elbow up to the
shoulder and took the upper sleeve with it). Now both sleeves end in the outfit at the elbow ring and `forearm_gen` carries the forearm sleeve cut
on the elbow and wrist rings (scratch build 2026-12-05: `forearm_gen.r/.l` z 0.80-1.22, both arms built, 0 boundary edges, no warnings). A cuff
or band that does not cross the elbow (under 10 % upper arm) keeps the whole-piece rule.

**Sleeves that are one piece with the body are divided too** (user report 2026-12-10, `BODY_SLEEVE_SPLIT`, `BODY_SLEEVE_MIN` = 0.10;
`notes.body_sleeves_split` = `{r, l}`): a piece that is neither an arm-end piece nor a sleeve by the rules above (a robe or coat whose sleeves
are one colour piece with its body: not mostly on one arm) but whose area on a side's forearm + hand is at least `BODY_SLEEVE_MIN` of the
module's whole forearm surface on that side is cut per face on that side: its forearm and hand faces go to `forearm_gen.<s>`, the rest stays
with the outfit. Before, such a sleeve stayed in the outfit layers down to the wrist (the same report: the robe is one primary piece of
18,228 cm2 with about 1,000 cm2 on each forearm), so the outfit layers did not end at the elbow rings, and at the Elbow join the game forearm
ran inside the sleeve and poked through it. Now Game hands at the elbow shows the bare game forearm with no sleeve round it, and Game hands at
the wrist looks as before at Amount 0 (outfit + `forearm_gen` are the whole sleeve). A few stray faces labelled forearm (under `BODY_SLEEVE_MIN`:
a skirt by a hanging hand) stay with the outfit. `BODY_SLEEVE_SPLIT = False` switches the rule off.

**Arm ends from the other side** (user 2026-12-10, `MIRRORED_ARM_ENDS`, `ARM_END_MIRRORED`; `metrics.hands.mirrored` = `{slot: built | why
not}`): the two generated arms of an outfit are often not the same (one cuff drawn better than the other), so every unit with the hand joins
also builds the reflection of each arm end as four more OPTIONAL slots, and the app's **Arm ends from** control (Own / Right / Left, per race,
in the Hands box) picks without a rebuild:

| Slot | What it is | Worn on |
| --- | --- | --- |
| `forearm_gen_fromr.l` / `hand_gen_fromr.l` | the RIGHT arm's `forearm_gen.r` / `hand_gen.r`, reflected | the left arm (Arm ends from: Right) |
| `forearm_gen_froml.r` / `hand_gen_froml.r` | the LEFT arm's `forearm_gen.l` / `hand_gen.l`, reflected | the right arm (Arm ends from: Left) |

Each is the same cut as its source on the module reflected across the game body's sagittal plane (`gd.mirror_mesh` on `fit_lab.mirror_plane`:
the mirror step of the outfit shoes and the armour boots), with the source's garment faces and the game parts of the side it is worn on, so
its seams are snapped onto that side's own elbow / wrist rings like any arm end. `mirrored_from_right: true` / `mirrored_from_left: true` and
`mirror_of` in the slot JSON; build.json `metrics.mirrored_from_right` lists the `_fromr.l` slots with the left shoes, `metrics.mirrored_from_left`
the `_froml.r` ones. Each on its own, no pair rule; a source without faces has no reflection either. Only for unmirrored units on a body with
whole arms (a mirrored unit has its Mirror hand join). The app (`catalog.hand_pieces`): with Right the left arm's own pieces are the `_fromr.l`
slots, with Left the right arm's are the `_froml.r` slots; the choice only matters while own arm ends are shown (Game hands at the wrist: the
forearms; Game hands off: forearms and hands). Agents never set it on the user's behalf.

**The default join** (`hand_evidence` -> `pick_hands`, build.json `metrics.hands = {active, join, reason, evidence, pieces}`; the app's Join Auto shows
it, `reason` is its tooltip): **Elbow** when BOTH generated forearms are at least `HAND_ELBOW_SKIN` (75 %) bare skin (short sleeves: the game forearm
replaces a bare one whole), else **Wrist** (sleeves, cuffs and bands on the forearm stay). `evidence` per side: the forearm's skin share, five slices
from the elbow to the wrist (`{skin, roles}`), the hand's garment share. `pieces` = what was built (`built` or the skip reason).

**Mirrored units** keep their own hand join (`hand_layers` / `join_hands`, "Mirrored outfits" below): no arm-end slots, the outfit layers keep their
welded hands, `metrics.hands = {active: false, reason}`; the app shows no Hands box for them. `HAND_JOINS = False` builds every outfit as before
(its layers with their own arms and hands, no arm-end slots).

**Contract 3** (`build.CONTRACT`): `optional_slots('outfit', race)` adds `forearm_gen.r/.l` and `hand_gen.r/.l` on a body with both whole arms
(`build.body_arm_sides`); `required_slots('bare', race)` adds `hand.l/.r` where the body has hands. A contract-2 build (outfit layers with their
own hands, bare layers without `hand.*`) stays a valid publication; the app shows it as before ("rebuild for hand joins").

**Contract 4** (2026-12-10): `optional_slots('outfit', race)` adds the four mirrored arm ends on the same bodies (`build.ARM_END_MIRROR_SLOTS`,
no pair rule). A contract-3 build (no mirrored arm ends) stays a valid publication; the app then offers no Arm ends from control.

**Scratch builds** (2026-12-10, `--cpu`, into a temporary folder, the post-select source of the published LOD): african_tribal_outfit_05
human_male 0p2 (120 s): all eight arm-end slots built, 0 boundary edges in every layer, no warning; the two cuffs are a pair
(hand shares 47 % / 53 %, mean 49.5 %): both with `forearm_gen` (863 / 694 cm2 of yellow in `forearm_gen.r` / `.l`, none in the outfit layers or
`hand_gen`); the robe is divided on both sides (`body_sleeves_split` 1 / 1; 1,403 / 1,484 cm2 of sleeve in `forearm_gen.r` / `.l`).
colonial_warm_outfit_33_batavia_tutup_jas human_male 0p4c (published: `forearm_gen.r` 'no garment in this slot', `forearm_gen.l` 740 cm2 of
sleeve): now 719 / 740 cm2, the right one by the body-sleeve rule and the left one by the sleeve rule, all eight slots built, 0 boundary edges.
(Those two builds were made with the per-face division; the elbow border was then changed, next paragraph.)

**The elbow border of a divided sleeve** (user 2026-12-10; `ELBOW_CUT`, `elbow_planes`, `cut_at_plane`, `elbow_cut`; `ELBOW_SEAM`, `ElbowSeam`;
`load.arm_garment.elbow_cut`, slot notes `elbow_seam`). Measured before: every layer has its own Amount fill, so the vertices the outfit layer
and `forearm_gen` share where a sleeve is divided moved apart along the slider (22 mm at Amount 100 on african_tribal_05 human_male, 55 mm on
the published noble_outfit_01 orc_female build of the 2026-12-05 sleeve rule), and on colonial_warm_33 human_male 0p4c they were 8.5 mm apart
already at Amount 0. Three rules close it:
- **Cut on the elbow plane.** A divided sleeve (both rules above) is no longer divided per face by body part (a zigzag where the labels happen
  to change) but on the PLANE of the game body's elbow ring (the plane fitted to the `arm_stretch | forearm_stretch` border vertices, normal
  towards the hand): in the loaded module, before any layer is cut, the divided pieces' faces on that arm (by body part: upper arm, forearm,
  hand) that cross the plane are split there, the way `select_layer` splits skin at a seam (a vertex within `ELBOW_CUT_SNAP_MM` = 3 mm of the
  plane is put on it instead; every other face on a split edge is split at the same vertex, so the module stays welded). Beyond the plane ->
  `forearm_gen.<s>`, before it -> the outfit. Both layers so end on one straight border with the same vertices.
- **Nothing moves the border at Amount 0** (`build_layer(..., hold=)`). The 8.5 mm were the ring snap's follow rows (`ROW_FRACS`): in
  `forearm_gen` the little skin at the elbow is moved onto the ring and the neighbouring vertices follow by 50 % / 20 %, the sleeve's border
  among them; the outfit layer has no such skin there, so its copy stayed. Held vertices are never a seam vertex, never in a follow row, and
  fixed for the Amount-0 wall clearance.
- **One Amount move for the border in every layer.** The full `outfit` layer is built first and RECORDS its own move of every border vertex;
  `outfit_above_knee`, `outfit_above_ankle` and `forearm_gen.<s>` then TAKE that move on the same vertices (found by position), the difference
  to their own fill fading out over `ELBOW_SEAM_BLEND_MM` = 60 mm along the layer's garment (skin that does not move - rings, seam bands,
  caps - is never touched). Not pinned: the border moves by the outfit layer's fill (up to 21 / 53 / 44 mm on the three units below), so a
  tight sleeve inside the arm is still pushed out. The slider fold guard runs again afterwards; if it wants to change a border vertex, the
  border keeps the shared move (`guard_changed_border_mm`).
- **A mirrored forearm** (`forearm_gen_fromr.l` / `_froml.r`) has the OTHER arm's border, reflected: different vertices than the upper sleeve
  it is worn against, but on the same elbow plane (the game body is symmetric). Each of its border vertices is put on the nearest point of
  that sleeve's border LINE (its border edges), at most `ELBOW_MIRROR_SNAP_MM` = 40 mm, the offset fading out over the same 60 mm, and takes
  the recorded move interpolated along that border edge, so it stays ON the line at every Amount. Simplest robust choice: no vertex of the
  outfit layer has to change for a piece that may not be shown, and it does not depend on the two sleeves having the same vertex count. What
  it does not do: the upper sleeve's own border vertices are not on the mirrored piece's border edges (two polygons inscribed in the same
  outline), so slivers of at most the sagitta of an edge can remain between them, and where the two sleeves' sections differ the mirrored
  forearm is reshaped near the elbow by the snap distance.

Scratch builds 2026-12-10 (`--cpu`, temporary folder; check: the distance of every forearm border vertex to the outfit layer's sleeve border
line, and to its nearest garment vertex, at Amount 0 / 50 / 100; the same against `outfit`, `outfit_above_knee` and `outfit_above_ankle`):

| Unit | Border vertices r / l | Own `forearm_gen.r` / `.l`, Amount 0 / 50 / 100 | Mirrored `_froml.r` / `_fromr.l` to the line, 0 / 50 / 100 | Moved onto the line by (max, mean) |
| --- | --- | --- | --- | --- |
| african_tribal_05 human_male 0p2 | 23 / 29 | 0.00 mm, vertex to vertex | 0.00 mm | 20.9, 8.8 mm / 16.9, 7.0 mm |
| colonial_warm_33 human_male 0p4c | 11 / 12 | 0.00 mm | 0.00 mm | 5.0, 3.0 mm / 6.5, 3.2 mm |
| noble_outfit_01 orc_female 0p2 | 14 / 20 | 0.00 mm | 0.00 mm | 16.6, 6.3 mm / 20.5, 6.7 mm |

Every build: status ok, no warning, 0 boundary edges in every layer, every border vertex found in every layer; corrections of the own
forearms' border moves up to 19 / 33 / 55 mm (what the gap would have been). One mirrored piece (african `forearm_gen_froml.r`) had one face
the fold guard wanted to undo by changing a border vertex (18.6 mm): the border kept the shared move. `ELBOW_CUT = False` / `ELBOW_SEAM =
False` switch the rules off.

**Scratch builds** (2026-12-03, `--cpu`, the published LOD, both switches on against both off; renders before / after: the scratchpad's
`arms/renders/sheet_*.png`): peasant_outfit_09 (0p2) and ragged_outfit_17 (0p4) for gnome_female, human_female and orc_male: every build ok, no warning, 0 boundary edges in every layer, every arm end built. Default joins: peasant_09 wrist on all three (sleeves on the forearms), ragged_17 elbow on all three (bare forearms). Arm fit (area centres) peasant_09 gnome 110 / 60 -> 0 mm, ragged_17 gnome 48 / 41 -> 0, orc_male 12-30 -> 0.2. Ring vertices shared at Amount 0 and 100: ragged_17 gnome 5/5 on every elbow and wrist seam of the outfit, both forearm_gen and both hand_gen; ragged_17 orc 17/17 (elbow) and 11/11 (wrist); ragged_17 human_female outfit 10/10 at the elbows, hand_gen 8/8, forearm_gen 5/10 (its skin does not reach the elbow ring all round: the sleeve end), peasant_09 gnome forearm_gen.l 5/5 at Amount 0, 4/5 at Amount 100 (one wrist vertex of the generated forearm moves: only seen with own hands). Build time (s, both switches off -> on): peasant_09 gnome 51 -> 50, human_female 40 -> 34, orc_male 240 -> 168; ragged_17 gnome 44 -> 68 (the gnome outfit layer had no ring before; its new elbow seams try the body strip), human_female 60 -> 47, orc_male 185 -> 173. Armour (studded_leather_09 orc_female, gauntlets with both fitted pairs and the body armour): every GLB byte-identical to the published build.

**Known limits**: on the gnome (5 vertices per elbow / wrist ring, a coarse game forearm) the seam snap moves generated forearm skin by up to
~100 mm (humans 10-30 mm) and the generated forearm piece can crumple at the elbow; its default is the Elbow join where the forearms are bare (the
game forearm is shown) and its sleeves are garment (not snapped). The body strip of the new elbow seams costs a gnome outfit layer up to 2.5 x its
time (ragged_17 gnome: 44 s -> 68 s for the build; the layer had no ring at all before); human / orc builds cost the same or less (the outfit layers lose the forearms; the arm ends take under 1 s each).

## Limb centring of gloves and boots (default `shift` since 2026-12-02; `geodiv.centre_limb_pieces`, `CENTRE_MODE`)

Before the slots of a `right_gauntlet_boot` module are cut, every garment piece on the right forearm / shin is moved across the game limb so its
section centres (7 stations over the middle 60 % of the game limb, joint to joint) match the game limb's. `CENTRE_MODE` says how:

- `shift` (default since 2026-12-02, user): the piece is moved as a whole by the fitted offset at the middle station. Nothing is tilted or sheared
  (the shin lean below aside).
- `shear` (the default before): the offset was fitted as o0 + o1 s along the limb and applied per vertex, so the two ends of a limb moved opposite
  ways and the hand / foot took the offset of the clipped end (hide_04_scrap_fur_jerkin dwarf_female boot: knee end 18 mm back, ankle + foot
  19 mm forward, game heel bare and thigh through the front of the boot top; gnome_female glove: elbow end 40 mm back, hand 24 mm forward).
- `rigid`: one swing about the elbow / knee end (at most `CENTRE_RIGID_MAX_DEG`) + one move; `none`: not centred.

Survey of all 143 published gauntlet units, each built in all four modes (2026-12-01/02; median p90 of the game part outside the slot, a0, surface
samples, shear -> shift, units better / worse than shear by > 3 mm): foot 18.1 -> 15.2 mm (22 / 4), whole boot 29.0 -> 28.5 (17 / 8), shin
2.2 -> 2.0 (4 / 1), forearm -1.2 -> -0.9 (11 / 6), hand 7.8 -> 8.3 (13 / 16), whole glove 8.1 -> 8.4 (15 / 12). `rigid` was worse almost
everywhere (the swing carries the hand / foot on a long lever: hand 4 / 48, foot 6 / 43); `none` was best at the hands and feet (boots 31 / 7,
gloves 27 / 11) but left shins (31 worse) and forearms (15 worse) off the limb. The hands and feet themselves are fitted by the optional
hand / foot fits below (per race checkboxes in the Aligned tab).

**Shin lean (user 2026-12-05; `CENTRE_SHIN_LEAN`, `geodiv._shin_lean`; mode `shift`, the SHIN only, gloves are not leaned).** User, padded_06 orc_male:
"the whole top part of the boot is quite far back compared to where the leg is". `shift` moves the whole boot by the offset at the middle station, so
a boot generated leaning against the game shin fits at the ankle and its top stays off the leg (there: 9.5 degrees, the boot top ~35 mm behind the
knee, the knee through the front of the boot top). The boot is now bent at the ankle onto the shin:

- straight lines are fitted through the module's and the game shin's section centres (the 7 stations); R = the swing of the module line's direction
  onto the game line's, at most `CENTRE_LEAN_MAX_DEG` (15); Pm = the module line at the middle station;
- a vertex moves by `t + w (R - I)(x - Pm)` (t = the plain shift): w = 1 from the middle station up, the boot top above the knee included (that part
  ends up coaxial with the game shin), a smoothstep down to 0 at the last, ankle-side station, and 0 beyond it and on every vertex nearest the game
  foot. **The foot is exactly where the plain shift puts it** (same floats), so the 2026-12-02 survey and the foot fit's input stay as they were;
- guards (no lean, `shin.lean.reason` says which): fewer than `CENTRE_LEAN_MIN_STATIONS` (5) stations; the module line fits its centres worse than
  `CENTRE_LEAN_FIT_MM` (20 mm RMS: a flap or a wide cuff in the sections, an ankle boot; of the 150 published boots the real shafts are under 17 mm
  and the four wrong "leans" at 29-35 mm, chain_mail_05 dwarf_male's 43 degrees among them); a lean under `CENTRE_LEAN_MIN_DEG` (2); and **the bend
  must bring the leg further inside the boot**: the mean depth inside the game body of the vertices it moves must drop by `CENTRE_LEAN_MIN_GAIN_MM`
  (0.25 mm) against the plain shift. The last one matters most: the line through a leg's section centres is not its surface, and on the stubby dwarf
  legs (the calf bulges backwards) aligning the lines turned a well-fitting boot top BACK off the knee (hide_04_scrap_fur_jerkin dwarf_female: 15 degrees,
  mean depth 1.7 -> 6.8 mm, looked at in renders: clearly worse; the very case that made `shear` go), while on orc_male legs it is what was asked for.
- notes: `load.centred_on_game_limbs.shin.lean` = `{status, reason, deg, applied_deg, capped, stations, fit_rms_mm [module, game, offset],
  inside_mm [shift, lean], blend_stations, pivot, vertices {full, blend, foot}, top_moved_mm}`.

Survey of the 150 published armour boots (2026-12-05, `prep` + `centre_limb_pieces` only): median lean 2.5 degrees; 59 under 2 degrees, 4 bad fits, 87 at 2 degrees or more
with a straight shaft, of which 20 pass the gain guard and are bent (9 orc_male: padded_06 2.2 -> 1.3 mm, magic_plate_mail_15 1.3 -> 0.2,
magic_leather_03 0.5 -> 0.1; 6 dwarf_male: studded_leather_09 6.8 -> 5.5, magic_plate_mail_19 1.4 -> 0.2; 5 others) and 67 are not; every foot
vertex identical in all 150. Scratch builds: padded_06 orc_male (the user's case): bent 9.5 degrees, top moved 38.6 mm, foot and foot fit identical; padded_06 dwarf_male
(7.8 degrees) and hide_04 dwarf_female (15.5) not bent (no gain): geometry as before; chain_mail_05 dwarf_male (43 degrees) not bent (fit 29 mm).
The left boot is the mirror of the bent right one, and the foot-fitted pair is fitted after the bend (its notes were identical in all four).

## Glove hand fit (2026-12-01; `geodiv.fit_glove_hand`)

**What:** every `right_gauntlet_boot` build also makes a second glove pair, `lower_arm_handfit.r` / `lower_arm_handfit.l`, beside the normal
`lower_arm.r` / `.l`: the same game parts, seam rings, Amount morph and cutting, but cut from a copy of the module whose gloved **hand is turned about
the wrist onto the game hand**. The normal slots (and `lower_leg.*`) are built exactly as before from the unfitted module (compared 2026-12-01 on
breastplate_07 elf_female against the published build: identical vertices at both morph weights), so the variant can only be chosen, never forced.

**Why:** the alignment is pinned by the BARE left hand and the generator does not always pose the gloved right hand the same way. Example: breastplate_07
elf_female, the glove's fingers point straight while the game hand angles down towards the fingertips, 11 to 17 mm too high at the fingers (7.5 degrees):
the game hand pokes out under the glove at full Amount. The alignment cannot see it (the gloved hand has no bare skin to compare), and
`centre_limb_pieces` centres the forearm and lets the hand follow rigidly. The fit can go wrong on odd hand shapes, so it is an option, not a fix.

**Algorithm** (on a copy of the module after `centre_limb_pieces`; constants `HAND_FIT_*` in geodiv.py, switch `HAND_FIT = True`):
- J1 = elbow joint (forearm_stretch.r | arm_stretch.r), J2 = wrist joint (forearm_stretch.r | hand.r) by `_joint`; a = unit(J2 - J1); L = the game hand's
  reach beyond J2 along a.
- Area-weighted surface samples (fixed seeds: deterministic builds) of the game hand (6000) and of the module's garment faces with all vertices within
  1.6 L of J2 (20000). At 8 stations s = f L, f from 0.2 to 0.85, the samples in a slab (+-0.06 L) of both give a bounding-box centre; d = game centre -
  glove centre, without its component along a. A station with fewer than 10 samples on either side is skipped.
- At least 4 stations, else the fit is **skipped** (reason in the notes). Fit d(s) = s w by least squares (a line through the wrist); the hand is turned
  about J2 around a x w by atan |w|, at most 25 degrees (`capped` notes when it hit that). Module vertices turn with a smoothstep weight over the
  wrist (0 at 15 mm before J2, 1 at 15 mm past it) and not at all beyond 1.6 L from J2: the forearm sleeve, boots, legs and torso stay. The mm values
  scale with `_DENS['anat']` like `centre_limb_pieces`'.
- The right glove is built from the fitted copy, the left one from its mirror (`gd.mirror_mesh`, as the normal pair).

**Contract:** the pair is OPTIONAL (`build.optional_slots('right_gauntlet_boot', race)` = `lower_arm_handfit.r/.l`, contract 2, `CONTRACT` unchanged), as
a pair like the outfit's shoes: both or neither. A skipped fit, or either half failing, drops both (their files are removed) and adds a warning; the
build still publishes, and a contract-2 armour build without the pair stays valid. `lower_arm_handfit.l` is `mirrored_from_right` like the other left
slots. The names are NOT in `layers.slots()` (bare layers iterate it) and have no bare twin.

**Metrics:** `metrics.hand_fit` = `{status: 'ok' | 'skipped', reason?, angle_deg, capped, tip_offset_mm (|w| L: how far the fingertips moved),
centre_offset_mm_before / _after (mean station offset before / after the turn), stations}`.

**App:** the Aligned tab's per-race checkbox picks which pair is used (default ON since 2026-12-02 whenever the build has the pair; unticking saves an
explicit off); nothing in the builder looks at it.

## Boot foot fit (2026-12-01; `geodiv.fit_boot_foot`)

**What:** on a race whose game body has legs (the gnome has none: no pair, no warning) every `right_gauntlet_boot` build also makes a third boot
pair, `lower_leg_footfit.r` / `lower_leg_footfit.l`, beside the normal `lower_leg.r` / `.l`: the same game parts, seam rings, Amount morph and cutting,
but cut from a copy of the module whose **boot foot is moved, turned and scaled onto the game foot** about the ankle. It is built from its OWN shallow
copy of the centred module, independent of the glove hand fit's copy. The normal slots are built exactly as before from the unfitted module, so the
variant can only be chosen, never forced.

**Why:** the generator does not always put the boot's foot where the game foot is. Example: hide_04_scrap_fur_jerkin dwarf_female, the boot foot lies
outward and forward of the game foot and the game heel stays about 72 mm bare behind the boot (orc_male: the boot heel ~50 mm in front of the game
heel). The fit can go wrong on odd boots (see the limits below), so it is an option, not a fix.

**Algorithm** (on a copy after `centre_limb_pieces`; constants `FOOT_FIT_*` in geodiv.py, switch `FOOT_FIT = True`):
- Frame: A = the ankle joint (leg_stretch.r | foot.r) by `_joint`, K = the knee joint; up = Z; f = the main direction of the game foot on the ground plan,
  towards the toe (the end farther from A); l = up x f. The boot foot = the module's garment below the ankle's height within 1.6 foot reaches of A on
  the ground plan, on this leg's side (never past the plane half way between the feet).
- The move has a weight per vertex: 1 up to the ankle's height, smoothstep to 0 over 45% of the shin above it, 0 out of reach. It is: lengthen along f
  (about the boot foot's middle), turn about the vertical through A, shift along f / across l / up, then made taller (about the game sole) and wider
  (about the game foot's middle line). Caps: turn 20 degrees, across 40 mm, along 60 mm, up 30 mm, stretch 1.25, taller and wider 1.25; never
  shortened or made smaller.
- Up rule: the boot sole (0.5 percentile) is put 1 mm under the game sole (a floating boot is lowered; a sunk one may be lifted by 0 to the rule, each mm
  left sunk costs a little, because lifting a deep boot bares the game foot's lower edges).
- Start guess from slab centres across the foot (yaw, across), the boot's ends along it (stretch where the boot is shorter than the foot, along so the ends
  cover the heel and toe). Then a bounded compass search over (along, across, yaw, stretch, taller, wider, up), at most 150 evaluations, minimises
  J = mean outside distance (mm) of 600 game-foot samples (not the sole) + 0.5 x that of 250 lower-shin samples + small costs for the size of the move
  and for a heel / toe end short of the game's. The outside distance is the signed distance to the module's surface near the foot (`bf.Body.measure`).
- The fit is made only when J beats leaving the boot by 0.3 mm (else **skipped**, reason 'already fits: ...') and it moves something by 0.5 mm.
- The right boot is built from the fitted copy, the left one from its mirror (`gd.mirror_mesh`, as the normal pair).

**Contract:** the pair is OPTIONAL (`build.optional_slots('right_gauntlet_boot', race)` = the hand pair + `lower_leg_footfit.r/.l` where the race has
legs, contract 2, `CONTRACT` unchanged), both or neither. A skipped fit, or either half failing, drops both (files removed) and adds a warning; the
build still publishes. `lower_leg_footfit.l` is `mirrored_from_right`. The names are NOT in `layers.slots()` and have no bare twin.

**Metrics:** `metrics.foot_fit` = `{status: 'ok' | 'skipped', reason?, yaw_deg, across_mm, along_mm, up_mm, stretch, taller, wider, capped [names],
evals, start {..}, objective_mm {none, start, fit, as_is}, foot_out_pct / foot_out_mean_mm / shin_out_mean_mm {before, after}, heel_cover_mm /
toe_cover_mm {before, after}, boot_len_mm, foot_len_mm, moved_mm_max}`.

**Evaluation (2026-12-01, 130 boot units):** the share of the game foot (sole excluded) outside the boot went from a median 34% to 15%; the game heel
bare in 24 units before, 5 after; the foot better in 86 units, worse in 0.

**Known limits:** boots much shorter than the foot (the stretch is capped at 1.25); toes up to about 50 mm long; lifting a sunk boot can show the game
sole through open-bottomed boots. (A thigh poking through over the boot top: the Boot tops morph, below, since 2026-12-05.)

**App:** the Aligned tab's per-race **Fit boot feet** checkbox picks which pair is used (default ON since 2026-12-02 whenever the build has the pair);
nothing in the builder looks at it.

## The Amount fill (user 2026-12-02 "New for all"; `geodiv.coherent_fill`, `layers.FILL_MODE`)

The Amount slider's `fill` morph moves a layer from its generated shape (Amount 0) to one that clears the game body (Amount 100). Until 2026-12-02 it
was a per-vertex push (`geodiv.fill_grouped`: every garment vertex pushed out of its limb group's body on its own, after `inflate_to_body` for a
layer generated far too slim, then 12 rounds of the face push and the halving fold guards). That fails on the gnomes: a layer is ONE welded mesh
(its buttons, lapels and trims are not separate pieces), the generated gnome body is far slimmer than the game body, and the push moved the details
out while the guards held the panels under them back, so riders came off their panels, panels stayed inside and faces turned over.

**Design (`coherent_fill`):** ONE smooth displacement field that lives on the game body, not on the garment.

- **Field mesh:** the game body with every edge longer than `FILL_FIELD_EDGE_PCT` = 2 % of the height split (gnome 26 mm, human 36 mm), with a
  smoothed outward direction field. Scalar lift `f >= 0` per field vertex.
- **Projection:** each garment vertex is projected onto its limb group's part of the body (sleeves onto their arm, the rest onto the body without
  the arms; never the head, `FILL_NO_PROJECT`) and reads the field through a Gaussian kernel (`FILL_KERNEL_SIGMA_PCT` = 2 % of the height,
  weighted by the facing of the normals). It moves by `ramp x (kernel . f)` along the kernel's direction, smoothed over the garment's own edges at
  `FILL_DIR_SMOOTH_PCT` = 8 %. Everything over the same patch of body (a coat panel, the lapel on it, its buttons) moves by nearly the same vector
  and keeps its offset and layer order.
- **Solve:** `f` is the smallest smooth field that clears the garment. One constraint per garment vertex and per face sample (7 barycentric points of
  every garment face, `FILL_FACE_SAMPLES`: a big low-poly face pierced in its middle is lifted too, which replaces the face push), each
  `ramp-weighted reading >= margin - signed distance`. Solved as a quadratic with soft constraints (`min sigma^2 f'Lf + f'f + rho |violation|^2`,
  `FILL_QP_RHO` = 1000, active set + Jacobi-preconditioned CG) at `FILL_SIGMA_PCT` = 4 % of the height; slope capped at `FILL_SLOPE_CAP` = 0.5 (a deep
  narrow crease stays a little inside instead of making a spike); value capped at `FILL_FIELD_CAP` = 1.25 x the 99th percentile of the first needs +
  the margin. `FILL_PASSES` = 4 re-measure at the moved positions and raise the needs by the residual; a constraint that makes no progress
  (`FILL_STUCK_FRAC` = 0.7: the neck, an armpit) is dropped.
- **Pins:** the seam rings' vertices never move; the move ramps in over `shell_slots.RAMP_PCT` = 3 % of the height along the layer (smoothstep).
- **Riders:** small role pieces (< `RIDER_SHARE` = 2 % of the layer's garment area and <= `RIDER_MAX_CM2` = 400 cm2 x (H / 1.8 m)^2, with other
  garment within 3 % of the height) copy the move of the surface under them (`rider_sync`).
- **Guards:** `INFLATE_LAYERS` = False, `FACE_PUSH_ITERS` = 0. `average_fold_guard` (a turned garment face's corners take the mean move of their turned
  faces: nothing is pulled back alone) runs before every `fold_guard` (90 deg) and before `slider_fold_guard` (89 deg); the strict guards still run
  after it. The back-face fix runs last of all (next section).
- **No stuck vertices from the fold guards (2026-12-04; `PATCH_FOLD_GUARD`, `patch_fold_guard`):** the strict guards (`fold_guard`,
  `slider_fold_guard`) halved the corners of a face that still turned and, in their last round, set their move to 0; on the chain_mail_05
  gnome torso the halving cascaded from slivers and seam faces at the neck to the chest and left vertices at their Amount 0 place while their
  neighbours moved up to 10 cm (a dent the sliders did not move). Now `patch_fold_guard`: the corners of the turned faces + `PATCH_RINGS` rings
  take the harmonic interpolation of the move at the patch's border (`PATCH_SMOOTH` Jacobi rounds), kept only when fewer faces turn (a
  rejected round widens the patch, up to `PATCH_MAX_RINGS`); then a smooth bump scales the move around what still turns by 0.25 / 0.5 / 0.75
  (kept only when it helps); a fold still left is reported (notes `patch.left`), never zeroed away. Pinned (their move set back to none after
  the averaging guard): in `fold_guard` the vertices with no move before it (seam rings, garment the fill does not move), in the final
  `slider_fold_guard` the seam vertices (rings, seam band, ring caps) with no move; faces thinner than `PATCH_SLIVER_MM` = 0.2 mm are
  not checked (invisible; `patch.slivers` counts them). It acts before the final `D`, so the Shoulders split and the backing faces follow.
  `FILL_MODE = 'legacy'` and `PATCH_FOLD_GUARD = False` keep the halving guards. Traced and left as they are: `wall_clearance` (it only takes
  back its own inward step of a round, never the fill's move) and `keep_hidden` (garment out of the slot buried at Amount 0 keeps its place:
  the other, larger source of such vertices in outfits, but by design; smoothing its weight removed them and pushed buried faces out again).
- **Fallback:** `layers.FILL_MODE = 'legacy'` restores the whole old fill (`inflate_to_body` + `fill_grouped` + 12 face-push rounds, no averaging
  guards); `inflate_to_body`, `fill_grouped`, `face_push` and `shell_slots.fill` are kept for it.
- **Record** (slot JSON `notes.amount`): `fill_mode`; `fill` = `{passes, field_mm_max, constraint_points, field_vertices, riders, seconds,
  moved_mm_max, moved_mm_p90, vertices_moved}` (no string values: `amount_morph` reads a string as a failed group); `fold_guard.average`;
  `slider_fold_guard.average`.

**Evaluation** (2026-12-02, prototype `new_aguard_noguard` against the old fill, same code otherwise, CPU; 24 gnome outfit units, 10 outfits of the other
races, 5 armour units): gnome garment more than 10 mm inside at Amount 100: median 12.3 % -> 3.4 %; rider detachment p90 4.6 -> 2.4 mm (trench
gnome: rider faces more than 20 mm off their panel 12.3 % -> 0.5 %); faces turned more than 60 degrees: gnomes 129 -> 62, other outfits 202 -> 118,
armour 26 -> 4; build time gnomes 55 -> 27 s, outfits 146 -> 108 s. **Known:** larger moves at Amount 100 on the normal races (outfit p90 24 -> 54 mm);
armour pauldrons lift more at Amount 100; a few outliers (halfling_male edo_09: rider detachment; some gnome wall crossings).
**Cost:** the chain-mail orc body armour (6.6k vertices) builds in about 244 s against 112 s with the old fill. The fill itself is ~110-130 s of it:
the CG solves (~60 %) and the signed-distance measures of the constraint points (`body_fit.measure`, ~35 %); the kernel projection
(`_kernel_weights`, vectorised when it was landed) is 0.2 s (0.3 s as the prototype's per-point loop). Landed results equal the prototype's within
float32 precision on the trench gnome and the leather_14 halfling gauntlets; elsewhere within 0.2 mm (summation order, amplified by the iterative solve).

## Inside curve (user 2026-12-02; `layers.inside_curve`)

Every layer the builder writes (module slots, the shoe pairs and the hand / foot fitted variants; not the bare layers) records how much of its GARMENT
(faces whose role is not skin) lies inside the game body along the Amount slider. It feeds the app's automatic Amount and its worst-fit-first review
order (`tools/preview/v2/auto_amount.py`, DESIGN_PHASE3.md section K); the builder applies no rule itself.

- **Positions** exactly as the viewer shows them: `V(t) = V + t * (U1 - V)` (the GLB's base positions plus `t` times the `fill` delta) for
  `t = 0, 0.05, ..., 1` (`INSIDE_STEPS` = 21), measured in the build's own (Blender) frame against the body the layer was fitted to (`get_body`:
  the game body, subdivided for the gnome), with its exact signed distance (`bf.Body.measure`, negative inside).
- **Samples:** `INSIDE_SAMPLES` = 1500 points on the garment surface, area-weighted, uniform inside each triangle, seed 0 (the same mesh gives the
  same curve). About 0.3-1 s per slot on the CPU.
- **Record** (slot JSON `notes.inside`, build.json `metrics.inside[slot]`): `{depth_mm, curve, curves, p90_mm, garment_cm2, samples}`.
  `curves[str(D)]` = the share (0..1) of the samples more than `D` mm inside the body at each `t`, for `D` in `INSIDE_DEPTHS_MM` = 0, 2, 5, 10,
  15, 20, 30 (so the app's threshold depth can be retuned without a rebuild); `curve` = `curves[str(INSIDE_DEPTH_MM)]` (5 mm); `p90_mm[t]` = the
  90th percentile of how deep the garment that IS inside lies (0 when none is); `garment_cm2` = the garment area (the weight of the slot in a race's
  score). No garment: `null`.
- **Floors:** the curves rarely reach 0 at `t = 1`: slab inner walls, garment outside the slot that the morph keeps hidden inside the body
  (`keep_hidden`), the taper at the rings and, on the gnome, garment deep inside its blob body stay inside at every Amount. The app's rule therefore
  counts only the share above the curve's own minimum.
- A build without the record (before 2026-12-02) is still valid; the app shows the default Amount and "rebuild for auto" for it.

## Shoulder split (user 2026-12-03; `layers.SHOULDER_SPLIT_RACES`, `shoulder_split`)

User: "on the gnome the new expansion method expands the shoulders a lot more than I'd like. Can we make an alternative just for the gnomes - a separate
slider for the shoulders and neck region." For the races in `SHOULDER_SPLIT_RACES` (`gnome_female`) the slots in `SHOULDER_SPLIT_SLOTS` (the outfit
layers and the body armour's `torso`) keep the Amount fill exactly as before, but its final displacement `D` (base -> Amount 100, after every guard
and the back-face pass: what `fill` held) is written as two morph targets:

- `fill` = `(1 - w) D` (the app's Amount slider) and `fill_shoulders` = `w D` (the app's Shoulders slider, amount group `shoulders`). Amount `a`,
  Shoulders `b` show `base + a (1 - w) D + b w D`; `a = b` is the single-target shape (positions exactly; the NORMAL deltas are split by the face's
  mean `w`, so the shading matches too). Every other race and slot: one target `fill`, byte for byte as before (test_build checks a golden hash).
- **The region `w`** (0..1) is defined on the game body and carried to the layer through each vertex's closest body point (`shoulder_body_weights`,
  `shoulder_weights`). The gnome body has only `head.x, root.x, spine_01.x, arm_stretch / forearm_stretch / hand .l/.r` (no neck, no spine_02), so it
  is geometric: torso parts (stems root / spine / neck / shoulder) a smoothstep in height, 0 at the armpit - F/2 and 1 from the armpit + F/2 up
  (armpit = the lowest vertex of the border between an `arm_stretch` part and the torso: 618.5 mm on the gnome); `arm_stretch.l/.r` 1 up to the
  shoulder joint (the rig's `arm_stretch` head; without a rig the border's centre) and 0 at F along the bone; `head` / `neck` 1; forearm, hand,
  legs, feet 0. F = `SHOULDER_FALLOFF_H` x the body height (0.05: 65 mm on the gnome, about half her upper arm). The per-face values are averaged
  onto the body vertices and smoothed there (`SHOULDER_BODY_SMOOTH` rounds), interpolated at the closest point of every layer vertex, and smoothed
  again over the layer's vertex graph welded at 1 micrometre (`SHOULDER_LAYER_SMOOTH` rounds), so sleeves and collars get the weight of the body
  under them and there is no seam on the garment.
- **Fold safety** (`shoulder_fold_guard`): `a != b` can turn a face over where `w` changes across it. Every face is checked on a 5 x 5 grid of
  `(a, b)`; one that turns off the diagonal (the diagonal is the slider guard's) has its corners' `w` set to the mean of its turned faces, repeated
  (a face with a single `w` moves along `D` only and cannot turn). Reported in `shoulders.folds`: `faces_turning`, `extremes_before {a1_b0, a0_b1}`
  (before the guard), `left`, `left_extremes`, `final_extremes` (after the back-face pass, backing faces included), `on_diagonal`, `rounds`.
- **Backing faces** (back-face pass): a backing vertex takes the `w` of the vertex it backs (`fix_backfaces` returns `vsrc`), so both targets of a
  backing face are its original's shares (within ~2 x BACKING_MM).
- **Inside curves:** `metrics.inside[slot]` of a split slot is the REST's curve (garment weighted by `1 - w`, `inside_curve(weight=...)`: samples by
  area x the face's mean weight, each counted with its own interpolated weight over that mean) and `metrics.inside_shoulders[slot]` the region's
  (weighted by `w`), both measured along `a = b = t` (the single-slider positions, what the curve always measured). The region's share depends
  almost only on the Shoulders value where `w` is near 1; the blend zone counts half in each. `garment_cm2` is the weighted area, so the two add
  up to the slot's garment area.
- **Record:** slot JSON `notes.shoulders` / build.json `metrics.shoulders[slot]` = `{target, armpit_z_mm, armpit_from, falloff_mm, arm_axis_from,
  torso_parts, arm_parts, full_parts, folds, w_min, w_max, w_mean, garment_share (area-weighted mean w of the garment), vertices_full (w > 0.99),
  vertices_none (w < 0.01), vertices, max_step_per_cm (the largest w change per cm along an edge), move_mm {region_max, rest_max}, seconds}`; the
  scene npz files carry `gW` = w (`__a100` stays base + D). The app reads `metrics.shoulders[slot]` as "this layer has the Shoulders slider".

## Glove size (user 2026-12-05; `limb_morphs.py`, `GLOVE_MORPH`, `radial_slim`)

User: "one of the gloves is huge, the padded 06 on elf male ... ideally we could scale them down along the arm and hand bones axis only, because I don't
want them to be shorter, but I do want them to be closer to the arm". The gloves of a `right_gauntlet_boot` build (`lower_arm.l/.r` and the hand-fitted
`lower_arm_handfit.r/.l`) get one more morph target, **`glove_size`**, after `fill`: at weight 1 every glove vertex has moved straight towards the nearest
point of the arm's bone chain (the rig's `forearm.<s>` then `hand.<s>`, from `bases/<race>_rig.npz`; both ends of the chain go on as straight lines, so a
finger tip past the hand bone's tail and a cuff past the elbow still move ACROSS a bone, never along it: the glove gets slimmer, not shorter). 0 = as built.

1. **The stop of a vertex:** a sphere trace along its line (each step = the signed distance to the game body minus the clearance, so the line never
   crosses the body's offset surface) until it is `GLOVE_CLEAR_MM` (2.5 mm) off the game body, never more than `GLOVE_CAP` (95 %) of the way to the bone.
   Traced from the vertex's Amount 0 place AND from its Amount 100 place (the engine adds `fill` and `glove_size` linearly); the smaller move wins, so
   size 100 % with any Amount stays out of the arm. A vertex inside the body, or nearer than the clearance, at either end does not move.
2. **No stop of its own:** a vertex whose line reaches the cap without meeting the body (the end of a glove that is longer than the hand, a vertex
   nearly on the bone) takes its neighbours' share (a harmonic fill from the stopped vertices), so no wide disc is left at the finger end.
3. **Faces:** a low-poly glove (93 vertices on the example) cannot be skin tight: a face between corners that are all just off a round arm cuts through
   it. No face sample (centre, edge midpoints) that starts at least `GLOVE_FACE_FROM_MM` (5 mm) off the body may end nearer to it than `GLOVE_FACE_MM`
   (0.5 mm): the corners of the faces that cannot take their corners' own stops grow from 0 towards them in `GLOVE_FACE_STEPS` (12) steps, and a step
   that breaks the rule for a face is taken back for its corners. (A sample next to where the glove as built already cuts into the body is not
   guarded: that is the Amount's business, and guarding it froze every face around a poking hand.)
4. **Seam:** the share fades to 0 at the elbow ring (the ring vertices, the seam band, ring caps) over `GLOVE_TAPER_MM` (40 mm) ALONG THE LAYER, like
   the Amount's `RING_TAPER_MM`, so the glove's own skin stays on the ring and both sides of the elbow still meet; garment that only overlaps the
   seam (a cuff over the elbow, end-capped) is not connected to it and slims in full. End-cap fan centres stay.
5. **Smoothing:** the share (the fraction of the vertex's distance to the bone) is averaged over the welded vertex graph, `GLOVE_SMOOTH` (2) rounds,
   never above a vertex's own stop; what the smoothing breaks is scaled back (`GLOVE_FACE_ROUNDS`), and faces the move turns over take their corners'
   smallest share (one share over a face is a plain scaling across the bone).

`build.json` `metrics.glove_size[slot]` = `{vertices, stopped, free, pinned, faces_limiting, taper_vertices, face_guard {rounds, left}, folds {first,
left}, clear_mm, moved, move_mm_max, move_mm_mean, share_max, share_mean, min_clear_mm [at Amount 0, at Amount 100], seconds}`; its presence is what the
app reads as "this glove has the slider". A slot that should have the target and has none (no `forearm` / `hand` bone, nothing stopped by the body,
an error) is in `metrics.limb_morphs_skipped.glove_size[slot]` with the reason; the layer itself is never the worse for it.
**Example** (padded_06_tinker_quilted_coat elf_male, LOD 0.4, scratch build): the right glove's vertices could move 28 mm on average by their own
stops; the faces limit that to 17 mm on average (48 mm at most), i.e. about a quarter off the glove's radius, with the length and the hand end kept
(0.5 s per glove layer; renders at Glove size 0 / 50 / 100 with Amount 0 / 100 were checked).
**App:** the per-race **Slim gloves** slider of an armour set (amount group `glove_size`, 0 = as built, no automatic value); DESIGN_PHASE3.md S.
**Boots** have no size morph (`BOOT_SIZE` False): `limb_morphs.slot_morphs` is where one would be added (`radial_slim` with the chain `leg.<s>` +
`foot.<s>`), with its own target name and amount group.

## Boot tops (user 2026-12-05; `limb_morphs.py`, `BOOT_TOP_MORPH`, `boot_top_flare`)

User: "sometimes when the boots go up past the join point like the knees, there'll be poke throughs of the base mesh above the knee from the boots ...
some kind of expansion slider for just the parts that are above the join point ... a bit of a flare above the knee". The Amount push fades to nothing
at the rings, so a tall boot's shaft above the knee ring stayed where the generator put it. The boots of a `right_gauntlet_boot` build
(`lower_leg.l/.r`, `lower_leg_footfit.r/.l`) and an outfit's knee-join shoes (`lower_leg.r/.l` of an `outfit` build: `BOOT_TOP_OUTFITS`, on since
the user's "turn it on for outfits too") get the morph target **`boot_top`**:

- the vertices from `BOOT_BELOW_MM` (60 mm) under the knee ring upwards move (heights from the ring's centre along the thigh bone, the rig's
  `thigh.<s>`), straight away from the thigh bone's line: never along it, and nothing lower than that;
- each needs the smallest move that puts it `BOOT_CLEAR_MM` (4 mm) outside the game body, traced from its Amount 0 and its Amount 100 place (the
  larger wins), at most `BOOT_MAX_MM` (35 mm; a vertex that cannot get out by then does not move); a vertex more than `BOOT_DEEP_MM` (20 mm) inside
  the body is hidden lining, not a boot top, and stays (it came out through the far side of the thigh);
- the need is smoothed over the layer (`BOOT_SMOOTH` rounds, never below a vertex's own need), faces in the full zone whose samples are still less
  than `BOOT_FACE_MM` outside lift their corners, and the whole move is multiplied by a ramp along the leg, **all of it at the ring and everywhere
  above, smoothstep down to 0 at `BOOT_BELOW_MM` under the ring**, and by a seam taper: 0 at the pinned seam vertices (the layer's own skin on the
  ring, the seam band, ring caps), whole `BOOT_TAPER_MM` (30 mm) away along the layer, so a welded seam stays shut (garment that only overlaps the seam
  is not connected to it and moves in full). End-cap fan centres stay. A layer with no movable vertex above the ring has no target.

**Reach below the ring (user 2026-12-05, the same day):** "it is not controlling the ones at the front of the boot top which is where it's sticking
through ... It should be controlling everything above the knee slice point and then even some below that a little bit, maybe proportionally less."
Until then the ramp was 0 AT the ring and whole 25 mm above it (`BOOT_RAMP_MM`, gone), and nothing under the ring moved; the front of a boot top
sits at the ring (the knee), so it hardly moved. padded_06 orc_male before: 120 vertices, 21 above the ring, 18 candidates, 2 deep, 15 moved, some
at the `BOOT_MAX_MM` cap (the boot top stood 35 mm behind the leg: the shin lean, "Limb centring"), 16 % of the top still inside at weight 1. After
both changes: 32 candidates (14 under the ring), 0 deep, 0 unreachable, 30 moved (12 under the ring), largest move 25 mm, 0 % inside at weight 1.
`BOOT_DEEP_MM` and `BOOT_MAX_MM` were looked at and left alone: with the lean nothing on that boot is deep or out of reach any more.

The base thigh is what is cleared. Another set's body armour over the thigh is not looked at (its own Amount moves it out; the slider can simply be
turned up further). `metrics.boot_top[slot]` = `{vertices, above_ring, below_ring, candidates, deep, unreachable, taper_vertices, face_guard, clear_mm, below_mm,
taper_mm, moved, moved_below_ring, move_mm_max, move_mm_mean, inside_before, deepest_before_mm, min_clear_mm [Amount 0, Amount 100], folds, seconds, inside}`; `inside` is the inside
curve (`weight_curve`: the format of "Inside curve") of the garment faces wholly above the ring along the WEIGHT of the target, at Amount 0, which
gives the slider's automatic value. A boot with nothing above the ring to move has no target (`limb_morphs_skipped`).
**Examples** (scratch builds, the share of the shaft above the knee that is inside the thigh, as built -> weight 1): breastplate_07 dwarf_female
25 % -> 4 %, hide_04 dwarf_female 24 % -> 7 %, noble_outfit_01 elf_male (outfit) 56 % -> 11 %; what is left is the ramp next to the ring and lining.
With the reach below the ring (share more than 2 mm inside at weight 1, before -> after): padded_06 orc_male 16 % -> 0 %, hide_04 dwarf_female
6 % -> 0.2 % (76 vertices move, 40 of them under the ring), padded_06 dwarf_male 2.8 % -> 2.5 %, european_goth_outfit_32 elf_male (outfit) 6 % -> 0 %.
**App:** the per-race **Boot tops** slider (amount group `boot_tops`) for an armour race with legs and for an outfit race whose own knee-join shoes
are shown; DESIGN_PHASE3.md S.
**Twice the range (user 2026-12-06, "it needs more range ... twice as much of an effect at a hundred percent"):** the morph itself is unchanged (no
rebuild); the app drives it with gain 2: slider value v = morph weight `v / 100 * 2` (100 = weight 2, 50 = the old 100; `MORPH_GAIN`). The
curves above are still along weight 0..1, so the automatic value is the rule's weight divided by 2 (at most 50).

## Knee size (user 2026-12-05; `limb_morphs.py`, `KNEE_MORPH`, `knee_cop_faces`, `knee_cop_scale`)

User: "for the separated armor, like the plate mail, for those ones, can we have a separate scale control for the knee bits? Because sometimes they
don't overlap the boots parts properly, like the knee bits on the body." Plate sets with knee cops (AGENTS.md "Plate sets with knee cops";
`"knee_cops": true`) are reduced with the base's knee band as the body part `knee_cop.l/.r`. The torso layer of such a `body_armor` build gets the
morph target **`knee_cop`**.

**How the cop sits in the layer** (looked at on magic_plate_mail_10 and plate_basic_05, 0p2): the layers are cut from the labelled LOD
(`reduced/lod_error_<lod>.glb`), not from the rigid pieces, so the cop is in the `torso` slot and is ONE surface with the thigh plate: the same
garment component (2,492 faces on magic_plate_mail_10 human_male), welded along the cop's top edge. It is its own colour piece (the blue `secondary`
of the prompt, about 130 faces a side), starts about 85 mm above the knee ring and hangs about 135 mm below it over the boot's slot (garment is kept
whole, never cut at a ring), with an open lower rim that the layer end-caps. `lay.part` does not carry `knee_cop.*` (the game body has no such part:
`load_shell` maps it to the nearest game part), so `load_shell` now keeps the raw label as `m.knee_cop` (1 / 2 per face = `knee_cop.r` / `.l`).

- **Which faces** (`knee_cop_faces`, on the module after the leg centring): per side the colour role with the most area among the garment faces of
  the band, and the connected piece of that role the band's faces belong to (it runs a little past the band at both ends), no further from the knee
  joint than `KNEE_REACH` (1.6) x the band's own reach (a set whose cop was painted the thigh's colour then gets the knee region, not the whole
  thigh). The finished layer's faces are matched to the module's by their centres (`KNEE_MATCH_MM` 10; the cut moves a few vertices by
  millimetres); the end-cap fan that closes the cop's lower rim goes with the cop, backing faces follow their vertices.
- **The move** (`knee_cop_scale`): at weight 1 every cop vertex is `KNEE_SCALE` (1.4) x as far from the knee joint (the tail of the rig's
  `thigh.<s>`), the same in every direction: wider all round and longer over the boot top, which is what closes the overlap (a plain widening
  left the boot top showing under a short cop). The scale fades in from the vertices the cop shares with anything else (the thigh plate, skin,
  seam vertices) over one taper length along the cop: `KNEE_TAPER_MM` (40) or 1.5 x the border's own full move, whichever is more (so the part
  that grows cannot run over the part that stays), at most `KNEE_TAPER` (0.5) of the cop's length. A cop that shares no vertex would be scaled
  whole. Nothing else moves (`others_moved` is recorded and is 0): no skin, no other garment. A face the move would turn over (checked at Amount 0
  and 100, at half and full weight) takes its corners' smallest share.
- **With the Amount:** the targets add up (the engine adds morph deltas), so at Amount 100 the cop is the pushed-out cop plus the same scale
  move; the fold check covers both ends. 0 = as built. No automatic value.
- `metrics.knee_cop.torso` = `{scale, sides: {r|l: {faces, end_cap_faces, vertices, shared_vertices, welded, taper_mm, full_vertices, moved,
  move_mm_max, folds}}, others_moved, moved, module_faces}`; a module whose cop cannot be found has `limb_morphs_skipped.knee_cop`.
- A set without the `knee_cop` label (every non-plate set, plate sets without knee cops), the gnome (no knee section) and every other module have
  no target; their layers are what they were. Switch: `limb_morphs.KNEE_SIZE`.

**Examples** (scratch builds): magic_plate_mail_10 human_male 64 + 61 vertices moved, at most 65 mm, taper 94 / 86 mm, no folds; halfling_female
67 + 66, at most 70 mm; plate_basic_05 dwarf_male 116 + 117, at most 107 mm (1 and 3 faces held back by the fold rule). On the halfling the
boot top that stands out behind the cop at 0 is inside it at 100.
**App:** the per-race **Knee size** slider under Body (amount group `knee_size`); DESIGN_PHASE3.md T.

## Yaw fix (user 2026-12-06; `layers.YAW_FIX`, `yaw_fix`, `yaw_estimate`)

User, padded_06 gnome_female body armour: the left shoulder is misaligned, the right fine. The garment was YAWED about 7 degrees about the vertical
axis against the game body while the generated views are symmetric (torso layer, z 0.7-0.85: the right side about 90 mm further back than the left
at one level, the game body 13 mm on both). Cause: the alignment's stage 1 (similarity ICP, `fit/align.json` `stage1.rotvec_deg`) is driven by the
few bare patches of the module (a round gnome head, the hands) and over-rotates (z +3.4 degrees there). Survey of the 484 published body armour /
outfit builds (mirror distance of the layer's vertices over the upper 70 % of its height, rotated by theta about z; mean nearest-neighbour distance
between the mesh and its reflection x -> -x): correlation -0.66 between stage 1's yaw and the residual yaw; with a stage 1 yaw of about 3 degrees or
more the garment ends up yawed 3-12 degrees (breastplate_07 77590726e534 gnome -12, padded_06 gnome -7, studded_leather_09 967779b017aa gnome -7,
ragged_outfit_42 ade29213e53c gnome outfit -6); the padded_06 torso scored 37.4 mm at 0 and 23.8 mm at -7 degrees.

`prep(mod, body, race, gd, lod, module)` therefore calls `yaw_fix` for `body_armor` and `outfit` modules (never `right_gauntlet_boot`; `module` is not
passed by other callers, which see the mesh as before), right after the loader and the body's own part fixes and before the position-based part and
skin relabels, so everything downstream (the outfit arm fit, the Mirror, the cutting, the shoes and hand evidence) sees the corrected mesh:

- the estimate (`yaw_estimate`): `YAW_FIX_SAMPLES` (4000) area-weighted surface samples (seed 0) of the module's GARMENT faces (role other than skin;
  the whole mesh when the garment is under `YAW_FIX_MIN_GARMENT` = 5 % of the area), the upper 70 % of the module's height (`YAW_FIX_UPPER`).
  For a turn theta about the vertical line through (the game body's sagittal plane `fit_lab.mirror_plane`, the samples' mean y) the score is the mean
  distance from the samples' reflection about x = plane + dx to the samples; theta is searched 1 degree over +-`YAW_FIX_MAX_DEG` (15), then 0.1 degree
  over +-1 degree, with a small plane offset dx (+-12 mm, estimate only, never applied). Deterministic, about 1 s;
- applied (all of `m.V`, the whole module, as `(V - pivot) @ Rz(theta).T + pivot`; nothing else of the mesh changes, `m.pre` is the model's own space and
  is not touched) only when `abs(theta) >= YAW_FIX_MIN_DEG` (2.0) AND the score drops by at least `YAW_FIX_MIN_GAIN` (15 %). Otherwise the mesh is
  untouched (byte-identical layers to a build without the fix);
- record: `build.json` `metrics.yaw_fix` (and `load.yaw_fix`) = `{applied, theta_deg, score_before_mm, score_after_mm, gain, dx_mm, samples, read
  ('garment' | 'all'), plane_x, reason}`; `theta_deg` is the turn applied, negative = clockwise seen from above. `YAW_FIX = False` is the old behaviour.

Why the GARMENT and not the whole mesh (the first idea): the module's bare base parts are aligned onto the game body already and are symmetric, so on
the whole mesh they hide the garment's yaw (padded_06: whole mesh -3 degrees at a 7 % gain, garment -8 degrees at 34 %; the whole mesh under-reads
the survey's yaw in nearly every case, e.g. breastplate_07 gnome -4 against -12).

Scratch builds (CPU, 2026-12-06): padded_06 gnome_female body_armor 0p4: -7.8 degrees, mirror score of the torso layer 37.4 -> 22.4 mm (best residual
yaw -7 -> 0; the garment is now round about the neck in the top view and both shoulders sit symmetrically), wall crossings 41 -> 29, back faces 14 -> 7,
no warnings; breastplate_07 gnome -12.5 (34.97 -> 19.35 mm), studded_leather_09 gnome -6.6, ragged_outfit_42 gnome outfit -7.2 (the arm ends'
inside share, forearm_gen.r 0.40 -> 0.26, moved the most); controls with no yaw (chain_mail_05 human_male torso, african_ceremonial_outfit_05
elf_female outfit) are not applied (0.0 / -0.3 degrees) and their slots are byte-identical to a build with `YAW_FIX = False` (the first is byte-identical to its
published build too).

Survey of the published body armour / outfit units with the build's own code (`prep`, no builds): 32 of 484 would be turned (21 body armour, 11
outfits; gnome_female 8, dwarf_male 4, orc_male 4, human_female 4, elf_female 4, dwarf_female 3, orc_female 2, elf_male 2, halfling_female 1), median
3.7 degrees, 6 of 5 degrees or more (breastplate_07 gnome -12.5, padded_06 gnome -7.8, ragged_outfit_42 gnome -7.2, studded_leather_09 gnome -6.6,
wizard_robes_03 gnome outfit -5.7, plate_basic_05 gnome -5.2); 47 more turn 2 degrees or more but gain under 15 % and are left. The
rest are not changed, so the builds of every other unit and every gauntlet / bare build only need a re-stamp (`restamp_baselines/2026-12-06_yaw_fix.json`;
the kinds `right_gauntlet_boot,bare`, and body armour / outfit units not on the survey's list).

## Hems next to a seam (2026-12-05; `layers.HEM_SPLIT`, `select_layer`)

User report: armour sets (scale_mail_15 halfling_female and others) showed a see-through gap all round the knee, between the body armour's hem
and the boot top. `select_layer` counts a vertex within `SEAM_SNAP_MM` (25 mm) of a seam as ON it (it is moved onto the ring instead of cutting
its faces). A hem, boot top or cuff that ends that close to the ring made its own vertices count as on the seam, so every skin face hanging from it
across the ring had only on-seam and outside corners and was dropped whole; garment edges are never moved onto a ring, so the layer ended at the
hem with an end cap and the neighbour's layer did the same on its side. Now a vertex of the garment THE LAYER KEEPS that lies on the slot's side
of the seam is never on it: those skin faces have a corner inside and are split at the ring like any other, and the new vertices are snapped onto
the ring's. Skin that ends at garment another layer takes (an open edge there) is still moved onto the ring as before.

Scratch builds with the rule off / on (the same code otherwise; see-through area round the knee ring from 4 sides, the worse of Amount 0 / 100,
and the ring edges joined): scale_mail_15 halfling_female 35.0 -> 2.5 cm2 (torso knee rings 0/9 and 4/9 -> 9/9, boots 1/9 -> 9/9),
magic_leather_08 halfling_female 32.4 -> 3.3 (boots 1/9 -> 9/9), studded_leather_09 orc_female 26.4 -> 5.3 (boots 6/18 -> 18/18), padded_06
human_female 13.3 -> 2.4 and orc_female 13.3 -> 4.6, breastplate_07 elf_female 3.2 -> 1.6 (and its elbows 13.6 -> 0.1 cm2, gloves 6/11 -> 11/11).
Not changed by it (another cause: the garment itself crosses the ring, there is no skin to join): magic_leather_03 orc_male boots (0/16),
magic_chain_mail_03 dwarf_female boots (2/21 -> 5/21), the knee-cop plate sets' knees (see "Knee size"). Six outfits (knee / ankle shoes, arm
ends) were built both ways too: over all 17 units (164 slots) no ring lost a joined edge and 86 rings gained some (all six outfits among them).
Cost: the narrow skin strips between a hem and the ring are snapped sideways onto the ring's vertices, and a few of their triangles turn over
(1 to 6 more `faces_folded` in 16 of the 164 slots, fewer in 5; specks of a few mm2 in the renders); no new open, duplicate or non-manifold
edges in any slot; one outfit's ankle shoe pair (african_ceremonial_outfit_23 halfling_male `foot.l/.r`) gained 5 faces each that turn over
along the Amount slider, 4 of them left by the fold guard. A mirrored outfit with the Wrist hand join (sahel_indigo_farmer elf_male, a
wide cuff over a very small generated hand) closes its cuffs with the new strips instead of two end caps, but the strips come out turned over
there (back faces of about 1 cm2 at each wrist where the caps were; outfit wrist rings 1/8 -> 0/8 open edges, +2 edges with three faces).
`layers.HEM_SPLIT = False` is the old behaviour.

## Re-stamping after a code change (`restamp.py`, user 2026-12-05)

Every file of `CODE_DEPS` is in every build's fingerprint, so an edit to one of them makes every published build stale, also the kinds it does not
touch. `restamp.py` gives those builds the fingerprint of the code as it is, after proving on a sample that the code still builds them as published:

    python tools/layers/restamp.py snapshot <baseline.json> [--note TEXT]      BEFORE editing: record the hashes of CODE_DEPS
    python tools/layers/restamp.py run <baseline.json> --kinds body_armor,bare [--sample 3] [--scratch DIR] [--report FILE] [--apply]
                                       [--tol METRES] [--only FILE]

`run` is a dry run unless `--apply`. Per kind of `--kinds` it rebuilds `--sample` builds that were current under the baseline code (different races
first) into a scratch folder with the code as it is and compares every slot with the published one (GLB bytes, else positions / every morph target /
materials within 1e-6) and the metrics (timings aside). Only when every sample matches are that kind's builds whose recorded fingerprint is exactly
the BASELINE code's fingerprint re-stamped: `fingerprint` in `build.json` and in the pointer becomes the new one, both get an audit entry in
`restamped` (`{from, to, time, baseline, note, verified}`), under the publish lock. The build id (it keeps the old fingerprint's 12 digits), the slot
files and their digests do not change, so approvals and `ready.json` stay valid; a build that was stale before, or built in between, is left alone.
Kinds not named are only counted (they are stale and the app rebuilds them). The 2026-12-05 change (`limb_morphs.py`) touches gauntlet and outfit
builds only; its baseline is `tools/layers/restamp_baselines/2026-12-05_limb_morphs.json` and the kinds to re-stamp are `body_armor,bare`. The shin lean and the
Boot tops reach of the same day (geodiv.py, limb_morphs.py) have `restamp_baselines/2026-12-05_boot_lean.json`, the same two kinds.
**A kind may only be named when the change provably cannot reach it; the sample is the check, not the argument.**

`--tol METRES` (default 1e-6, a micron; the layer GLBs are in metres) is the limit of the sample comparison (positions, every morph target, colours,
the metrics' floats); builds that came from another platform (the Colab Linux runtimes) differ from this PC's by float noise of a few 1e-6, so
`--tol 1e-5` is the way to prove them the same. It is recorded in the report (`tol`) and in each audit entry's `verified.tol`; a sample that
differs by more than the tolerance still blocks the kind. `--only FILE` (text file, one module dir or `.../layers/current_<lod>.json` pointer path per
line, repo-relative or absolute, `#` lines ignored) limits both the sample and the re-stamp of the named kinds to the builds of those modules, for a
kind where only some builds can be unaffected (outfits after a change to `arm_garment`); the other `old` builds are only counted (`not_listed`) and
the file name and entry count go into the report (`only`) and the audit entries (`verified.only`).
Use of 2026-12-05 (baseline `restamp_baselines/2026-12-05_sleeve_split.json`, the `arm_garment` sleeve split in `layers.py`): `body_armor,bare` by
kind, the gauntlet / boot builds with `--tol 1e-5`, and the outfits with `--only` the list of the survey's 'same' + 'mirrored' builds (the 50 builds whose
arm garment really changes stay stale and are rebuilt by the app).

## Back faces (user 2026-12-02; `backfaces.py`, `layers.BACKFACE_FIX`)

The app's viewer paints back-facing pixels red; a game engine culls back faces, so there they are holes. User: "create a double-sided mesh, a
duplicate with the normal flipped, so they don't show up as invisible in the game engine", detected algorithmically. The survey of every layer
built on 2026-12-02 (407 race units, 953 layers, each composed with the game body, `visibility.py` from 42 directions): back-seen faces in 324 /
392 / 559 layers at Amount 0 / 50 / 100; 1364 / 2086 / 5039 back-seen faces; median 4 per affected layer, p90 14, max 163. Three kinds:

1. **Openings** (most): consistently wound faces seen from inside through sleeve ends, hems and collars; Amount 100 opens more gaps.
2. **Single faces wound against their neighbours** (about 3-5 % of the red pixels: a welded edge used twice in the same direction).
3. **Whole pieces inside out** (colonial_warm_outfit_20 elf_male: a separate closed 244-face piece, the left foot, seen only from behind).

`backfaces.fix_backfaces(lay, U1, body)` is the LAST step of every module layer (`module_layers.one`, after the slot geometry, the Amount morph,
the caps, the hands join and the inside curve; not the bare layers, the game body's own closed faces), in this order:

- **Kind 2:** positions welded at 1 um; every piece of faces joined by two-face edges is oriented consistently (a BFS over the edge graph) and
  its smaller side by area is flipped. A piece that cannot be oriented (a conflict) only gets the local rule (a face flips when most of its
  two-face edges disagree, repeated).
- **Visibility:** an orthographic z-buffer from the 42 `visibility.view_dirs()` at Amount 0, 50 and 100 (`V + t * fill delta`), pixel 5 mm
  (`VIS_PX`), the layer composed with the game body as occluder (its back-facing faces dropped: the body is closed), each image cropped to the
  layer. A scanline rasteriser in `backfaces.zbuffer_ids` (the same pixels as `visibility.zbuffer`, about 7x faster on the CPU);
  `visibility.zbuffer` on the GPU when `BODY_FIT_GPU` is on. The z-buffer does not depend on the winding: it runs once per Amount and a face
  turned later just swaps its front / back counts.
- **Kind 3:** pieces joined by any shared edge. A closed piece (every edge two agreeing faces) with a negative signed volume is turned over,
  unless it is seen far more from the front; an open piece is turned over when its back shows more than `FLIP_RATIO` = 3 x its front and in
  at least `FLIP_MIN_PX` = 50 pixels.
- **Kind 1, backing faces:** a face whose back still shows in at least `BACK_MIN_PX` = 2 pixels at one of the Amounts, plus its edge neighbours
  with any back pixel (`BACK_RING` = 1), gets a BACKING face: the same triangle with reversed winding, `BACKING_MM` = 0.5 mm behind it, at
  Amount 0 and at Amount 100 separately (so its `fill` delta is its original's within about 1 mm). The backing vertices are shared and offset
  along the backed faces' mean normal; a corner where that normal is more than 60 degrees off the face's own normal (a fold, a cap fan) gets a
  private vertex offset along the face normal, so every backing face lies behind its original. Same role and part, provenance `backing`
  (material `role:backing`, e.g. `primary:backing`, `skin:backing`), appended after every original face (the scene arrays' `gProv` says
  `backing`). From outside the original is nearer and from inside the backing: no z-fighting in the double-sided viewer, and a back-face-culling
  engine draws the original from outside and the backing from inside.

Consumers: the viewer colours by the material name's role (`skin:backing` is skin), the inside curve is measured before the fix (backing faces
are not garment there), `boundary_edges` counts the original faces only, `layers.wall_sides` and `checks/double_layer_scan_layers.py` ignore
backing faces.

**Record** (slot JSON `notes.backfaces`, build.json `metrics.backfaces[slot]`): `components_flipped`, `component_faces_flipped` (with
`components`: faces, closed, front / back pixels, volume), `faces_flipped`, `orient_conflicts`, `backing_faces`, `backing_private_corners`,
`back_px_before {0, 50, 100}` (the input winding), `back_px_after` (the back pixels of the faces left without a backing: an estimate; the
backing's own 0.5 mm rims are not counted; `MEASURE_AFTER` = True renders the result again into `back_px_after_measured`), `seconds`. An
exception keeps the layer as it was, with `{'error'}` and a warning.

**Validation** (2026-12-02, 19 units of `survey.csv`: the worst ones and ordinary ones, every module kind, gloves, boots, both shoe joins, the
hand- and foot-fitted pairs, one mirrored outfit; each built with and without the fix from the same code, measured with the survey's method at
4 mm): back pixels of the survey's slot sets 54956 / 57609 / 97386 -> 481 / 989 / 1996 at Amount 0 / 50 / 100 (-98 %); the other slots 41491 /
45020 / 68916 -> 495 / 771 / 1705. Faces +1 % (803 backing faces on 50954). The inside-out foot of colonial_warm_outfit_20 elf_male: 52650 -> 25.
What is left is mostly the backings' own 0.5 mm rims at grazing angles (a few pixels per opening at 4-5 mm per pixel; a few units gained a
handful at Amount 0 for openings that only show at Amount 100). On the CPU: median 0.27 s per slot (0.06-2.5 s, 94 slots), 0.6-4.4 s per build (median 2.2 s; the builds took 20-260 s).

## Mirrored outfits (user decisions 2026-11-29; `outfit_mirror.py`)

The 3D tab's per-unit **Mirror** control (None / Left / Right, `outfit` units only; default None = nothing changes: same fingerprint, same call
into the layer code, same build id). With Left / Right the outfit layers are built from the anatomical-left / right half of the generated mesh
plus its reflection; **the shoes always come from the right** (the concepts keep the anatomical-left foot bare as an anchor) and, with Left,
the **hand join** (Mirrored / Wrist / Elbow, below) says where the right hand piece is stitched in. `outfit_mirror.py`'s module doc is the full
contract; in short:

- **Where**: once, in `layers.module_layers(..., mirror={'side', 'snap'})` -> `layers.mirror_module`, on the loaded module, i.e. on the build
  source and so AFTER the label edits (the edited shadow module when the user painted). Nothing post_select makes (wearable, split, align, fit) is
  mirrored. `outfit`, `outfit_above_knee` and `outfit_above_ankle` are cut from the mirrored mesh (with their own `join_garment` on it); the shoe
  slots `lower_leg.r/.l` / `foot.r/.l` are still cut from the UNMIRRORED module's right leg and mirrored to the left, exactly as without the
  choice. The full `outfit` layer of a body with legs (not shown by any page) keeps the chosen side's feet. The hands are cut the same way
  (below; Wrist / Elbow only) and welded into each of the three outfit layers: no new slots, the build contract and every consumer are unchanged.
- **The cut** is made in the model's own space (the GLB before the alignment field; `shell_slots.load_shell` keeps it as `Mesh.pre`) on the
  model's sagittal plane (`reduced/manifest.json` `mirror.plane_x_mesh`, else the ICP fit's x shift), so the 3D tab's editor
  (`tools/preview/web/mirror3d.js`, the same rules in JS; `tools/preview/v2/test_mirror3d.mjs` checks that both show the same source faces) and
  the build keep and split the same faces. **Centre snap** (`snap`, % of the model's height, 0 to 3, default 1.0): a vertex within that distance
  of the plane that is an end of an edge crossing the plane is moved onto the plane instead of the face being cut; a face left without a corner on
  the kept side is dropped; only a face that still crosses is split. 0 = a plain split. Only the ends of crossing edges move, so a surface that
  comes near the plane without crossing it (the inside of a thigh) is not welded to its reflection.
- **The seam**: the kept half is reflected across the game body's plane (`fit_lab.mirror_plane`, x0), winding flipped, `.l` / `.r` body parts
  swapped, roles kept; the vertices on the plane are shared by both halves (welded by construction). Where the aligned model plane is not
  exactly on x0 (measured: median 1 to 4 mm, up to 2 cm on a far hem) the seam is put on x0 and the difference fades out over 10 cm.
- **The hands = the HAND JOIN** (Left only; user 2026-11-29). History: "the left hand is stitched weirdly" (african tribal outfit 05 orc_male:
  the reflected right hand was grafted onto the left forearm at a wrist plane measured on the model, and generated arms are not symmetric: 166
  open edges, a 41 mm shift) -> joined like the shoes at the game body's wrist ring; then "I'm not sure why we're joining them at all" (try
  1: hands simply from the chosen half) -> "it does make sense because the left hand is white coloured for alignment ... I'd like to select wrist
  or elbow for the hand bits, some of them have complicated stuff going on at the cuffs, so I'd rather stitch them together at the elbow point,
  but it depends on the mesh" -> and a third option "on a lot of meshes it doesn't matter, they are the same". So each Left unit has a
  **hand join**: **Mirrored / Wrist / Elbow** (3D modal, beside the snap slider, shown with Left only; saved in `mirror_choice.json` `hand_join`,
  frozen by Approve, recorded in `ready.json`; spec `left:1.0` = **Wrist, the default** (so every earlier choice keeps its fingerprint and build
  id), `left:1.0:elbow`, `left:1.0:mirrored`). **Why Wrist stays the default** (the user's "keep Wrist for now"): it is what already ran and
  was checked on four units, and it keeps the white left hand anchor out of the final outfit.
  * **Wrist**: the game body has a `forearm_stretch.*` | `hand.*` part border, a wrist ring like the ankle ring. `layers.hand_layers` cuts the
    RIGHT hand from the unmirrored module at the game body's right wrist ring and moves its ring vertices onto the ring (the ordinary layer code:
    whole faces, body strip, end caps where garment crosses the seam; `skin_only`, a hand is usually bare), and the left hand is the same cut of
    the reflected module (`gd.mirror_mesh`). The outfit layers are built on their slot WITHOUT the hand parts, so they end at the same rings, and
    `layers.join_hands` welds both hands into each outfit layer on the ring's own vertices (garment mostly on a hand goes with the hand).
  * **Elbow**: the same with the right FOREARM + hand (`gd.lower_arm`, the armour gloves' slot) cut at the game body's elbow ring
    (`arm_stretch.*` | `forearm_stretch.*`, one ring per arm) and its mirror: the outfit layers then end at the elbow rings. For a cuff / sleeve
    that is complicated at the wrist: the right arm's whole forearm replaces the left one, so the stitch is on a plain stretch of the arm.
    Garment pieces mostly on the forearm + hand go with the pieces; a sleeve that is part of the body's garment crosses the elbow and is end-capped.
  * **Mirrored**: nothing special. The chosen half is kept with its own hand and forearm and reflected: no cut, no weld, no hand piece from the
    other side (a glove or bracelet only the right hand has does not appear with Left). Often the two arms are the same.
  * **Right** has no hand join: its hand and forearm are the kept half's already, so Right is the plain half + reflection with NO hand cut or
    weld (and no wrist seam at all; before 2026-11-29 it cut and welded the right hand at the ring, which only reproduced the same surface).
  For Wrist / Elbow, where both sides are joined all round the ring, their two ring caps are taken out and the skin runs through the ring as one
  surface (every ring edge two faces); where a sleeve covers the ring the outfit side has no skin at the ring: the sleeve is end-capped as before
  and the hand keeps its closed stump inside it. The pieces are NOT slots (nothing swaps them): Aligned, Mix, `ready.json` and the export keep
  reading one outfit layer. A body without both pieces as parts, or a module with nothing in the right piece's slot, keeps the chosen half's own
  hands (build warning `mirror: the hands were not cut at the <join> rings (...)`, `metrics.mirror.hands_problem`). A right hand whose skin does
  not reach the ring all round (a wristband or cuff on the right wrist: the skin starts 20 to 35 mm past it) is cut a second time with skin up
  to `HAND_REACH_MM` (60 mm) inside the piece counting as on the seam, and that cut is used for an outfit layer whose own skin ends on the ring
  all round (Left: a bare left forearm; without it the piece began past a band that is not there, a gap); under the band itself the piece stays
  as generated. halfling_male's hand is a separate closed piece of the body (no wrist ring): its hands are taken by body part and not welded.
  An unmirrored unit (None) is not touched: its hands stay part of the outfit. The editor shows the same by body part
  (`outfit_mirror.preview_faces`, `mirror3d.js`): with Left + Wrist the `hand.l` faces are not shown and the `hand.r` faces are, whole, in their
  place and reflected; Elbow does that with `forearm_stretch.*` too; Mirrored and Right show the kept half as it is; no ring snap and no
  stitching there (the preview shows holes; the layer build used by Aligned joins).
- **Recorded**: `build.json` `mirror` (the spec, `left:1.0` = Wrist, `left:1.0:elbow`, `left:1.0:mirrored`; absent = unmirrored) and `metrics.mirror` = {side, snap, hand_join (null for Right), notes: faces in / out,
  centre {snapped_vertices, split_edges, ...}, game {seam_vertices, seam_shift_mm_*}, seam_faces {thinnest_mm, thinner_than_1mm},
  open_edges}, hands: {<outfit layer>: [per hand {slot, faces, welded_vertices, hand_ring_joined, outfit_ring_caps, hand_ring_caps,
  caps_removed, ring_edges, ring_edges_two_faces, hand_end_caps}]}}. The v2 app expects a pointer's `mirror` to be the unit's saved choice (`builds.module_expect`): a build of another choice is not
  that unit's build (`other mirror`), it is not shown and the unit is built again.
- **The choice** is `<module>/mirror_choice.json` = {"mirror": "left" | "right", "snap": 1.0, "hand_join": "mirrored" | "wrist" | "elbow" (Left
  only), "updated"} (written by the app, `POST /api/v2/mirror`, which takes `hand_join` too; no file = None; no `hand_join` = wrist). `post_select.py module` reads it from the ORIGINAL module folder (strictly: an unreadable file fails the
  task) and passes `--mirror <side>:<snap>` to `build.py`; `build.fingerprint_module(module_dir, lod, mirror)` adds `mirror=<spec>` only when
  there is one.

Scratch builds 2026-11-29 (`--cpu`, three human outfit units at 0p2, None / Left / Right at snap 1.0; `metrics.mirror.notes`, the built layers
read back): every built layer has 0 open edges; 96 to 99.6 % of the vertices of the built `outfit*` layers have their reflection within 0.5 mm
(2 to 8 % unmirrored); the shoe layers are the same as unmirrored. A plain split (snap 0) left 36 to 86 faces thinner than 1 mm along the seam
per unit; snap 1.0 leaves 0 to 2 and moves 50 to 65 vertices onto the plane. One unit with wide sleeves (wizard robes, Left) kept 12 open edges
at the wrists after the old hand graft (superseded the same day, next paragraph). Build time, None -> Left / Right: 204 -> 248 / 228 s, 257 -> 359 / 259 s,
181 -> 200 / 197 s (+1 % to +40 %; the mirror step itself is under 0.1 s, the rest is the layer code on the new mesh; Left is the dearer one).
`metrics.wall_crossings_left` went from 12 to 26 and 8 to 25 on two Left builds (4 to 0 on the third): look at those in Aligned.

Scratch builds after the hand change (2026-11-29, `--cpu`, 0p2, Left and Right at snap 1.0: african tribal outfit 05 orc_male and the three units
above; `metrics.mirror.hands`): every built outfit layer has 0 open edges, no build warning, and every wrist-ring vertex of the game body is a
vertex of the layer (offset 0.0000 mm at Amount 0 and 100) wherever skin meets the ring. Bare wrists (wizard robes Left / Right, ceremony dress
Left, pongo keeper Left): both sides joined 6/6 or 8/8, the 12 / 16 ring-cap faces removed, every ring edge two faces, no end caps at the
wrists. Garment over the wrist (orc Left / Right: the sleeve cuff; ceremony dress Right: its right sleeve; pongo keeper Right: a wristband):
the hand is joined to the ring all round and keeps its ring cap inside the sleeve, the sleeve end has its end caps as before (7 to 16 end-cap
faces per wrist; 24 under the pongo band, where neither side has skin at the ring). The orc unit that reported 166 open edges and a 41 mm
shift: 0 open edges, hand ring 11/11. Build time 160 to 300 s per unit, as before.

Scratch builds for the hand join (2026-11-29, `--cpu`, 0p2, `--mirror left:1.0[:elbow|:mirrored]` / `right:1.0`; `metrics.mirror.hands`; every build:
status ok, no build warning, 0 open edges in every outfit layer): african tribal outfit 05 orc_male, Left wrist / elbow / mirrored and Right
158 / 159 / 171 / 189 s (the orc's long sleeve covers the wrist AND the elbow ring: the wrist cut is joined 11/11 as before with its cuff end
caps; the elbow piece is joined 0/17, the sleeve crosses the ring and is end-capped with the forearm's skin as a closed stump inside it, both
arms mirror images; mirrored and Right have no hand cut at all); wizard robes human_female, Left wrist 194 s (hand ring 8/8 bare, joined) and
elbow 147 s (a wide sleeve over the elbow: the sleeve runs through the ring on both arms, nothing open). Units with BARE skin at the elbow
(ceremony dress human_male 299 s, pongo keeper human_male 216 s, Left elbow): both pieces joined 6/6 on the game body's elbow ring, ring-vertex
offset 0.0000 mm at Amount 0 and 100, every ring edge two faces, the 12 stump caps per ring taken out. So the Elbow join welds where the skin
reaches the elbow ring and behaves like a sleeve (end caps, no weld) where garment covers it; which one it is depends on the mesh.

## API (`build.py`)

```python
import sys; sys.path.insert(0, 'tools/layers')
import build
r = build.build_module('models/<set>/<job>/<race>/<module>', '0p2')            # out_root = <module>/layers, gpu=True
r = build.build_module(module_dir, '0p2', out_root='D:/x/layers', gpu=False, force=True)
b = build.build_bare('human_male')                                             # out_root = tools/preview/cache/layers/human_male
# the v2 dispatcher ALWAYS passes the output folder (re-check R13): bare -> <project root>/tools/preview/cache/layers/<race>, module -> <module>/layers
```

Each returns the build record (the content of the LOD's pointer file) with `status`:

- `ok`: built now and published; `current`: a published build with the same fingerprint exists **and validates**, nothing was built (or an identical
  winner of a concurrent worker / an earlier interrupted publish was adopted); `failed`: `error`, `traceback`, `previous_build` (the LOD's published
  build, also on missing-input failures), `retryable: true` for `inputs changed during build`; `last_failure.json` written (see below), pointers and earlier
  builds untouched.
- `expect_source_sha256=<hex>` (`--expect-source-sha256`, what the v2 layer lane always passes: the digest the 3D approval pinned): the module's
  `reduced/lod_error_<lod>.glb` must still have that sha256, checked before anything is built and again under the publish lock; otherwise `failed`
  with `source changed: ...` (not retryable, nothing published, no `last_failure.json`).
- `force=True` (`--force`): skip the `current` short-circuit and the adoption; the build is made again under a fresh `-r<n>` id and the pointer moved to it
  (CPU / GPU comparisons: the GLBs are byte-identical, the record's `gpu` says which path ran).
- `ValueError` for a `lod` not in `0p4 / 0p2 / 0p1` or a module dir that does not exist (the CLI turns it into a JSON failure). A missing
  `reduced/lod_error_<lod>.glb`, `manifest.json`, `fit/align.json`, an unknown module name, a race that is not a single identifier or has no game body
  cache is a `failed` result. `build_bare` with an invalid race (anything but `[a-z][a-z0-9_]*` with `tools/preview/cache/bases/<race>.npz` and
  `<race>_rig.npz`) returns `failed` **before any filesystem write** (`out_root: null`, nothing created, so a caller-supplied `../x` cannot select a folder).
- Production runs **one build per process** (the layer lane starts a fresh process per task). Repeated in-process calls are safe too: before each build the
  game-body caches of the race (`body_fit._BODIES`, `geodiv._GAME_BODY`, `layers._LAYER_BODY`, `fit_lab._PLANES`) are dropped when the body cache files'
  (size, mtime) changed since the last build of that race in the process. `OMP_NUM_THREADS` etc. default to 1. `gpu=True` sets `BODY_FIT_GPU=1` before
  `body_fit` is imported; the record's `gpu` says whether the GPU path was really active (a GPU error switches `body_fit` to the CPU for the rest of the
  process and prints that to stderr, so `gpu` is false then).

## Post-select and label edits (2026-11-27)

The v2 layer lane does not call this CLI directly any more: it runs `tools/tripo_pipeline/post_select.py module <module_dir> --lod <lod> --out
<module_dir>/layers --expect-source-sha256 <pin>`, which does the deferred split / align / fit for that LOD and then runs `build.py module` on the
BUILD SOURCE: the module folder, or, when the user painted label edits for that LOD, the edited shadow module
`<imageto3d>/post_select/lod_<lod>/<set>/<job>/<race>/<module>` (same last four path parts, so identity and race are unchanged; its `lod_error_<lod>.glb`
carries the edited roles). The pointers stay in `<module_dir>/layers`. Nothing in this folder changed for it (code and fingerprints as before).
**Knife cuts (3D Paint, user 2026-12-04):** when the edits have cuts, the shadow's `lod_error_<lod>.glb` is the cut (effective) mesh of
`tools/tripo_pipeline/mesh_cuts.py` and its `_colors.npz` has `body_part_glb_order` expanded to those faces, so `shell_slots.load_shell` (and the
Mirror, `outfit_mirror.py`) read a mesh that already has the user's edges; nothing here changed for that either (README there, "Knife cuts").

## Building on Colab (2026-12-04)

With the app's Queue setting **Layer builds** = `colab` / `auto` the build step of a layers task runs on a Colab CPU runtime from a byte-exact
snapshot of this folder (+ the files of `CODE_DEPS` and the body caches), CPU path, and is verified and published here with this file's own
publish rules (`tools/pixal3d_colab_pipeline/layers_task.py`). Design, measurements and operation: **`COLAB.md`** in this folder. Two rules follow
for this code: a file the build imports must be in `CODE_DEPS` (the snapshot and the remote fingerprint rely on that closure, checked by
`test_build.test_fingerprint_dependency_closure`), and the build must stay a pure function of the fingerprinted files (it reads nothing else of
the module folder or the checkout: traced 2026-12-04 for all three module kinds).

## CLI

```
python tools/layers/build.py module <module_dir> --lod 0p2 [--out DIR] [--cpu] [--force] [--expect-source-sha256 HEX] [--mirror none|left[:snap]|right[:snap]] [--arm-align hand]
python tools/layers/build.py bare <race> [--out DIR] [--cpu] [--force]
python tools/layers/build.py parity <ref_dir> <ref_set> <new_dir> [--lod 0p2] [--json FILE]
```

Works from any cwd. Progress lines go to stdout; **the last stdout line is the result JSON on every path**: build results, failed builds, argument
errors (`argument error: ...`), invalid lod / race, an output path that is a file, unreadable inputs, unexpected exceptions. Exit 0 for `ok` / `current`,
1 for `failed` (never 2 with an empty stdout). `--help` is the only path that prints text and exits 0.

`parity` (strict): `<new_dir>` is a build folder or an out_root with pointers (`--lod` picks `current_<lod>.json`, else it must be the only pointer); it
compares each slot GLB with the prototype's `<ref_dir>/<slot>__<ref_set>.glb` and fails (exit 1) on a missing folder / build / reference, a required slot
without reference, a slot in only one of the two, a face-count or position / **winding** mismatch (faces are matched by their corners in cyclic order),
face materials (role + provenance) or **colour values** (`baseColorFactor`) that differ, vertex positions more than 0.05 mm apart at morph weight 0 or 1,
differing notes or `mirrored_from_right`. The one accepted difference is the old hash-seed role tie-break: a face whose role differs only between two
garment roles (same provenance) is counted separately as `tie_break_faces` / `tie_break{slot: n}` and tolerated up to 12 per slot.

## Outputs

```
<out_root>/
  current_<lod>.json      the published build of that LOD (current_0p4 / current_0p2 / current_0p1; bare: current_bare.json); replaced atomically
  last_failure.json       the last failed build (carries lod + module); cleared by the next success of the same LOD + module
  .publish.lock           the exclusive publish lock (msvcrt byte lock / fcntl.flock); held only while publishing
  <build_id>/             '<lod>-<fp12>' (module) or 'bare-<fp12>', or '<...>-r<n>' (recovery / force); never deleted or rewritten by the builder
    <slot>.glb            flat-shaded, one primitive per (role, provenance), material names 'role:prov', morph target 'fill' (module layers; + 'fill_shoulders'
                          for a split slot, see "Shoulder split"); backing faces (prov 'backing', see "Back faces") come after the original faces
    <slot>.json           the prototype's notes (kind, module, load.source_lod, notes{...}, warnings, seconds, mirrored_from_right)
    scenes/<slot>__a0.npz, __a100.npz   gV positions, gF faces, gC role colours, gRole / gProv role and provenance NAME per face (the check tools read these)
    build.json            = the pointer's content
  .attempt-<tag>-<fp12>-<pid>/   the build while it runs (removed after a failure; abandoned ones are cleaned, see below)
```

There is **no single `current.json`**: one pointer per LOD, so a 0p2 and a 0p4 build of one module never replace each other.
Pointer / `build.json`: `build_id, fingerprint, lod, status:'ok', time, seconds, slots{slot:{glb, json, faces, size, sha256}} (paths relative to out_root;
`size` / `sha256` of the slot GLB, computed at publication: phase 3 re-check R3), required[]
(the slots the contract demanded), warnings[], metrics{wall_crossings_left (max over slots and both Amounts), wall_crossings_left_by_slot, boundary_edges,
ring_vertices_merged, ring_vertices_inserted, skipped, mirrored_from_right, inside{slot: inside curve} (see "Inside curve"), backfaces{slot: back-face fix}
(see "Back faces"), shoulders{slot: region stats} + inside_shoulders{slot: curve} (split slots only, see "Shoulder split")}, gpu, module (repo-relative),
race, set, kind, peak_rss_mb`.
`ring_vertices_merged{slot: n}` is the number of the seam rings' own vertices that are no longer a vertex of the layer; `ring_vertices_inserted{slot: n}`
the other layer vertices lying on a ring line / inner ring (inserted by the snap): two separate, never negative counts.

## Publishing (validation, locking, recovery)

1. **Reuse** (`current`) only when the LOD's pointer has this fingerprint, is EXACTLY the `build.json` of the folder it names, **and** `validate_build`
   of that folder is empty: `build.json` present, ok, same fingerprint and module identity, exactly `required_slots(kind, race)`, and for every required
   slot the JSON, and the GLB parsed whole (header, JSON
   chunk, BIN chunk length equals the file, buffer views and accessors inside the buffer, every primitive's POSITION and morph accessors, materials,
   morph target `fill` for module layers, face count equal to `build.json`) and **its bytes are the published ones**: every slot entry records `size` and
   `sha256`, and the GLB must still have exactly those (re-check R3; `validate_build(digests=True)`, the default). A slot truncated to zero bytes, or a
   build from before the digests were recorded, is invalid: never `current`, never adopted, the next build gets a fresh `-r<n>` id. The check reads and
   hashes the files (no geometry). `parity` checks the structure only (`digests=False`): it compares the bytes that are there.
   A pointer that is lost or damaged (cleared slot map, a copied pointer) while a valid build of this fingerprint exists is **repaired** before
   anything is built: under the publish lock the build is adopted and the pointer rewritten from its own `build.json` (result `current`). The generation
   the damaged pointer names is tried FIRST (when it validates), then the newest valid `-r<n>` down to the base id: a repair never rewinds to an older
   generation (re-check R9).
   **Every adoption path** (this reuse and repair, adopting a concurrent winner at commit, adopting after a failed build) runs under the publish lock and
   first rechecks the expected source digest (`source changed`, not retryable) and the fingerprint (`inputs changed during build (retry)`), so a source
   that changes between the first digest check and the fingerprint can never be answered with another source's build (re-check R9).
2. Otherwise the layer code runs into `.attempt-*`, the result is checked (every required slot built), and the **commit** happens under the exclusive
   `<out_root>/.publish.lock`:
   - abandoned `.attempt-*` folders / stray `*.tmp-<pid>` files are removed (older than 1 h with no live owner pid, or older than 24 h);
   - the input fingerprint is **recomputed**: if it differs from the one the build started with, the attempt is discarded and the result is `failed`,
     `inputs changed during build (retry)`, `retryable: true`; nothing else is touched (no pointer, no `last_failure.json`);
   - a valid build with the same fingerprint (`<id>` or a recovery `<id>-r<n>` already on disk) is **adopted**: the attempt is discarded, the pointer is
     (re)written from that folder's own `build.json` if it does not already name it, result `current`;
   - otherwise the attempt is renamed to `<out_root>/<build_id>/` and `current_<lod>.json` replaced atomically. If `<build_id>` exists but is damaged
     (it failed validation) it is **left exactly as it is** and the new build gets `<build_id>-r<n>`: an approved build is immutable.
3. A failed attempt removes itself; under the lock, `last_failure.json` is written only if the fingerprint is still current (a superseded worker never
   writes it) and no valid build with that fingerprint has appeared meanwhile (then that build is adopted).
So concurrent workers on one output root (different LODs: independent pointers; same LOD, same inputs: one builds, the other adopts; same LOD, inputs
changed in between: the older one fails retryably) can never replace a newer selection or leave a build without its pointer or a pointer without its
build. A hard crash between the rename and the pointer write leaves a valid folder that the next call adopts.

## Fingerprint

sha256 over (key=value lines): the schema number, the module identity `<set>/<job>/<race>/<module>` and kind (the same bytes under another pinned job or
module are another build), every repo-local file the build imports (`build.CODE_DEPS`: `tools/layers/{layers,geodiv,shell_slots,pieces,build,outfit_mirror,backfaces,visibility,limb_morphs}.py`,
`tools/tripo_pipeline/{body_fit,align_body,fit_lab,gpu_geometry,rewear,portable}.py`, `tools/outfit_studio/core/transform.py`,
`experiments/body_mask_20261104/bm_core.py`), `tools/preview/cache/bases/<race>.npz` and `<race>_rig.npz`, `<module>/fit/align.json`,
`reduced/lod_error_<lod>.glb`, its `_colors.npz` (or `absent`), `reduced/manifest.json`, the lod string, and for an outfit unit with a Mirror choice
`mirror=<side>:<snap>` (nothing without one), and for the hand-aligned variant build `arm_align=hand` (nothing without it; "Hand-aligned arm fit").
Source files are hashed with LF line endings.
Bare: schema, kind, race, code, the two body caches. `build_id` = `<lod>-<fingerprint[:12]>` / `bare-<fingerprint[:12]>` (the hand-aligned variant:
`<lod>__hand-<fingerprint[:12]>`, pointer `current_<lod>__hand.json`). CPU and GPU share a key
(the results are identical); `--force` exists for comparisons. `test_build.py::test_dependency_closure` imports the build path in a subprocess and fails
if a repo-local file reaches `sys.modules` or `spec_from_file_location` that is not in `CODE_DEPS`: **a new import in the build path must be added there.**

## Inputs are not trusted blindly

Colour sidecars (`reduced/lod_error_<lod>_colors.npz`) and the rig cache are loaded with `allow_pickle=False` through `shell_slots.load_npz`, which also
rejects object / wrong-typed arrays with a clear `ValueError`. The align stage's own loaders in `tools/tripo_pipeline/align_body.py` (not part of the layer
build) still use `allow_pickle=True`; they are outside this tool.

## What was pruned

Only code provably unreachable from the layer path (name-based call graph from `module_layers` / `bare_layers` / `write_layer`, checked by grep; the
dynamic uses were `globals()` in the removed variant switch and `getattr` copying body attributes): the prototype's combined-result method of
`geodiv.py` (`process_module`, `run_outfit`, `run_armour`, symmetry / spike / sliver code, variants), the plane-cut / zipper / stitch code of
`shell_slots.py`, the pieces driver of `pieces.py` (only `fill_layer_guard`, switched off by `LAYER_GUARD = False`, remains), the batch drivers
(`main`, pools, `write_index`, `LOD_OVERRIDE`) and `process_all.py` (only `jobs()` discovery left, used by `checks/`). `imprint.py`, `seal.py`,
`watertight.py`, `zipper.py`, `design_symmetry.py`, `render.py`, `serve.py`, `build_variants.py` stayed in the experiment folder until phase 6 removed
them (2026-11-25).
Constants and thresholds of the live code are untouched. One change in behaviour: `geodiv.relabel_off_body_skin` broke a tie between garment roles by
the set order of role strings, which depends on `PYTHONHASHSEED` (1-4 faces of a layer changed role between runs; the geometry never did). A tie now
goes (`geodiv.pick_role`) to the earlier role of `primary, secondary, tertiary, accent, joint`, then, for custom roles with no canonical place, to the
lexically smaller name, so a build is reproducible (tested under six hash seeds, standard and custom roles).

## Parity with the prototype

Method (`tools/layers/build.py parity`, strict, see CLI): build the module with the LOD the reference JSON records (`load.source_lod`), then per slot
compare the new GLB with `experiments/shell_slots_20261122/out/layers/<race>/<slot>__<set>.glb` (the prototype's kept output, not tracked: on this PC only). Results of the 2026-11-25 phase-2 review fixes (GPU,
scratch output; eight modules + two bare races): every compared slot has the same faces in the same winding, identical colours, identical notes and
0.0 mm vertex difference at both morph weights; the only role differences are the tie-break (dwarf_female Terrapin plank: 2 faces).

## Tests and checks

- `python tools/layers/test_build.py` (1 to 3 min, no GPU / real model): fingerprint (identity, kind, code dependencies, dependency closure
  against the real import path), required slots (one-glove human fails, gnome two gloves publish), the outfit shoe joins (both joins required, the
  optional mirrored shoe pairs, the optional hand-fitted glove pair (`GloveHandFitTest`; `fit_glove_hand` on a synthetic arm), the optional foot-fitted boot pair (`BootFootFitTest`; `fit_boot_foot` on a synthetic leg), barefoot, contract 1 still valid, `pick_shoes` and `join_garment` on synthetic cases, the bare feet on the real body
  cache), the inside curve (`InsideCurveTest`: recorded per slot in build.json; `RealCodeTest.test_inside_curve_on_concentric_spheres`: exact shares,
  monotone, skin not counted), the back-face fix (`RealCodeTest.test_backfaces_on_synthetic_meshes`: an inside-out cube turned over, one wrongly
  wound face flipped back, an open tube's backing faces with the morph delta copied and a valid GLB, a closed outward mesh untouched), the Amount fill
  (`RealCodeTest.test_coherent_fill_on_a_sphere_body`: a garment sphere inside a sphere body clears the margin at every vertex and face sample, a
  rider keeps its offset to its panel, pinned ring vertices stay, no string values in the notes, `amount_morph` in both `FILL_MODE`s; `RealCodeTest.test_patch_fold_guard_leaves_no_stuck_vertex`: the old zeroing fallback leaves a stuck vertex, the patch fallback none, rings pinned, a fold that never untwists only scaled down), damaged-build recovery under a fresh id (missing JSON /
  GLB / `build.json`, empty slot map, truncated GLB), concurrent publishers in separate processes (different LODs, same LOD, older worker superseded),
  inputs changed during a build, invalid bare races writing nothing, the CLI's JSON on every failure path, in-process cache reset, parity (reversed
  winding, changed colours, missing slots / inputs, tie-break), role tie-break under `PYTHONHASHSEED` 0-5, pickle-free loads.
- `python tools/layers/test_limb_morphs.py` (about 30 s, the real distance code on synthetic limbs): the Glove size morph on an arm cylinder
  (across the bone only, the same length, never nearer than the clearance, faces clear, a vertex inside / too near stays, the sum with the Amount
  morph stays out, the seam ring fixed and the taper, the share smooth, a glove longer than the hand, a 5-sided glove) and the Boot tops morph on a
  leg cylinder (only above the ring, away from the bone only, clear of the thigh above the ramp, the ramp, pinned / deep vertices, the sum with the
  Amount, a short boot has none, the weight curve), which layers get which target, and the GLB with the extra target; the Knee size morph
  (`KneeCopTest`: the cop is the band's colour piece, a welded cop fades in from the thigh plate and nothing else moves, a separate cop is scaled
  whole, the end cap goes with it and pinned vertices stay, matching by face centres, Amount 100, the hooks never raise, the GLB target).
  `test_build.py::RealCodeTest.test_yaw_fix_on_synthetic_meshes` (`layers.yaw_fix`: a symmetric garment mesh turned 6 degrees is turned back to within 0.3
  degrees and then reads symmetric; a symmetric mesh, a 1 degree turn, a turn under `YAW_FIX_MIN_GAIN`, a one-sided mesh and another module kind are untouched; the
  bare skin faces are not read).
  `test_build.py::RealCodeTest.test_a_hem_next_to_a_seam_is_split_at_the_ring`: `HEM_SPLIT` on a synthetic thigh (off: the gap; on: joined all round).
  `python tools/layers/test_restamp.py` (under a second, the stub layer code): the baseline gives the old fingerprint, a dry run writes nothing,
  `--apply` re-stamps with the audit entry and the builder then answers `current`, a differing sample blocks the kind, stale-before builds stay.
- `python tools/layers/test_outfit_mirror.py` (numpy only, under a second): the Mirror choice and its spec, the model plane, the split, and the
  mirrored mesh on synthetic closed meshes (welded seam, no open edges added, parts swapped, hand from the right, the centre snap, a surface near
  the plane that is not welded). `test_build.py::MirrorTest`: the choice in the fingerprint / build id / record, None unchanged.
- `test_build.py::HandJoinsTest` (contract 3: the arm-end slots optional and without a pair rule, never `mirrored_from_right`, `metrics.hands` /
  `metrics.arm_fit` recorded, bare `hand.l/.r` required, contract-2 records still valid), `RealCodeTest.test_arm_fit_on_a_synthetic_arm` (a T-posed
  tube body, the generated right arm turned 15 degrees and 10 % short: the hand centre lands within 2 mm, the elbow within 6 mm, the torso away
  from the shoulder and the left arm keep their exact coordinates, no face turns) and `test_arm_garment_and_the_hand_pick`.
- `checks/` (see its README): audit / render / rebuild tools. Run them on scratch builds (`build.py ... --out <scratch>`); never write into a module's own
  `layers/` folder or into the prototype's `out/`. `rebuild_match.py` writes only to a scratch folder (default `<system temp>/layers_rebuild_match`);
  **production rebuilds go through the app** (its layer lane builds the pinned job at the approved LOD). `checks/rebuild_open.py` was removed (it rewrote the
  prototype index; the pointer records `boundary_edges` per slot instead).
