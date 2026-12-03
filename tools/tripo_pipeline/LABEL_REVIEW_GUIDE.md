# Label review guide (instructions for an AI correction pass)

Status: **collecting evidence** (started 2026-11-27, user request). The user corrects face labels by hand in the app's 3D modal
(paint mode). Every saved correction is ground truth for "what the automatic labelling got wrong". This file collects the
patterns, so a later stage can say "Claude, review these LODs and correct them" and the reviewer knows what to look for.
Update it whenever a new batch of hand corrections is harvested. **Gloves and boots (`right_gauntlet_boot`) have their own
instructions: `LABEL_REVIEW_GLOVES_BOOTS.md`** (clean skin | glove / boot separation, the cuff rims).

## The data

- Corrections: `models/<set>/<job>/<race>/<module>/reduced/label_edits/lod_<lv>.json` (`faces` = `{glb_draw_order_index: role}`,
  `marks` = faces the user flagged for review, `lips` = what the Lips tool applied; contract in `tools/preview/v2/paint_labels.py`).
  The defaults in the GLB / `_colors.npz` are never changed; edits are applied in the post-select shadow module (`post_select.py`).
- Harvest: `python -X utf8 tools/tripo_pipeline/harvest_label_edits.py [--glob '<set pattern>']` writes
  `.codex_jobs/_batch/label_harvest/faces.csv` (one row per face of every edited LOD: original / final role, who changed it
  (`lips` or `hand`), label source, texture confidence and vote shares, body part, facing, height, size, fold extremes, what the
  lip rule at strength 100 proposes) and `report.md` (lift tables: how much more often a kind of face is corrected than average).
- Judge the Lips tool by the FINAL label, not by `lips[].rejected`: the user often just repaints a wrong proposal instead of
  excluding it.

## Harvest so far (2026-11-27)

| set | module | LODs | faces | corrected | notes |
|---|---|---:|---:|---:|---|
| african_ceremonial_outfit_04_grassland_ceremony_dress | outfit | 13 (11 races) | ~26.6k | 501 (1.9%) | all by hand, before the Lips tool |
| breastplate_07_hand_me_down_cuirass | body_armor | 11 (0p2, all races) | ~23.7k | 820 (3.5%) | Lips at 100 first, then hand |
| leather_14_caravan_outrider_leather | body_armor | 2 (0p1: orc_female, human_male) | ~10.7k | 211 (2.0%) | Lips then hand; yellow edge trim kept on purpose |
| magic_plate_mail_15_phlo... | body_armor | 2 (0p2: human_male, dwarf_female) | ~6.4k | 124 (1.9%) | hand; colour kept inside its piece |
| magic_plate_mail_10_digital_separator | body_armor | 11 (0p2, all races) | ~35k | 596 (1.7%) | hand; 3 races after the AI pass (human_male, gnome, dwarf_female); pauldron undersides |

## Error patterns (what to look for), strongest first

1. **Lips between layers take the OUTER layer's colour.** A thin strip where one layer lies on another (collar on dress,
   strap on breastplate, tasset edge on the belt) meets the outer layer at a convex fold and the inner layer at a concave
   fold; it belongs to the outer layer. The texture is usually *confidently* wrong there (the cameras see the inner colour in
   the gap), so low confidence does not flag these. The Lips tool (paint mode, `tools/preview/web/lips.js`) finds them:
   - plate armour (sharp folds): at strength 100, 546 proposals, 510 kept (93%); it made 505 of 702 garment->garment fixes.
   - soft outfit: at strength 100 only 131 of 313 proposals match (42%); folds are gentler and layers less distinct.
   - Known false positive: at high strength a whole flat panel can flip (dwarf_male breastplate: a large green chest panel
     went blue and was painted back; primary->secondary->primary, 22 faces). A proposal patch that is broad rather than a strip
     is suspect.
2. **Undercarriage and inner surfaces are guesses.** Down-facing faces (1.5-1.9x the average correction rate) and inward
   side faces of the torso / thighs (2x on armour) are barely seen by the concept cameras. Typical fixes:
   - crotch / between the legs: a stray colour patch (magenta accent on the orc_male breastplate crotch) -> the colour of the
     piece it belongs to, or base where it is skin;
   - inner thighs: armour colour spilling onto the bare inner thigh -> base (secondary->base on thigh, 25 faces);
   - underside of the tassets / skirt / sleeves (root, spine, arm facing down) -> the colour of the outside of that piece.
   Rule of thumb: an unseen surface takes the colour of the visible surface of the SAME piece it continues (follow the
   piece around its edge), never the colour of a different piece that happens to be adjacent underneath.
3. **A rare role with little area on a module is usually noise.** Breastplate 07: 54 of 62 `accent` faces were corrected
   (87%). Check each patch of a role that covers a tiny share of the model against the design (concept / views): keep it only
   where the design really has that colour.
4. **Odd single panels.** One tertiary (yellow) belt block on the orc_male breastplate was a mislabel (-> secondary). Compare
   per-piece colours with the other races of the same set and with the views: the design is the same across races, so a
   panel coloured differently on one race only is suspect.
5. **Small faces** are corrected 2.2x as often as average on armour (`area_rel` < 0.3 of the median face): slivers along edges.
6. **Rule-made labels.** Faces labelled by `off_body` / `riser` / `neighbours` (not by texture) are corrected 2-40x as often.
   Outfit 04, gnome_female: the off-body and riser rules turned ~116 faces of the lower body into green that the user set back
   to base (a gnome-specific over-reach of the off-body rule; worth fixing in the pipeline itself).
7. **Sawtooth boundaries and judgment about trim (user, 2026-11-27, leather 14).** A "tooth" is a face that pokes into
   another colour (two of its three edge neighbours are that colour). What looks worst is an obvious triangle of a different
   colour, and above all a SAWTOOTH run of them along a boundary: make such boundaries continuous and smooth (give the teeth
   the surrounding colour). But thin, slightly sloppy decorative trim (leather 14's yellow outlines along the piece edges) is
   WANTED: keep it even where it is ragged; only fix the obvious triangles / sawtooth stretches. Measured: on leather 14 the
   user removed only 43 of 440 teeth (10%), on breastplate 07 343 of 771 (45%), so blanket smoothing is wrong (a tooth filter
   on leather 14: 424 flips, only 34 match the user). No local feature (size, aspect, fold, isolation, run length) separates
   the teeth the user removed from those kept (all ~10% on leather 14) - this is a visual, per-design judgment, which is why it
   belongs to the AI review pass (look at the renders) rather than a geometric rule.
8. **Studs and rivets are one colour, whole.** On breastplate 07 most removed teeth were blue faces inside yellow studs
   (secondary -> tertiary, 197 faces): the user completes each stud so the entire bump is yellow (tertiary faces 2914 -> 3196,
   tertiary teeth 142 -> 13). A geometric "fill each small crease-bounded bump with its majority colour" rule agreed with the
   user on under half its flips (studs are not cleanly crease-bounded at LOD 0.1-0.2), so: look at each stud in the render and
   paint the whole bump (its top and its sides down to where it meets the plate) in the stud colour.
   `label_review/studs.py` now finds the domes themselves (small-face convex caps bounded by a concave crease, not
   crease-bounded patches): see "Stud detector" below.
9. **Each colour stays inside its own shape / piece (user, 2026-11-27, magic plate mail 15).** The model is made of distinct
   shapes (pauldron, breastplate, tasset, arm plate, an inlaid motif); each shape has its colour(s), and colour must not spill
   over a shape's edge into the next shape. Example: the magenta pauldron colour leaking onto the green chest beside the neck
   and onto the blue arm / armpit under the pauldron -> those faces take the colour of the shape they are actually on.
   Measured on all four sets: the user's edits move colour|colour boundaries onto folds (share of boundary length on a fold
   > 35 deg: breastplate 07 81% -> 89%, magic plate 15 87% -> 89%, outfit 04 81% -> 83%) and make boundaries shorter
   (smoother). Leather 14 is the exception by design: its trim is painted across flat leather (only ~50% of its boundaries
   lie on folds) and stays. A geometric "spill" rule (minority colour inside a crease-bounded region that continues across the
   crease from the neighbouring region -> the region's colour) mostly flipped faces the user kept (e.g. magic plate 15: 89
   flips, 2 agree), because crease-bounded regions at LOD 0.1-0.2 do not match the design's shapes; so the reviewer decides
   from the renders + view images which shape a face belongs to, then gives it that shape's colour.
10. **Shoulder pads are one colour all over, hidden walls included (user, 2026-11-27, magic plate mail 10).** Hyper3D
   pauldrons are closed solids (box-like lamellae): their outer / top walls are magenta from the texture, but the walls facing
   the neck, the arm and the floor are barely seen and come out green / blue / yellow, and the user finds them very hard to
   see in the modal. 177 faces were painted to accent on MP10, 156 of them facing down or sideways-in, on spine / arm body
   parts. Rule (`tools/tripo_pipeline/label_review/shell_complete.py`, run 2026-11-27 on all 11 MP10 races: 148 faces added):
   a face is a hidden wall of an X piece when a ray from it backwards into the solid hits an X wall facing the other way within
   ~0.08 of the model height (0.14 for parallel walls), it faces sideways / down, something lies in front of it, and most of its
   smooth same-colour patch passes. Against the user's painting: precision ~0.64, recall ~0.82; the typical false positive is
   a strip of the blue upper-arm tube under the pad (the ray crosses the arm and hits the lamellae hanging on the other side).
   In a review: render the pad from inside (armpit looking up / out, and from the neck side, near clip plane through the body),
   not only from outside.
   **The pad colour is not always magenta (user, 2026-11-27).** Mode `pads` (default) finds it per model: the garment role
   covering most of the pads' exposed tops (up-facing faces with nothing above them, top 40% of the model, 1-3 head
   half-widths from the midline; NOT by body part: the transfer often puts dwarf pads on `spine_01`, and the bare top of the
   upper arm then outvotes the pad). Mode `any` (every hidden wall takes the colour of its piece) was tried on magic plate 15
   and is wrong too often: it repainted yellow collar spikes / stud sides, took colour OFF the pads and flipped chest / thigh
   slivers. Magic plate 15 check (2026-11-27, every proposed patch rendered close up before / after, judged by Claude): 82
   patches on 8 races, 66 kept, 16 rejected (24 of 257 faces), written with `--exclude`. Rejected kinds, to watch for: a face
   on the upper-arm tube or in the armpit below the pad; a face of the chest field beside the pad corner; the sides /
   underside of a stud or gem on the pad (studs stay whole in their own colour). Kept: pad undersides (down-facing faces just
   below the pad), slivers between the lamellae, inner walls by the neck.
11. **Hidden undersides of the pelvis armour were labelled base (MP10).** 175 base->garment faces, 99 on `root` (pelvis / crotch),
   98 facing down, height 0.4-0.5 of the model, mostly -> secondary (the blue pelvis piece); label source `neighbours` /
   `texture` / `prior`. The shell-wall test does not find these (precision 0.27, recall 0.09: the crotch is not a thin wall),
   so look at the crotch / tasset undersides from below in the review and give them the colour of the armour piece they belong
   to (pattern 2).
12. **What the AI pass missed (first feedback, MP10 2026-11-27).** human_male: the user kept all 55 Lips faces, then added 47
   faces the pass never touched (24 pad inner walls -> accent, 18 base -> secondary under the pelvis). gnome_female: 8 of 59 Lips
   faces reverted (a primary -> tertiary lip on the side), the agent's 7 recolours kept, 21 faces added (base -> primary /
   secondary undersides, tertiary -> primary). So the judges were right about what they saw but did not see the hidden surfaces:
   the review renders must include views from inside / below (patterns 10 and 11), and the suspects must include faces with
   no visible texture under a piece.
13. **User check of the full pass on plate_basic_05 (2026-11-27, 10 body LODs; orc_male was switched to LOD 0p2 and
   painted by hand, so it is not a check).**
   - Lips at 100: 124 faces written, the user changed 3 (98% kept).
   - Judges: 105 of 114 recoloured / reverted patches kept (92%); the judges' reverts of bad Lips changes (yellow / magenta
     specks on knee cops, tasset edges, pad edges; a broad pad underside flipped blue): 21 of 22 kept.
   - Undone by the user: red "teeth" at the BACK of the knee cops recoloured blue (the cops are open behind the knee: that red
     is leg skin; orc_female 21 faces); a 22-face magenta region across the gnome's upper back recoloured green from the
     design view (the mesh's piece edge was right: the pads join there; trust a clean piece edge over a view image); a green
     triangle on a pad; the crotch gap given the wrong one of two neighbouring pieces' colours.
   - Missed (the user added 222 faces): (a) **openings of the body armour work like glove cuffs**: the rim and inner wall of
     sleeve ends, armholes and the collar are garment, not skin; the judges kept red there at confidence 0.35-0.45 ("could be
     the arm inside") and the user painted them blue / green. Apply `LABEL_REVIEW_GLOVES_BOOTS.md` rule 1 to every opening.
     (b) The armpit gap between the chest plate and an arm tube takes the chest colour. (c) Undersides follow the piece they
     continue, which on this set was sometimes the green thigh, not the blue pelvis (pattern 11 is not "always blue").
     (d) 58 patches the user fixed had been found but ranked 40-190, below the rendered set (`--top 30` that run):
     `run.py` now renders the top 100 by default. (e) 69 fixed faces were in no suspect patch at all (mostly red -> green /
     blue at openings and blue / magenta -> green on the torso).
14. **The head is always bare (`AGENTS.md`: no headwear, head stays the base anchor).** Any garment colour on `head.x` faces is
   wrong -> base (user, 2026-11-27: african_ceremonial_23 human_male had 17 yellow face faces at 0p2; that job's own conversion,
   the other races were clean). Check this first on every LOD; it needs no judgement.
15. Where the corrections are NOT: heads, hands, feet, forearms (armour) are almost never corrected; front-facing faces least.
16. **Openings: the rim is garment, the limb is skin (user check 2026-11-29, 26 approved sets).** Pattern 13a ("openings work
   like glove cuffs") was over-applied: of the 1455 faces the judges recoloured skin -> garment, the user painted 309 back
   (armour 137 of 739, outfits 172 of 716; asian_warm_09 / _15 alone 140: "rim of the sleeve opening", "inner rim of the
   trouser cuff"). What was painted back are faces of the LIMB: red slivers lying on the arm's own surface at a sleeve end, and
   the flat red disc deep inside a wide trouser leg or sleeve seen from its end. What was kept is the garment's own thickness:
   the ring between its outer surface and the concave crease where the limb goes in. Measured on those recolours: skin faces
   that creases cut off from the bare skin (smooth skin region <= 0.2% of the mesh) were kept on 97% of the faces; skin faces
   that continue a large skin surface with no smooth garment neighbour (region > 2%; cue `skin_continues`) on only 52%
   (armour) / 40% (outfits). So: recolour skin to garment only where the render shows a wall of the garment; when a thin red
   ring at a sleeve or trouser end cannot be told from the limb, keep it. A blind veto on the cue was tried and rejected (it
   helps asian_warm_09 / _15 and hurts african_23, leather_14, peasant_37). A "walled off: usually garment" cue was tried and
   removed: it made the judges recolour sleeve-end rings the user had left red (6 of 26 faces right in the re-judge below).
17. **Sandals and open shoes; the cue `riser` (user check 2026-11-29).** On the three sandal outfits (african_23, asian_warm_09,
   peasant_37) the user changed 238 garment faces of the right foot to skin and 71 skin faces to strap colour; the judges had
   kept nearly all of them ("green sandal straps and sole"). The garment -> skin faces are the SIDES of the foot between the
   straps, which the pipeline's hem-riser rule painted in the strap colour (label source `riser`; the texture saw skin). Only the
   sole slab and the strap bands are garment; a red face that cuts a strap band takes the strap colour. For outfits `suspects.py` now keeps
   rule-made faces (`riser`, `off_body`) in patches of their own (first candidate `base` for `riser`), so a judge can change them
   without touching the strap beside them. Not a blind rule: over all approved outfits only 286 of 3446 riser faces became skin,
   and the user fixed the sandals of some races and left the same faces on others.

## How a review pass should work (draft)

1. For each LOD to review: load the GLB + labels (+ existing edits and `marks`; marked faces first).
2. Render it from the four concept cameras AND from below / between the legs / inside the arms, labels as flat colours; put
   the job's view images (`processing_views` / `completed` view set, the design reference) beside them.
3. **Start from Lips at strength 100 applied (user decision 2026-11-27: "a good starting point")**, for every module kind;
   then review each Lips change like any other suspect: strip-shaped and on a layer edge = keep; a broad panel = revert.
4. Walk the patterns above: undercarriage, inner thighs, rare-role patches, single odd panels, symmetric mismatches (compare
   the left and right side of symmetric designs; the side the cameras saw better wins).
5. **Write the corrections directly into the edits file (user decision 2026-11-27)** through the app's API
   (`POST /api/v2/label_edits`, it checks the GLB hash), merged with the user's existing edits (never drop theirs), never into
   the GLB or npz. Record what was changed and why (a short per-LOD note in the reply / a review log), so the user can look and
   undo (their history is kept; clearing edits restores defaults). Never approve the LOD on their behalf.

## The automatic pass (2026-11-27)

`python -X utf8 tools/tripo_pipeline/label_review/full_pass.py <set> [--judge-model sonnet] [--judges 4] [--steps body,pads,gloves]
[--prepare-only] [--apply-only]` runs the whole review of a set in the 3D stage: body (`run.py`, outfits `--top 60`) and gloves / boots
(`cuff_review.py prepare`) are prepared and judged by headless Claude Code judges (`claude -p`, prompts in `label_review/judge_prompts.py`,
about 3 folders per judge), applied (`apply.py --apply --mark-partial`: the faces of `partial` patches become marks; `cuff_review.py apply
--apply`), then the shoulder pads (`shell_complete.py --sheets` -> judges -> `--decisions --apply`). Summary:
`.codex_jobs/label_review/<set>/label_review_run.json` (counts per unit, partials, failures, the judges' "UNCOVERED" notes), judge replies in
`<set>/judges/judge_<n>.md`. The app's 3D dialog has the same thing as **Queue label review** (lane `label_review`,
`tools/preview/v2/label_review_lane.py`: one review at a time, Retry resumes, Queue setting `label_review_judges`). It never approves anything.

**Chain mail (2026-11-29):** for a set whose id says `chain_mail`, the pass runs `label_review/chain_rings.py <set> --apply` after the
body step is applied (ring walls green, hole floors blue; `--chain auto|on|off`). On chain_mail_05 the user kept 99.6% of what the
hand run of that rule wrote; replayed on the labels right after the body review it takes 10 races from 10,862 faces that differ from the
approved labels to 366. **Outfits:** `left_foot.py` runs the same way (the anatomical left foot is always bare).

## User check of 26 approved sets (2026-11-29)

Measured by replaying each unit's edit history (`label_edits/history/`) against the review's own records: 302 units had a review
at the LOD the user approved. Faces the review changed and the user kept / changed again, and faces the user fixed that the
review left: armour body 22,812 / 245 / 1,108, outfits 4,709 / 223 / 856, gloves and boots 1,456 / 7 / 124. By source:
Lips@100 99.7% kept (11,799 of 11,841), the judges' recolours 87% (2,483 of 2,867), stud / chain / left-foot scripts 99.7%,
pads 99.8%, gloves 99.2%. So the judges are the part to improve, and they err both ways: wrong skin -> garment recolours at
openings (pattern 16) and "keep" on patches the user then fixed in part (1,167 of the 2,088 missed faces were in a patch the
judge kept, and on 94% of those the patch's first candidate was the user's colour). The user's fixes are usually a PART of a patch.
- **65 reviewed units were approved at another LOD than the reviewed one** (five ragged outfits reviewed at 0p2 and approved at
  0p4 without any edit; hide_04 / scale_mail_15 partly): the review's work is not carried over. Run the review after the LOD
  is chosen.
- **Re-judge of six approved units with the new rules** (asian_warm_15 dwarf_male, asian_warm_09 dwarf_female / halfling_male,
  peasant_37 halfling_female / orc_male, breastplate_07 dwarf_female; Sonnet, medium effort; from the labels each review started
  from, nothing posted). Faces that differ from the approved labels: no review 227, the original review 162, the new one 156;
  on the five units the user had edited by hand 162 -> 114. Faces the judges changed that match the approved labels: 166 of
  228 before, 138 of 165 now (73% -> 84%). The opening rule did what it should (asian_warm_15 dwarf_male 25 -> 13,
  asian_warm_09 dwarf_female 45 -> 16, breastplate_07 dwarf_female 26 -> 18); the sandal rule is only a little better than
  chance (31 of the 51 riser faces it changed match), and on peasant_37 orc_male, which the user approved as the first review
  left it, every different decision counts against it (0 -> 42, mostly the blue sleeve-end rings the first judges painted and
  the user let stand). An earlier wording, judged on the same folders, differed by 3-5 faces on four of the six units, so read these as rough.
- Not learnable: colonial_warm_20's 138 green -> yellow faces (the user asked for a recolour of a piece), set-specific crotch
  choices (magic_leather_03 covered, six other armour sets left red), small enclosed skin islands (filled by the user only
  10-37% of the time, so no blind island rule).

## Stud detector (2026-11-27, `label_review/studs.py`)

User request: "the yellow studs ... are on a lot of the models and they're often not painted right". Pattern 8 as a tool.

- **Method (geometry + the existing labels, no texture).** On a reduced LOD a stud is a small dome: small faces (longest edge
  <= 0.03 of the model size) grouped across every edge that is not a concave crease (> 25 deg) form convex caps; plate faces
  that leak into a cap across flat edges (< 18 deg) are taken off. A cap is a dome when its radius is 0.004-0.024 of the model
  size, it is round, its normals fan out from its centre, it stands proud of the ring around it and at least half of its
  outline is a concave crease. The stud colour is the garment role the domes have and their rings do not (learnt per set;
  yellow `tertiary` when nothing stands out; `--role` forces it). SEEDED domes (>= 15% of their area already in the stud
  colour; below 50% the shape must be better) are studs; PLAIN domes (no stud colour at all) only when the model has >= 3
  seeded studs, the dome has their size and a clearly better shape. The whole dome takes the stud colour. Sub-case `centre`:
  a face whose edge neighbours are all the stud colour (the former scratchpad `stud_fill.py` rule). Bumps of bare skin are
  skipped; a face the user's saved edits set is never changed. The `_colors.npz` texture votes are not used: they carry a little
  extra evidence (37 of the 86 ground-truth faces have a yellow vote share > 0.2), but the geometry alone finds 85 of the 86.
- **Ground truth** (the user's hand-painted studs, breastplate_07 dwarf_female `right_gauntlet_boot` 0p2; `studs.py --score`,
  parameters tuned here): 16 of 16 studs found, none false. Faces that should be yellow: precision 0.947, recall 0.998
  (before: 0.982 / 0.792). Of the 102 faces it changes, 85 are faces the user painted yellow (precision 0.83) and it finds 85
  of the user's 86 (recall 0.99). All 17 "wrong" faces are the lowest side / undercut faces at a stud's foot that the user
  left in the plate colour (they painted such faces on other studs).
- **Second check** (breastplate_07 `body_armor`, 11 races, the user's edits; not independent: the weak / plain shape limits
  were set after looking at them): 326 faces changed, 285 right (precision 0.87), 285 of the 298 faces the user turned yellow
  (recall 0.96). What it gets wrong there: again faces at the foot of a stud; before the limits were tightened also two
  smooth thigh bumps with no yellow (plain) and two weakly yellow lumps on a strap.
- **Sheets on other sets** (studded_leather_09, splint_14, magic_leather_03, read-only, `.codex_jobs/label_review/_studs_dev/`,
  a few units looked at by Claude, no user ground truth): on the GLB's own labels most proposals are right (green / blue /
  red faces on the sides, foot and centre of yellow studs). False positives: a small plate or strap face beside a stud that
  the cap kept (a few patches per 16-patch sheet on splint / magic leather), and a larger share among what is left AFTER a
  judged pass (studded_09 human_male current labels: several of the 16 patches on the first sheet were plate faces). Not
  found by design: studs reduced to fewer than 4 faces, studs with no yellow at all on models with fewer than 3 seeded
  studs, flat discs without relief. So stud patches are JUDGED like every other candidate; do not apply them blind.
- **Use.** `python -X utf8 tools/tripo_pipeline/label_review/studs.py <set> [--race R ...] [--module M ...] [--lod selected|0p2]
  [--role tertiary] [--labels current|original] [--sheets DIR] [--apply]`: dry run by default (`studs.json` per unit under
  `.codex_jobs/label_review/<set>/studs/<race>/<module>/`, before / after sheets with `--sheets`); `--apply` merges the faces
  into the edits through the app (optimistic `base_updated_at`, the user's faces win, locked sets skipped). In the review
  pass the studs are candidate kind `stud`: `suspects.py` / `run.py` add one patch per stud and current role after the Lips
  patches (cue `stud`, first candidate = the stud colour, always rendered; `--no-studs`), `cuff_review.py prepare` adds one
  patch per stud (`why: stud`). Tests: `python -m unittest tools/tripo_pipeline/label_review/test_studs.py`.

## Open questions / still to learn

- Run `shell_complete.py` (pattern 10) automatically after Lips@100 in the review pass, for the accent pauldrons of plate
  sets? Measure on the next plate set the user corrects (did they undo any of its faces?).
- Lip strength defaults per module kind (armour ~100, outfit lower?) once more outfits are corrected after the Lips tool.
- Whether undercarriage colour should follow the outer surface of the piece in the pipeline itself (a geometric rule like
  Lips: "unseen face takes the colour of the seen face of the same smooth piece").

## Run notes: nine sets with Fable judges (2026-11-27)

**Sets covered:** wizard_robes_03, studded_leather_09, splint_14, scale_mail_15, padded_06, magic_leather_03, magic_leather_08, leather_14, hide_04.

**Judge sizing**
- At about 200+ patches per folder, give each judge one or two folders. With three folders of 200+ patches, a judge lost the earlier sheets from its context before it wrote its decisions.
- Have judges write `decisions.json` every few sheets.
- Give each judge its own scratch folder, so judges cannot overwrite each other's helper files.

**Lips keep rate by set**
- High on stud-heavy sets (studded leather), where it completes stud sides.
- Low where the design has thin trim lines: splint, leather_14, magic_leather_08. There it erases the yellow trim or flips whole scales and panels.

**Pads step (`shell_complete --mode pads`)**
- Low yield on non-plate armour. On scale, splint and studded, almost every candidate was a visible stud, strip or band (3 accepted of about 140).
- It found real hidden pad undersides only on leather_14, where the blue undersides went green.

**Stud centres**
- After the judges, a single face whose edge neighbours are all yellow (a stud ring with a green, blue or red centre) is filled yellow. This is the scratchpad `stud_fill.py` rule: 87 faces on splint, studded and magic_leather_03, and 57 on magic_leather_08.
- Judges kept reporting these centres as "uncovered", so the rule belongs in `run.py`.
- Done 2026-11-27: it is the `centre` sub-case of `label_review/studs.py` (candidate kind `stud` in `run.py` and `cuff_review.py`).

**Outfits: the left foot**
- The anatomical-left foot must be bare. On wizard_robes_03, halfling_female and orc_male came back with a whole blue "shoe" there (`foot.l` labelled garment), which no patch covered.
- Check `foot.l` per race after the pass.
