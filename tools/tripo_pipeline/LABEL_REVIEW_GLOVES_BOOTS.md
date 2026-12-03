# Colouring gloves and boots (`right_gauntlet_boot`): instructions for agents

Status: written 2026-11-27 from the user's hand corrections of magic_plate_mail_10 (8 races, LOD 0p2, 74 faces). The user's
goal, in their words: **"clean separation between the skin bits and the actual gloves / boots."** Read the general guide
`LABEL_REVIEW_GUIDE.md` first (data, edits contract, how to write edits); this file adds what is specific to this module.
Update both after the next batch of hand corrections (`harvest_label_edits.py --glob '<set>*'`, rows with
`module == right_gauntlet_boot`).

## What the module is

- One gauntlet on the anatomical RIGHT hand / forearm and one boot on the RIGHT foot / lower leg. Gnomes: the right glove
  only, no boot (`AGENTS.md`).
- The labelled LOD is one-sided on purpose: the LEFT hand and LEFT foot are the bare white anchors and stay `base` (the
  wearable mirrors the gauntlet / boot later). Never paint them, and never paint anything above the cuffs (upper arm, torso,
  thigh above the boot): all of that is skin = `base`.
- So every LOD has exactly two skin|garment boundaries that matter: **the gauntlet cuff** (on the forearm, sometimes up to
  the elbow) and **the boot top** (on the shin / knee). The wrist / finger edges inside the glove and the sole are garment
  everywhere.

## The rules (strongest first)

1. **The cuff's thickness is garment, all of it.** A cuff is a thick tube: its outer surface, its top rim (the ring facing up
   the limb) and the inner wall of the opening down to where the skin goes in. The skin|garment line is the CONCAVE crease
   where the bare limb enters the cuff, never the outer edge of the rim. The texture usually gets this wrong (the cameras see
   skin-red down into the gap), so the rim and the inside of the opening come out red. On MP10, 43 of the 74 corrected faces
   were exactly this, base -> garment: the gauntlet opening on dwarf_male / halfling_male / dwarf_female, the boot shaft's
   inner wall and top on dwarf_male, dwarf_female and halfling_female. Of all 74 corrections, 31 faced up the limb (rims) and
   23 faced sideways into an opening, against 17% and 11% of the module's faces. Body parts: `arm.r` / `forearm.r` for the gauntlet, `thigh.r` / `leg.r` for the boot (the
   cuff often sits on the next body part up).
   Colour: the colour of the band the rim continues. A blue cuff band gives a blue rim (`secondary`); a green boot shaft gives
   a green rim (`primary`).
2. **Nothing of the glove / boot pokes onto the skin above the cuff.** A garment triangle or spike sticking up above the cuff
   onto the bare forearm / shin becomes `base` (orc_female: a green + magenta flap above the gauntlet cuff, 5 faces made by the
   `off_body` rule; halfling_male: a green spike above the boot). The opposite holds too: no red tooth inside the cuff.
   Result: one closed, smooth loop around the limb per cuff, following the cuff's own edge geometry.
3. **Thin rings at the top edge take the shaft's colour.** A sliver ring of red and / or yellow along the very top of a boot
   becomes the boot colour (dwarf_female: base / tertiary -> primary, 11 faces). Keep a ring only where the design really
   has a trim band there (look at the view images).
4. **Bands are whole and one colour.** Decorative bands around a gauntlet (MP10: blue and yellow stripes) are one colour all
   the way round, and the boundary between two bands sits on the ridge / groove between them. Fix single faces of the
   neighbour band's colour inside a band (human_male: secondary <-> tertiary swaps, 7 faces; a yellow face inside the green
   cuff -> green).
5. **Odd single colours on a band** take the band colour (orc_female: a magenta sliver in the blue cuff -> blue). A face that
   is part of a gem / stud takes the gem's colour, and the gem stays whole (dwarf_female: blue faces of the inner rim next to
   the magenta gem -> magenta).
6. **Where corrections are NOT:** the hand and foot themselves, the sole, the main faces of the shaft. Only 74 of 11,792
   faces were corrected (0.6%): this module is mostly right by default. Don't restyle it; fix the boundary.

## How to review a LOD

1. Render the boundary rings: `python -X utf8 tools/tripo_pipeline/label_review/cuff_views.py <set> <out dir> [--lod 0p2]`.
   Each skin|garment ring gets 4 views around the limb and 2 views along it, into the opening from either end. The near clip
   plane cuts through the limb, so the inside of the opening is visible. Top row = default labels, bottom row = with the
   current edits (changed faces outlined). The views along the limb are the ones that show rule 1.
2. For each cuff decide: where is the concave crease where the skin enters? Everything outside it (rim, inner wall, outer
   surface) is garment in the colour of the band it continues; everything past it is skin.
3. Suspects for rule 1: the Lips rule with skin allowed as a source colour,
   `lips_reference.lip_pass(labels, *prep, no_from=(), **strength_params(100))`. It proposes base faces whose convex edge
   meets the garment and whose concave edge meets skin. On MP10 it found 21 of the 43 rim faces the user painted, and 21 of
   its 38 proposals were right. Use it to find candidates, never apply it blindly. The "hidden wall of a solid" test
   (`shell_complete.py`) does NOT find cuff rims: a rim's back faces into the limb.
4. Write the corrections into the edits file through the app API, merged with the user's edits (`LABEL_REVIEW_GUIDE.md`,
   step 5). Note what changed per LOD, and never approve anything.

## First agent run (magic_plate_mail_15, 2026-11-27)

`cuff_review.py prepare` -> three judges (4 / 3 / 4 races) -> `cuff_review.py apply --apply`: 88 candidate patches, 61 accepted
or recoloured, 27 rejected, 89 faces written on 11 LODs (`.codex_jobs/label_review/magic_plate_mail_15_phloem_shell/gloves_boots/`).
On MP10 the same candidates covered 31 of the user's 74 corrections (46% of the 68 faces they proposed were right).
What the judges found:
- **Spike vs rim.** Most rejected patches were `spike` proposals (garment -> base) on faces that are really a cuff's inner wall
  next to unfixed red: rule 1 wins. Since then a spike touching a face proposed to become garment is dropped.
- **Rim colour where two colours meet.** When the rim touches both a trim stripe and the shaft, take the shaft / band colour,
  not the stripe (dwarf_male, elf_female: recoloured to green). Gnome: the outside band is blue but the inner wall is green:
  the inner wall continues the colour of the surface it is part of.
- **Uncovered problems** (no candidate; for the user or a second pass): red inner walls deeper than 2 rings (dwarf_female boot
  top, halfling_female gauntlet opening, orc_male boot top), red wedges biting into the shaft just below the top edge
  (human_male, halfling_male, halfling_female boots), long garment strips running up the shin / forearm (elf_female shin,
  orc_female forearm spikes), the orc_male ankle gem green where the design has magenta. Judges can only accept / reject
  listed patches; a judge that sees an uncovered problem should name it (ring / view) in its reply.
- **User check (2026-11-27):** all 89 written faces kept, none reverted ("those worked pretty well"); the user added 8 faces,
  all from the judges' "uncovered" list: green spikes / an island on the bare forearm above the cuff -> base (gnome 4,
  orc_female 2) and the boot top rim of elf_female -> green (2). So the next improvement is candidates for rule 2 beyond single
  faces: a garment strip or island above the cuff loop (connected garment faces on the far side of the cuff's top edge).

## Second run (plate_basic_05, 2026-11-27, all 11 races, with `strip` / `bite`)

75 patches, 51 accepted / recoloured, 24 rejected, 146 faces written. `bite` (red wedge in the shaft -> shaft colour): 4 of
4 right. `strip` (small garment patch on the skin -> base): only 4 of 13 right; the rest were the cuff's own top rim / inner
wall again, so a strip touching a face proposed to become garment is now dropped like a spike. A sliver on the boot's top
edge proposed as yellow became green three times: no yellow trim in the design -> the shaft colour (rule 3). Still uncovered
(both runs): red inner walls DEEP in the openings (beyond 2 rings) on most races, and red faces between a boot's top band
and the knee where the band's real top edge is unclear.
- **User check (plate_basic_05, 2026-11-27):** of the 91 glove / boot faces written in the edited LODs the user changed 7:
  all 4 `strip` faces put back to the cuff colour (written before the strip guard; the strip detector remains the weakest
  candidate) and one 3-face rim patch made skin. They added 29 faces, 24 of them red -> the cuff colour on the forearm /
  upper arm / thigh: inner walls deeper in the openings. Growing the `rim` candidates deeper does not reach them (2 rings:
  12 of 32 of the user's skin -> garment faces, 6 rings: 13, with many more wrong proposals): they lie past a concave fold.
  Open problem: a candidate for "skin-coloured face inside a cuff opening, facing the limb".
