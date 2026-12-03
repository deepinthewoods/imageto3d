"""LOD level ids shared by the pipeline and the preview app (no heavy imports; safe in Blender and plain python).

Standard levels (`0p4`, `0p2`, `0p1`) are made by every conversion (`reduce_model.py`): error 0.4 / 0.2 / 0.1 % of the normalised height.
Colour levels (`0p8c`, `0p4c`, `0p2c`, `0p1c`, user request 2026-11-29; `0p8c` = 0.8 %, a colour-only level with no standard twin) are made by every NEW
conversion as well, right after the reduction (user decision 2026-11-29; `colour_lod.py`, run by convert_job.py or the Colab CPU runner;
never a reason for a conversion to fail). Modules converted before that have none until the 3D tab's Colour LODs button makes them (lane
`colour_lod`, also the way to rebuild them). Same error as their standard level, but the geometry follows the garment colour borders
(the high-poly mesh is cut along every colour border first, then each colour region is reduced with the shared borders kept).
Their files sit beside the standard ones in `reduced/` with the same names (`lod_error_<lv>.glb`, `lod_error_<lv>_colors.npz`,
`lod_error_<lv>__wearable.glb`); their per-level record is `reduced/colour_lods.json` (`levels.<lv>`), never `reduced/manifest.json`
(the layer fingerprint hashes the manifest, so writing it would make every approved build stale).

A module is complete ("reduced") with the standard levels alone (a failed or switched-off colour step changes nothing there); colour
levels are listed only where their GLB exists.
"""
import json
from pathlib import Path

STANDARD = ('0p4', '0p2', '0p1')
COLOUR = ('0p8c', '0p4c', '0p2c', '0p1c')
ALL = STANDARD + COLOUR
FRACTION = {'0p8': .008, '0p4': .004, '0p2': .002, '0p1': .001}   # '0p8' only as the base of the colour level 0p8c
COLOUR_SUFFIX = 'c'
COLOUR_RECORD = 'colour_lods.json'


def is_colour(lv):
    return lv in COLOUR


def is_valid(lv):
    return lv in ALL


def base_level(lv):
    """'0p2c' -> '0p2'; a standard level is its own base. KeyError for an unknown id."""
    if lv in STANDARD:
        return lv
    if lv in COLOUR:
        return lv[:-len(COLOUR_SUFFIX)]
    raise KeyError(f'unknown LOD level {lv!r}')


def fraction(lv):
    """Error fraction of the normalised height (0p2 and 0p2c -> 0.002)."""
    return FRACTION[base_level(lv)]


def colour_of(lv):
    """'0p2' -> '0p2c'."""
    return base_level(lv) + COLOUR_SUFFIX


def label(lv):
    """Menu text: '0p2' -> '0.2%', '0p2c' -> '0.2C'."""
    b = base_level(lv).replace('p', '.')
    return b + 'C' if is_colour(lv) else b + '%'


def order(levels):
    """Display order: 0p8c, 0p4, 0p4c, 0p2, 0p2c, 0p1, 0p1c (unknown ids last, as given)."""
    rank = {lv: i for i, lv in enumerate(('0p8c', '0p4', '0p4c', '0p2', '0p2c', '0p1', '0p1c'))}
    return sorted(levels, key=lambda lv: rank.get(lv, len(rank)))


def colour_record(reduced_dir):
    """The parsed `reduced/colour_lods.json`, or {} when absent / unreadable."""
    p = Path(reduced_dir) / COLOUR_RECORD
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def level_info(reduced_dir, lv):
    """The per-level record: `manifest.json` levels.<lv> for a standard level, `colour_lods.json` levels.<lv> for a colour one."""
    reduced_dir = Path(reduced_dir)
    if is_colour(lv):
        return (colour_record(reduced_dir).get('levels') or {}).get(lv) or {}
    try:
        m = json.loads((reduced_dir / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return (m.get('levels') or {}).get(lv) or {}


def present(reduced_dir, levels=ALL):
    """The levels whose labelled GLB exists, in display order."""
    reduced_dir = Path(reduced_dir)
    return order([lv for lv in levels if (reduced_dir / f'lod_error_{lv}.glb').is_file()])
