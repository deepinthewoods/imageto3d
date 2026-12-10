# Character Face Colouring: Codebase Audit, Suggestions & Alternative Strategies

**Date:** 2026-12-06  
**Scope:** Character assets (`body_armor`, `outfit`, `right_gauntlet_boot`), excluding monsters.  
**Empirical basis:** Read-only analysis of all **40 Aligned & Completed character sets** in `models/` (**580 non-cut approved units, 1,574,370 faces, 42,478 corrected faces**, plus 321 body/outfit units and 107 glove/boot units with completed `label_review` runs).

---

## 1. Empirical Diagnosis from the 40 Aligned/Completed Sets

Excluding `chain_mail_05` (11,224 ring-wall fixes made before `chain_rings.py` was added to `full_pass.py`), the remaining **26,401 corrected faces** break down as follows:

### Error Volume & Boundary Locality
| Module | Units | Total Changed | `garment→garment` | `base→garment` | `garment→base` | 1-hop to target role |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `outfit` | 297 | 13,097 | 7,060 (53.9%) | 2,467 (18.8%) | 3,570 (27.3%) | 8,075 (61.7%) |
| `body_armor` | 132 | 11,451 | 9,171 (80.1%) | 1,816 (15.9%) | 464 (4.1%) | 8,716 (76.1%) |
| `right_gauntlet_boot` | 132 | 1,853 | 763 (41.2%) | 1,047 (56.5%) | 43 (2.3%) | 1,448 (78.1%) |

- **Boundaries dominate:** ~73% of all errors lie directly 1-hop adjacent to their true colour, and ~87% lie within 2 hops.
- **Signed dihedral geometry is a massive signal:** Across all 580 units, mislabelled `garment→garment` faces meet their *wrong* neighbour across a **median −39.3° concave crease** (`p25 = −67.5°`) and their *true* neighbour across a **median +17.2° convex fold** (`p75 = +46.4°`).
- **Standard LODs vs Colour LODs (`*c`):**
  - Standard LODs (537 units): **2.81%** changed (39,956 / 1,419,437).
  - Colour LODs (43 units): **1.63%** changed (2,522 / 154,933). `garment→garment` drops sharply (~10 faces/unit), **but `base→garment` spikes to 1,889 faces** (~44/unit), driven by `wearcut`'s hard `BARE_COST = 1.2` forcing extended sleeves/knee-cops to `base` (`label_source = prior`).

### Current Claude `label_review` Post-Mortem (Excluding `chain_mail_05`)
- **Body / outfit (310 reviewed units):** 22,059 initial errors → agent changed 18,038 (**16,855 kept, 1,183 broken** → 93.4% precision) → **6,285 remaining manual edits** (**71.5% net error reduction**).
- **Gloves / boots (107 reviewed units):** 1,737 initial errors → agent changed 934 (**914 kept, 20 broken** → 97.9% precision) → **843 remaining manual edits** (**51.5% net error reduction**).
- **Why 5,102 body/outfit errors were missed by `label_review`:**
  1. **35.9% (`1,834`) were never in any suspect patch** (`weights.json` is a 23-feature linear logistic regression fitted once on **28 LODs / 4 sets** on Nov 27, missing signed dihedral angles `lod.S`, runner-up texture votes, mirror disagreement, and cross-race disagreement).
  2. **35.4% (`1,804`) were inside a rendered patch that the judge `keep`-ed because the patch was MIXED** (80% of rendered patches containing missed faces are mixed `<80%` error; `apply.py` forces all-or-nothing whole-patch edits and `partial` changes zero faces).
  3. **21.4% (`1,090`) were majority-wrong rendered patches that the judge still `keep`-ed** (flat Workbench renders with `show_cavity=False`, `show_shadows=False`, no clay relief, no source texture).
  4. **3.6% (`186`) were suspect but below the top-N render cutoff.**
  5. **2.2% (`111`) were valid `Lips@100` fixes wrongly reverted by judges.**
  6. **1.3% (`66`) were marked `partial` (flagged only, zero faces changed).**

---

## 2. Specific Codebase Root Causes Identified

1. **RGB Texture-Bleed Creates Phantom Third Roles (`palette.py`, `tools/lowpoly/polygon_materials05.py`):**
   - `TextureSurface.sample()` performs bilinear UV interpolation across texel boundaries, compounding Tripo/Hyper3D's anti-aliased colour edges.
   - In `white_anchor_v2`, linear RGB blends of adjacent roles land directly inside *other* palette classes:
     - `base` (red `#E61923`) + `primary` (green `#19D228`) → 50/50 RGB mix has hue **53°** = **`tertiary` (yellow `#F5DC14`)** with weight `1.0` (`631` errors sit directly on red|green borders).
     - `base` (red) + `secondary` (blue `#1E41EB`) → hue **301°** = **`accent` (magenta `#E119DC`)** with weight `1.0` (`105` errors on red|blue borders).
     - `secondary` (blue) + `tertiary` (yellow), or `primary` (green) + `accent` (magenta) → 50/50 mix has `S ≈ 0.10 < 0.25`, `V ≈ 0.53 > 0.45` → **classified as white anchor `base`** with weight `~0.73` (`88` false bare holes between garment roles).
2. **Graph Smoothing Is Geometry-Blind (`wearcut.py`, `face_labels.py`):**
   - `wearcut.potts_cost()` uses `unary + lam * (deg - nb)` with **zero dihedral/crease weighting**—every 90° plate crease has the same smoothing weight as a flat edge.
   - `face_labels.resolve_faces()` uses **unsigned** `cos(n_a, n_b)^8`, so it cannot distinguish a convex outer lip (`+45°`) from a concave garment|skin crease (`−45°`).
   - `face_labels.py` only enables symmetry pooling for `body_armor`, leaving outfits unpooled even when symmetric.
3. **Colour LODs Only Lock `base` and `tertiary` (`colour_lod.py`):**
   - `PARAMS['crisp_roles'] = ['tertiary']` merges `primary`, `secondary`, and `accent` into one colour-blind reduction region, so triangles still straddle green|blue and green|magenta borders.
   - Colour LODs consume `wearcut/labels.npz`, which does not run `hem_rules` and uses a hard `BARE_COST = 1.2` that overrides clear garment texture on sleeves/knee-cops beyond 4% height (`release_max_dist = 0.08`).
4. **Fragile Post-Hoc Heuristics:**
   - Retroactively testing `hem_rules.py` across all 530 pre-`hem_rules` standard units gives only **59.5% precision** (2,166 fixed vs 1,476 broken—much noisier than its 35-unit calibration).
   - `feature_labels.py` (`studs` spill filter on `studded_leather_09`) overwrote 486 faces on `dwarf_female` 0p2 whose own texture was 100% yellow (`conf=1.0`) back to `primary`, leaving `label_source = 'texture'`.
5. **Claude Judge Is Constrained to a Blind Static Multiple-Choice Quiz (`label_review/`):**
   - `JUDGE_TOOLS = 'Read,Write,Glob,Grep'` prevents zooming, rotating, checking clay/texture renders, splitting mixed patches, fixing `UNCOVERED` problems spotted in overviews, or self-verifying edits.
   - Grouping 3 races × 100 patches per judge causes context overload and skipped overviews.

---

## 3. Core Improvement Tracks (Recommended Path)

### Track 1: Upstream Automatic Labelling Fixes
- **Anti-bleed texture classification (`palette.py`, `polygon_materials05.py`):**
  - Use nearest-neighbour UV lookup + local 3×3 texel gradient downweighting (`w *= exp(-grad / sigma)`).
  - Gate achromatic white-anchor classification (`S < 0.25, V > 0.45`) spatially to anchor body parts (`head.x`, `hand.l`, `foot.l`), preventing blue+yellow / green+magenta blends on the torso from turning into `base`.
  - Infer **active garment roles** per set (from the 4 concept views or high-confidence interior faces) and disable inactive roles during classification so bleed can never synthesize phantom `accent`/`tertiary`.
  - Add an explicit in-between hue bleed veto (downweight yellow pixels whose immediate texel neighbourhood contains both saturated red and saturated green; same for magenta between red and blue).
- **Signed-dihedral crease-aware MRF (`face_labels.py`, `wearcut.py`):**
  - Replace unweighted Potts / unsigned `cos^8` with signed-dihedral pairwise weights: low cut cost at concave creases (`S < −25°`), high cut cost across flat (`|S| < 15°`) and convex (`S > +20°`) edges, plus an asymmetric lip potential pulling thin convex-to-outer / concave-to-inner strips onto the outer role.
  - Enable adaptive local symmetry pooling for outfits in `face_labels.py` (excluding `foot.l`/`foot.r` and asymmetric zones).
  - Replace `wearcut.py`'s hard `BARE_COST = 1.2` cliff with a soft prior + crease barrier so extended sleeves and knee-cops stay garment.
  - Guard `feature_labels.py` spill removal so high-confidence yellow texture faces are never stripped.

### Track 2: Learned Mesh-GNN Automatic Relabeller + Calibrated Uncertainty Scorer
- Train a lightweight **3–4 layer Edge-Conditioned Mesh Graph Neural Network (PyTorch)** on the **580 Aligned/Completed units (~1.57M faces)** using leave-one-set-out cross-validation.
- Rich per-face & per-edge features:
  - Texture evidence: full role vote-share vector, confidence, runner-up margin, `label_source`, sample count, mean HSV.
  - Signed geometry: `min/max/mean` signed dihedral angle (`S`) to same-role vs each neighbour role, face area, sliver ratio, multi-scale local relief/curvature, world normal, limb-radial normal, angle to nearest base-body normal, backward/forward raycast shell thickness & hit role (`shell_complete` cues), visibility cosine.
  - Semantic & structural: `body_part`, `module`, `off_body_excess`, mirror partner's role/confidence, and cross-race consensus features.
- **Two calibrated operating points:**
  1. **Auto-relabel (`P(new_role) >= τ_auto`, e.g. 0.90, tuned for ≥95% LOSO precision):** automatically fixes clear boundary/lip/stud/pad/hem errors without touching a human or Claude.
  2. **Uncertainty queue (`τ_review <= P(change) < τ_auto`):** replaces the stale 4-set linear `weights.json` so Claude inspects only genuinely ambiguous faces (eliminating the 35.9% unflagged miss bucket).

### Track 3: Tool-Using Iterative Claude Visual Inspector & Painter
- **1 set-level design pass (`set_design.json`):** One Claude call reads the concept views of `human_male` / `human_female` and writes structured metadata (active roles, piece-to-role map, whether sandals/studs/thin trim/covered crotch are part of the design), shared across all 11 races.
- **3-panel synced renders:** Flat role colours + wireframe | Shaded clay/matcap + cavity + AO (makes rims/lips/openings/studs unmistakable) | High-poly original texture projected on the same camera.
- **Crease-respecting micro-patches:** Split suspect clusters at any dihedral fold `> 20°` and cap at small smooth strips (`<= 6–8` faces), eliminating mixed 40-face blobs.
- **Sandboxed interactive paint tool (`agent_tool.py`):** Give Claude (1 race per agent) targeted read/paint/verify commands: `inspect_summary`, `render_region` (arbitrary angle/zoom with numbered face IDs), `paint_faces`, `paint_patch`, `flood_to_crease`, `revert_faces`, `render_diff` (mandatory visual self-check before finalizing), and `finalize`.

### Track 4: Attribute-Guided Colour Decimation & Cross-Race Consensus
- **All-role attribute-guided decimation:** Use `meshopt_simplifyWithAttributes` (already linked in `segment_first.py`) with smoothed per-vertex role probability vectors—or lock all active colour boundaries cleanly in `colour_lod.py`—so LOD edges follow *every* garment|garment and skin|garment border, eliminating sawtooth boundaries and manual knife cuts.
- **Cross-race consensus & 1-to-10 transfer:** Map all 11 races of a set into canonical body-part coordinates `(body_part, bone_t, limb_azimuth)` to compute cross-race role agreement, flag single-race outliers automatically, and optionally project one verified race's edits onto the other 10 as a soft MRF prior.

---

## 4. Alternative Strategies (Fundamentally Different Paradigms)

Beyond the 4-phase plan above, these alternative strategies are documented for future evaluation or hybrid use:

### Alternative A: Direct 2D Concept-View Projection (Bypassing Tripo's Blurred Texture)
- **Idea:** Instead of relying solely on Tripo/Hyper3D's baked 2K UV texture (which blurs, shades, and bleeds), align each of the 4 crisp 2D concept views (`front`, `back`, `front_three_quarter`, `back_three_quarter`) to the generated 3D mesh via a fast 6-DoF silhouette IoU optimization per camera, then project 3D surface samples directly into the 4 clean RGBA PNGs with z-buffer occlusion.
- **Pros:** Zero Tripo texture baking bleed or shading distortion on visible surfaces; crisp ground-truth role colours directly from the concept art.
- **Cons:** Tripo/Hyper3D geometry often differs slightly in pose/silhouette/proportions from the 2D views (especially sleeves, skirts, asymmetrical limbs), so rigid 6-DoF camera fitting still has local parallax offsets and requires a non-rigid 2D optical-flow/TPS warp per view, and occluded regions (armpits, crotch, inner cuffs) still need 3D fallback.
- **Best use:** As a high-weight *additional* evidence channel (especially for active-role detection and flat torso/chest/back panels), fused with Tripo's texture and signed-dihedral MRF.

### Alternative B: 2D Render-Space Semantic Segmentation (SAM2 / VLM Masks) → Face-ID Back-Projection
- **Idea:** Render 10–14 canonical views (including top-down shoulders, bottom-up crotch/hems, and zoomed cuff rings) as synced `(flat_role, shaded_clay, source_texture, face_id_buffer)` quadruplets. Run a 2D segmentation model (e.g. SAM2 prompted by high-confidence interior role seeds on the clay+texture image, or a VLM producing 2D boundary corrections) to generate crisp 2D role masks per view, then vote back onto 3D faces via the 24-bit face-ID buffer and solve a final 3D MRF.
- **Pros:** 2D foundation models (SAM2, multimodal VLMs) are much stronger at segmenting 2D pixels ("this is the cuff rim, that is the arm") than reasoning over 3D triangle indices; naturally respects visual silhouettes and clay edges.
- **Cons:** Requires GPU/SAM2 runtime (this PC currently has CPU-only PyTorch, though Colab GPU is available); thin occlusions and grazing faces can suffer 2D raster aliasing unless rendered at high resolution with multi-view fusion.
- **Best use:** As a strong upgrade to the Phase 2 automatic pre-pass (or running on Colab alongside layer builds) if pure 3D Mesh-GNN plateaus on complex soft outfits/sandals.

### Alternative C: Medium-Resolution Pre-Decimation Mesh Labelling (20k–40k Faces)
- **Idea:** High-poly meshes (`0.5M–1M` faces) are expensive for rich geometric features (raycasting, multi-hop GNNs, alpha-expansion), while final LODs (`0.4%` = 1k–3k faces) are too coarse—triangles already straddle borders. Introduce an intermediate **~25k-face** geometry-preserving proxy mesh where anti-bleed classification + signed-dihedral MRF + Mesh-GNN run in ~1–2 seconds, then decimate *from* that cleanly labelled 25k mesh to `0.4%`/`0.2%`/`0.1%` with attribute-guided QEM.
- **Pros:** Fast enough for rich 3D features & GNN inference while having ~10× finer boundary resolution than the final LOD, so borders snap cleanly to real creases *before* decimation.
- **Cons:** Adds an extra intermediate mesh representation; edits on existing standard LODs still need LOD-level tooling.
- **Best use:** Natural companion to Phase 4 attribute-guided decimation for all *new* conversions.

### Alternative D: Differentiable Texture-to-Geometry Boundary Alignment (Optimal Transport / Active Contours on Mesh)
- **Idea:** Treat Tripo's texture-vs-geometry offset explicitly as a small tangent-space warp field `δ(x)` on the surface: optimize a smooth tangent displacement field (bounded to ≤10 mm) that aligns texture-colour gradient ridges with 3D geometric curvature/crease ridges before sampling texture roles.
- **Pros:** Directly models the physical failure mode of Tripo/Hyper3D (texture shifted a few millimetres relative to relief—studs, straps, hems, cuffs) without arbitrary heuristics.
- **Cons:** Flat painted trim (like `leather_14`) has no geometric crease, so regularization must prevent warping flat regions; tricky to tune across both sharp plate and smooth cloth.
- **Best use:** Targeted pre-pass for high-relief sets (plate, studded leather, belts/straps).

### Alternative E: Human-in-the-Loop "1-Race-Teaches-10" Active Transfer
- **Idea:** On sets with unusual artistic conventions (custom crotch coverage, custom trim colours, unusual sandals), either Claude or the user perfects **one reference race** (`human_male`, or `human_male` + `human_female`), and a canonical body-part + geodesic-descriptor matcher transfers those exact boundary decisions as a strong unary prior to the other 10 races before their final MRF/review pass.
- **Pros:** Cuts manual/agent work by up to 10× on non-standard sets while enforcing cross-race design consistency automatically.
- **Cons:** Race proportions differ markedly (`gnome_female` has no legs; `orc_male` has huge shoulders; `dwarf` has squat torsos), so transfer must happen in normalized bone-relative coordinates with local crease snapping rather than raw XYZ.
- **Best use:** Built directly atop Phase 4's cross-race canonical coordinate mapping.

### Alternative F: Automated Mesh-Cut ("Auto-Knife") Along High-Poly Colour Borders on Existing Standard LODs
- **Idea:** On already-converted standard LODs where a single triangle spans a crisp skin|clothing or trim border (what currently forces manual Knife cuts), intersect the LOD triangle with the high-poly smoothed colour iso-contour and emit valid schema-2 `mesh_cuts.py` ops automatically!
- **Pros:** Gives clean, knife-cut-quality borders even on legacy standard LODs without rewriting immutable GLBs.
- **Cons:** `mesh_cuts.py` ops are planar chords and `label_review` currently skips cut meshes (`409 cuts`); Phase 4 attribute-guided decimation is cleaner for new conversions.
