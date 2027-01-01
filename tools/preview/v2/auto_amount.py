"""The automatic Amount and the worst-fit-first review order of the Aligned tab (user 2026-12-02; DESIGN_PHASE3.md section K).

The layer builder records per slot an INSIDE CURVE (tools/layers/layers.py `inside_curve`, build.json `metrics.inside[slot]`): for the Amount
t = 0, 0.05, ..., 1 the share of the slot's garment surface that lies more than D mm inside the game body, for several depths D. The user: the
Amount is mostly needed when the outfit mesh is too small (gnome outfits are often far too spherical); a little garment inside the body is fine,
pushing everything out looks baggy. So the automatic Amount of a slot is the SMALLEST Amount at which no more than AUTO_SHARE of its garment is
more than AUTO_DEPTH_MM inside the body (100 when none is), rounded UP to ROUND_TO; a group's auto Amount is the maximum over the slots the race
shows in that group. A saved Amount always wins; the auto value is a display default the user asked for (agents never save Amounts).

THE TUNING KNOBS ARE THE THREE CONSTANTS BELOW (the app reads them at start: restart it after a change; no rebuild is needed as long as
AUTO_DEPTH_MM is one of layers.INSIDE_DEPTHS_MM, the depths every build records). Calibration 2026-12-02: see DESIGN_PHASE3.md section K.

The review order's badness of a race = the area-weighted share of the garment of ALL its shown slots that is more than AUTO_DEPTH_MM inside the
body at Amount 0 ABOVE each curve's floor (FROM_FLOOR: what the slider can fix; `race_score`); a set's score is its worst race's.
"""
from __future__ import annotations

import math

AUTO_DEPTH_MM = 10          # garment counts as "inside" when it is more than this deep inside the game body (must be a recorded depth)
AUTO_SHARE = 0.08           # ... and the auto Amount is the smallest one with at most this share of the garment inside (above the floor)
SHOES_DEPTH_MM = 10         # outfit shoes (`shoes` group; recalibrated 2026-12-17 on 51 edited shoes: bias +14.1 -> +0.9, MAE 19.9 -> 13.1)
SHOES_SHARE = 0.15          # ... shoes have smaller area and dedicated shoe_fit/toe_point/sole_level sliders, so 0.08 over-expanded them
ROUND_TO = 5                # the auto Amount is rounded up to a multiple of this (the curve's own step is 5 already)
BOOT_TOPS_DEPTH_MM = 2      # the Boot tops slider (user 2026-12-05, DESIGN_PHASE3.md S): its automatic value is the same rule on the curve of the
                            # boot shaft above the knee along the slider's weight (build.json metrics.boot_top[slot].inside), but at this depth:
                            # there the thigh showing through at all is the fault (must be one of limb_morphs.CURVE_DEPTHS_MM)
BOOT_TOPS_SHARE = 0.04      # recalibrated 2026-12-16 on 41 approved boots (tighter than 0.08: cuts edited MAE 18.5 -> 13.5)
BOOT_TOPS_FALLBACK_DEPTH_MM = 4.0   # fallback when an older knee-high boot has `inside: null` on a bare thigh (colonial_warm_15 human_female)
FROM_FLOOR = True           # count the share ABOVE the curve's own minimum: garment the Amount never moves out (slab inner walls, garment the
                            # morph keeps hidden inside the body, the taper at the rings) does not push the Amount to 100


def _curve(metric: object, depth: int = None) -> list[float] | None:
    """The shares of one slot's inside metric at `depth` (default AUTO_DEPTH_MM), or None when the metric has none (an old build)."""
    depth = AUTO_DEPTH_MM if depth is None else depth
    if not isinstance(metric, dict):
        return None
    curves = metric.get('curves')
    curve = curves.get(str(depth)) if isinstance(curves, dict) else None
    if curve is None and metric.get('depth_mm') == depth:
        curve = metric.get('curve')
    if not isinstance(curve, list) or len(curve) < 2 or not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in curve):
        return None
    return [float(x) for x in curve]


def _units(weight_pct: float, gain: float) -> int:
    """A morph weight (in percent of weight 1) as slider units for a slider with morph gain `gain` (slider 100 = weight `gain`), rounded UP to ROUND_TO."""
    return min(100, int(math.ceil(round(weight_pct / gain, 6) / ROUND_TO) * ROUND_TO))


def slot_auto(metric: object, depth: int = None, share: float = None, gain: float = 1) -> int | None:
    """The auto Amount (0..100) of one slot from its inside metric, or None without a curve. `gain` = the slider's morph gain (catalog.MORPH_GAIN;
    Boot tops 2, user 2026-12-06): the curve is sampled along morph WEIGHT 0..1, so the weight the rule picks is divided by the gain to give the slider
    value (at most 100 / gain: a curve never shows more than weight 1)."""
    curve = _curve(metric, depth)
    if curve is None:
        return None
    share = AUTO_SHARE if share is None else share
    floor = min(curve) if FROM_FLOOR else 0.0
    steps = len(curve) - 1
    for i, value in enumerate(curve):
        if value - floor <= share + 1e-9:
            return _units(i * 100 / steps, gain)
    return _units(100, gain)


def _area(metric: dict) -> float:
    area = metric.get('garment_cm2')
    return float(area) if isinstance(area, (int, float)) and not isinstance(area, bool) and area > 0 else 1.0


def group_auto(metrics: dict, slots: list[str], depth: int = None, share: float = None, gain: float = 1) -> dict | None:
    """`{value, share_at_0, p90_at_0, from_slot}` of the slots one race shows in one Amount group (`metrics` = {slot: inside metric} of the
    builds those slots come from), or None when a slot has no curve (an old build: the app falls back to its DEFAULT_AMOUNT). `value` = the
    largest slot auto Amount (`from_slot` = that slot), `share_at_0` = the area-weighted inside share of the group at Amount 0, `p90_at_0` =
    the largest p90 depth (mm) of the garment inside at Amount 0."""
    if not slots:
        return None
    best, weighted, total, p90 = None, 0.0, 0.0, 0.0
    for slot in slots:
        metric = metrics.get(slot)
        value = slot_auto(metric, depth, share, gain)
        if value is None:
            return None
        if best is None or value > best[0]:
            best = (value, slot)
        area = _area(metric)
        weighted += _curve(metric, depth)[0] * area
        total += area
        p = metric.get('p90_mm')
        if isinstance(p, list) and p and isinstance(p[0], (int, float)):
            p90 = max(p90, float(p[0]))
    return {'value': best[0], 'share_at_0': round(weighted / total, 4), 'p90_at_0': round(p90, 1), 'from_slot': best[1]}


def boot_top_fallback(meta: dict | None, slots: list[str], gain: float = 2) -> dict | None:
    """Fallback auto Boot tops when an existing knee-high boot has `boot_top[slot].inside == None` (built before the cuff `any(1)` fix)
    on a bare thigh: estimates the slider value from `deepest_before_mm` and `move_mm_max` so narrow cuffs under bare thighs flare cleanly."""
    if not isinstance(meta, dict) or not slots:
        return None
    best = None
    for slot in slots:
        st = meta.get(slot)
        if not isinstance(st, dict) or st.get('status') != 'ok':
            continue
        inside_before = st.get('inside_before') or 0
        deepest = st.get('deepest_before_mm') or 0.0
        move_max = st.get('move_mm_max') or 0.0
        if inside_before <= 0 or deepest <= BOOT_TOPS_FALLBACK_DEPTH_MM or move_max <= 0:
            continue
        w = min(1.0, (float(deepest) + 4.0) / max(float(move_max), 1.0))
        val = min(50, _units(w * 100.0, gain))
        if best is None or val > best[0]:
            best = (val, slot, float(deepest))
    if best is None:
        return None
    return {'value': best[0], 'share_at_0': 0.0, 'p90_at_0': round(best[2], 1), 'from_slot': best[1], 'fallback': True}


def race_score(metric_slots: list[dict], depth: int = None, raw: bool = False) -> float | None:
    """The badness of one race (the review order, user 2026-12-02): the area-weighted share at Amount 0 over every slot metric it shows, ABOVE each
    curve's own floor when FROM_FLOOR (the part the Amount slider can fix: consistent with the auto Amount, so a race never reads "inside 40 % ·
    auto 0"); `raw` = the plain share at Amount 0, floors included. None when a slot has no curve."""
    weighted = total = 0.0
    for metric in metric_slots:
        curve = _curve(metric, depth)
        if curve is None:
            return None
        area = _area(metric)
        weighted += (curve[0] - (min(curve) if FROM_FLOOR and not raw else 0.0)) * area
        total += area
    return round(weighted / total, 4) if total else None
