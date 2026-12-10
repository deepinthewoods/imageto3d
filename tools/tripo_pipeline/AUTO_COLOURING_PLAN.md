# Character Auto-Colouring & AI Review: 4-Phase Implementation Plan

**Date:** 2026-12-06  
**Companion document:** `tools/tripo_pipeline/AUTO_COLOURING_SUGGESTIONS.md`  
**Goal:** Dramatically improve automatic character face colouring (especially at clothing↔skin and clothing↔clothing boundaries) and upgrade the hands-off Claude review pass so most units need little or no manual repainting.

---

## Ground Rules & Pipeline Invariants

1. **Never rewrite existing conversions in `models/`:** Existing GLBs and `_colors.npz` files are immutable (user paint is keyed to GLB `sha256`). Upstream pipeline changes apply to *new* conversions (or opt-in rebuilds/experiments), and all benchmarks run read-only against `models/` writing outputs under `.codex_jobs/` or `experiments/`.
2. **Never approve, reject, unapprove, release, trash, or restore sets on the user's behalf.**
3. **User edits always win:** Any automatic or agent-driven edit pass writes through the app's `/api/v2/label_edits` contract (or dry-run draft files) and never overwrites a face the user painted or painted `remove`.
4. **Backwards-compatible defaults & feature flags:** Every phase is verified with unit tests and leave-one-set-out (LOSO) benchmarks across the 40 Aligned/Completed character sets before being enabled by default.
5. **Do not touch running app daemons** (`server.py --manage-services`, supervisor, view runner, convert worker).

---

## Phase 1: Upstream Automatic Labelling Fixes

**Objective:** Eliminate systematic texture-bleed false colours, replace geometry-blind smoothing with signed-dihedral crease-aware MRF labelling, fix colour-LOD `base` over-forcing, and guard destructive spill stripping.

### Deliverables
1. **Anti-bleed palette & texture sampling**
   - `tools/tripo_pipeline/palette.py`:
     - Add `active_roles` filtering (`classify(colors, active_roles=None, anchor_allowed=None)`): inactive garment roles are masked out so RGB blends can never fabricate phantom `accent`/`tertiary`.
     - Add spatial `anchor_allowed` gating for `white_anchor_v2` achromatic anchors: grey/white blends (`S < 0.25, V > 0.45`) only classify as `base` anchor on/near anchor parts (`head.x`, `hand.l`, `foot.l`), not on torso/skirt garment boundaries (blue+yellow or green+magenta blends).
     - Add `bleed_veto()` helper for 2D texture/face evidence: downweights yellow (`tertiary`) samples on red+green transitions and magenta (`accent`) samples on red+blue transitions when not supported by a saturated core.
   - `tools/lowpoly/polygon_materials05.py`:
     - Support `sample(points, filter_mode='bilinear'|'nearest', gradient_sigma=None)` so `reduce_model.py` can sample nearest-neighbour texels and downweight high-gradient UV boundary texels (keeping legacy signature/default backwards-compatible).
2. **Signed-dihedral crease-aware MRF & lip potential**
   - `tools/tripo_pipeline/face_labels.py`:
     - Add signed dihedral angle computation `edge_dihedrals(v, f, a, b)` (`+` convex, `−` concave).
     - Upgrade `resolve_faces()` edge weights from unsigned `cos^8` to **signed-dihedral crease-aware weights** (high weight across flat/convex edges, low cut cost across sharp concave creases) + an optional **asymmetric lip term** that pulls thin convex-to-outer / concave-to-inner boundary faces onto the outer role.
     - Add local symmetry pooling support for `outfit` modules (respecting bare anchor `foot.l`/`foot.r` and local well-seen disagreement, mirroring `wearcut.pool_evidence`).
   - `tools/tripo_pipeline/wearcut.py`:
     - Upgrade `potts_cost()` to accept signed dihedral edge weights (instead of uniform weight `1.0` across all edges), so colour boundaries snap to 3D creases at high-poly scale.
     - Soften `wearcut`'s hard `BARE_COST = 1.2` cliff (use soft bare cost + larger/crease-aware `release_prior` in `colour_lod.py`) so extended sleeves and knee-cops are not forced to `base` on colour LODs.
   - `tools/tripo_pipeline/feature_labels.py`:
     - Guard spill stripping so faces with high-confidence saturated tertiary texture are never overwritten to `primary`.
   - `tools/tripo_pipeline/reduce_model.py`:
     - Wire anti-bleed sampling, spatial anchor gating, and active-role inference (configurable via `config.json` `labelling_v2`, enabled for new conversions once validated).
3. **Offline Benchmark & Unit Tests**
   - `tools/tripo_pipeline/test_phase1_colouring.py`: Unit tests for RGB-bleed veto, spatial anchor gating, signed-dihedral MRF, lip snapping, and `wearcut` crease-aware Potts.
   - `tools/tripo_pipeline/label_review/bench_phase1.py`: Read-only benchmark comparing original vs Phase-1 MRF/bleed-fix relabelling on the 580 aligned units.

### Acceptance Criteria
- Unit tests pass (`pytest`).
- Synthetic tests prove red+green≠yellow, red+blue≠magenta, blue+yellow≠base on non-anchor parts, and convex lip strips snap to outer colour across concave grooves.
- Read-only benchmark demonstrates net error reduction on the aligned dataset without breaking existing `test_wearcut.py`, `test_hem_rules.py`, or `test_colour_lod.py`.

---

## Phase 2: Learned Mesh-GNN Automatic Relabeller & Uncertainty Scorer

**Objective:** Leverage all 40 Aligned/Completed sets (~580 units, ~1.57M faces) to train a compact, fast CPU PyTorch Mesh-GNN that (a) auto-fixes high-confidence errors before Claude review and (b) replaces the stale 4-set linear `weights.json` with calibrated per-face uncertainty.

### Deliverables
1. **Rich Mesh & Evidence Feature Extractor (`tools/tripo_pipeline/label_review/mesh_features.py`)**
   - Per-face features (~45–55 dims, computed in <0.5s/LOD):
     - Current role one-hot, texture vote shares for all roles, texture confidence, own-role share, best-other-role share, margin, `label_source` one-hot, log sample count, mean HSV.
     - Signed dihedral summary to **same-role** vs **each neighbour role** (`min`, `max`, `mean`, length-weighted convex/concave border share), tooth & sawtooth indicators, smooth-component area share (`skin_continues`, `walled_off`), boundary edge fraction.
     - Local geometry: normalized height `(y, y^2)`, outward normal `(nx, ny, nz)`, `down` / `side_in`, radial outwardness on limbs, log relative area, sliver ratio, multi-scale local relief/height over smoothed surface (stud/ring/ridge cue), backward/forward raycast shell thickness & opposite-wall role (`shell_complete` cues!).
     - Semantic & structural: `body_part` group one-hot, `module` one-hot, `off_body_excess`, `wear_prior`, **mirror-partner current role & texture vote shares**, and optional **cross-race canonical consensus** (wired in Phase 4).
   - Per-edge features for message passing: signed dihedral angle `sin/cos/raw`, edge length / height, same-role flag, boundary flag.
2. **Edge-Conditioned Mesh-GNN Model (`tools/tripo_pipeline/label_review/gnn_relabeller.py`)**
   - Compact 3-layer residual Edge-Conditioned GNN (`hidden=64` or `96`, ~40k–80k parameters) outputting calibrated per-face logits over `['base', 'primary', 'secondary', 'tertiary', 'accent']` + residual skip from current role.
   - Focal / class-balanced loss focusing capacity on boundary and changed faces while preserving ≥99.5% stability on unchanged faces.
   - Strict **Leave-One-Set-Out (LOSO) / GroupKFold-by-Set cross-validation** across all non-cut Aligned/Completed character sets (excluding `chain_mail_05` or treating chain-mail cleanly via module/set feature).
   - Calibration (temperature scaling) so predicted `P(new_role)` directly tracks empirical precision.
   - CLI:
     - `train` — build cached feature dataset under `.codex_jobs/label_review/_gnn_cache/`, run K-fold group-by-set CV, log precision/recall curves at multiple confidence thresholds, and train final checkpoint `tools/tripo_pipeline/label_review/models/mesh_gnn_v1.pt`.
     - `predict` — fast CPU inference (<100ms/LOD) returning `probs (N, K)`, `auto_edits {face: role}` above `auto_threshold`, and per-face `suspicion = 1 - P(current_role)` for Phase 3.
3. **Integration with `suspects.py`**
   - Allow `suspects.py` to use `gnn_relabeller` as the basis (auto-applying high-confidence GNN fixes where precision ≥95% in CV, with auto-changed faces reviewable like Lips) and using GNN uncertainty for ranking/candidate generation, falling back cleanly to `weights.json` if disabled or unavailable.

### Acceptance Criteria
- Strict group-by-set CV (no set ever leaks between train and val) beats both `Lips@100` alone and `weights.json` on AUC, recall@top-10%, and net error reduction.
- Calibrated auto-apply threshold achieves **≥93–95% face precision** on held-out sets while fixing a substantial share of errors before any LLM call.
- Inference runs in `<0.5s` per LOD on CPU with zero GPU requirement.

---

## Phase 3: Tool-Using Iterative Claude Visual Inspector & Painter

**Objective:** Replace the blind, all-or-nothing static patch quiz with a tool-using Claude agent that sees flat + clay + texture views, edits at face/micro-patch granularity, fixes issues it spots anywhere on the model, and visually verifies its own edits.

### Deliverables
1. **Set-Level Design Specification (`tools/tripo_pipeline/label_review/set_design.py`)**
   - Reads the 4 concept views of representative race(s) (`human_male` / `human_female`, or first available) and runs 1 headless Claude call to emit `.codex_jobs/label_review/<set>/set_design.json`:
     - `active_roles`: list of garment roles genuinely present in the design.
     - `piece_roles`: brief mapping of garment pieces to roles.
     - `features`: `{has_studs, stud_role, has_thin_trim, trim_role, open_sandals, crotch_covered, chain_mail}`.
     - `notes`: concise per-set guidance injected into every race's judge prompt.
2. **3-Panel Synced Renderer + Face-ID Overlay (`render_blender.py`, `render.py`)**
   - Upgrade `render_blender.py` to support:
     - `mode = "flat"` (flat role colours + optional wireframe),
     - `mode = "clay"` (neutral light-grey matcap/studio lighting with **cavity + AO enabled** so creases, lips, rims, openings, and stud domes pop out cleanly),
     - `mode = "texture"` (loads high-poly `source.glb` texture when present beside `reduced/`, rendered from the exact same camera!),
     - `label_faces = True` (projects visible face centroids onto the tile and draws crisp face-ID tags so Claude can address exact triangles).
3. **Crease-Respecting Micro-Patches (`suspects.py`)**
   - Add `micro_patches()` mode: split suspect regions at any dihedral fold `> 20°` (never joining across sharp creases or opposite sides of a rim) and cap at `<= 8` faces per micro-patch (no more 40-face mixed blobs!).
   - Rank by Mesh-GNN uncertainty + opening/cuff/underside priority.
4. **Sandboxed Agent Tool CLI (`tools/tripo_pipeline/label_review/agent_tool.py`)**
   - Stateful per-unit draft workspace (`.codex_jobs/label_review/<set>/.../draft.json`—never modifies GLBs, never writes directly to `models/`, never overrides user-edited faces):
     - `status` — show unit summary, `set_design.json`, GNN auto-changes, and top uncertain micro-patches.
     - `render_view` — render custom or preset views (`front`, `back`, `below`, `cuff_arm`, `cuff_leg`, or `--face <id>` / `--patch <id>` with `--zoom`, `--azim`, `--elev`, `--label-faces`) in 3-panel mode (`flat | clay | texture`).
     - `paint_faces --faces 12,13,14 --role secondary --reason "..."` — exact face-level painting.
     - `paint_patch --patch 5 --role base --reason "..."` — paint an atomic micro-patch.
     - `flood_to_crease --seed 42 --role primary --crease-deg 30 --max-faces 25` — geometrically constrained flood fill stopping at creases.
     - `revert_faces --faces ...` — restore faces to original or pre-GNN labels.
     - `render_diff` — render close-up before/after sheets of every region modified in the draft so Claude visually inspects and corrects any mistake before finishing.
     - `finalize` — validate draft (allowed roles, face bounds, user-edit protection) and export standard `decisions_v2.json` compatible with `apply.py` → `/api/v2/label_edits`.
5. **Orchestrator & Prompts (`judge_prompts.py`, `full_pass.py`)**
   - Add `--engine v2` (and keep `v1` available as fallback):
     - Runs `set_design.py` once per set.
     - Runs Phase-2 Mesh-GNN pre-pass per unit.
     - Launches 1 focused Claude agent per race (parallelized up to `--judges`) with `Bash` restricted strictly to calling `agent_tool.py` + `Read` for viewing PNGs (or explicit tool prompt + validation in `apply.py`).
     - Mandatory workflow in prompt: inspect overview + 3-panel uncertain zones → fix micro-patches & any visible errors → call `render_diff` → self-verify & fix regressions → `finalize`.
     - `apply.py` learns to apply `decisions_v2.json` through `/api/v2/label_edits` with full optimistic concurrency and user-edit protection.

### Acceptance Criteria
- Unit tests cover every `agent_tool.py` command (`paint_faces`, `flood_to_crease`, `revert_faces`, `finalize`, user-edit immutability, `decisions_v2.json` apply path) and 3-panel `render_blender.py` spec generation.
- Dry-run test on held-out Aligned units verifies end-to-end rendering (flat + clay + texture + face IDs), draft mutations, and diff sheets cleanly without touching `models/`.

---

## Phase 4: Attribute-Guided Colour Decimation & Cross-Race Consensus

**Objective:** Align LOD triangle edges cleanly with *all* active colour boundaries during decimation and exploit the 11-race set structure for automatic outlier detection and cross-race label propagation.

### Deliverables
1. **Cross-Race Canonical Coordinate Mapping & Consensus (`tools/tripo_pipeline/cross_race.py`)**
   - Maps every face of every race in a set into a shared race-invariant coordinate `(body_part, bone_t, limb_azimuth, normal_radial)` derived from `parts.npz` / `body_part_glb_order`.
   - Computes per-face **cross-race role consensus** (weighted vote across the other races of the same set) and **outlier score** (flags single-race glitches like a stray yellow belt panel or red knee back).
   - Provides **1-race-to-N transfer (`transfer_labels`)**: projects one verified race's labels onto the other races of the set as a soft prior snapped to each race's own creases via Phase-1 signed-dihedral MRF.
   - Feeds cross-race consensus features back into Phase-2 GNN and Phase-3 `agent_tool.py status`.
2. **All-Role Attribute-Guided Decimation (`tools/tripo_pipeline/colour_lod.py`, `tools/tripo_pipeline/segment_first.py`)**
   - Add `attr_qem` simplification mode using `meshopt_simplifyWithAttributes` with smoothed per-vertex role probability channels as weighted vertex attributes (plus optional `crisp_roles='all_active'` locking all active garment borders above a minimum area share).
   - Compare border mixing, triangle count, open/pinched edges, and face-label accuracy against existing `0p4` and `0p4c` (`crisp_roles=['tertiary']`) on held-out modules (writing strictly to scratch/trial output directories via `--out-dir`).

### Acceptance Criteria
- `test_cross_race.py` verifies race-to-race coordinate mapping, outlier detection, and 1-to-N label transfer across different body proportions (human, dwarf, elf, halfling, orc, gnome).
- `colour_lod.py --out-dir <trial>` produces valid, manifold, winding-clean GLBs with markedly lower border mixing across `primary`/`secondary`/`accent` boundaries as well as `base`/`tertiary`.
