"""Unit tests for Phase 1 upstream automatic colouring improvements (palette anti-bleed, signed-dihedral MRF, lip snapping, wearcut crease Potts)."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import face_labels as fl  # noqa: E402
from palette import Palette, swatch_rgb  # noqa: E402
import wearcut as wc  # noqa: E402


def _white_palette() -> Palette:
    return Palette({
        'scheme': 'white_anchor_v2',
        'base': {'name': 'body_red', 'hex': '#E61923'},
        'anchors': {'kind': 'achromatic', 'hex': '#EDEDED', 'parts': ['head', 'left_hand', 'left_foot']},
        'garments': [
            {'role': 'primary', 'hex': '#19D228'},
            {'role': 'secondary', 'hex': '#1E41EB'},
            {'role': 'tertiary', 'hex': '#F5DC14'},
            {'role': 'accent', 'hex': '#E119DC'},
        ],
    })


def test_palette_bleed_pairs_detected():
    pal = _white_palette()
    pairs = pal.bleed_pairs()
    # Red (0) + Green (1) -> Yellow (3); Red (0) + Blue (2) -> Magenta (4); Blue (2) + Yellow (3) -> Base anchor (0)
    assert (3, 0, 1) in pairs
    assert (4, 0, 2) in pairs
    assert (0, 2, 3) in pairs
    assert (0, 1, 4) in pairs


def test_palette_anchor_gating_prevents_blue_yellow_false_base():
    pal = _white_palette()
    blue = swatch_rgb('#1E41EB')
    yellow = swatch_rgb('#F5DC14')
    mix = 0.5 * (blue + yellow)
    # Without gating: achromatic rule calls blue+yellow blend `base` (0)
    r_old, w_old = pal.classify(mix[None, :])
    assert int(r_old[0]) == 0 and w_old[0] > 0.5
    # With anchor_allowed=False (torso / garment interior): NOT classified as base!
    r_new, w_new = pal.classify(mix[None, :], anchor_allowed=np.array([False]))
    assert int(r_new[0]) == pal.unusable and w_new[0] == 0.0
    # With anchor_allowed=True (head / left hand / left foot): still base anchor
    r_head, w_head = pal.classify(mix[None, :], anchor_allowed=np.array([True]))
    assert int(r_head[0]) == 0 and w_head[0] > 0.5


def test_palette_active_roles_suppresses_phantom_bleed():
    pal = _white_palette()
    red = swatch_rgb('#E61923')
    green = swatch_rgb('#19D228')
    blue = swatch_rgb('#1E41EB')
    mix_rg = 0.5 * (red + green)   # looks yellow (tertiary)
    mix_rb = 0.5 * (red + blue)    # looks magenta (accent)
    pts = np.vstack([red, green, blue, mix_rg, mix_rb])
    # Without active_roles: mix_rg -> tertiary (3), mix_rb -> accent (4)
    r_all, _ = pal.classify(pts)
    assert list(r_all) == [0, 1, 2, 3, 4]
    # With active_roles=('primary', 'secondary'): phantom tertiary & accent become unusable
    r_act, w_act = pal.classify(pts, active_roles=('primary', 'secondary'))
    assert list(r_act[:3]) == [0, 1, 2]
    assert r_act[3] == pal.unusable and w_act[3] == 0.0
    assert r_act[4] == pal.unusable and w_act[4] == 0.0


def test_detect_active_roles():
    pal = _white_palette()
    # 99% green + blue, 0.2% stray yellow bleed -> detects only primary, secondary
    g = np.tile(swatch_rgb('#19D228'), (500, 1))
    b = np.tile(swatch_rgb('#1E41EB'), (400, 1))
    y = np.tile(swatch_rgb('#F5DC14'), (2, 1))
    act = pal.detect_active_roles(np.vstack([g, b, y]), min_share=0.01)
    assert act == ['primary', 'secondary']


def test_signed_dihedrals_and_edge_weights():
    # Three-strip step: outer plate (z=1) -> vertical lip (x=1, z=1..0) -> inner plate (z=0)
    # Convex edge at x=1, z=1 (+90 deg); concave groove at x=1, z=0 (-90 deg)
    v = np.array([
        [0., 0., 1.], [1., 0., 1.], [1., 1., 1.], [0., 1., 1.],   # outer top (0,1,2,3)
        [1., 0., 0.], [1., 1., 0.],                               # bottom of lip (4,5)
        [2., 0., 0.], [2., 1., 0.],                               # inner plate (6,7)
    ])
    # Outward normals: outer top +Z, lip +X, inner plate +Z
    f = np.array([
        [0, 1, 2], [0, 2, 3],     # faces 0,1: outer top (+Z)
        [1, 4, 5], [1, 5, 2],     # faces 2,3: lip (+X)
        [4, 6, 7], [4, 7, 5],     # faces 4,5: inner plate (+Z)
    ])
    a, b = fl.face_adjacency(f)
    s = fl.signed_dihedrals(v, f, a, b)
    edge_s = {(int(x), int(y)): float(ang) for x, y, ang in zip(a, b, s)}
    edge_s.update({(y, x): ang for (x, y), ang in list(edge_s.items())})
    # Flat pair (0, 1): ~0 deg
    assert abs(edge_s[(0, 1)]) < 1e-3
    # Convex corner (outer 0/1 to lip 3): +90 deg
    assert edge_s[(0, 3)] > 85.0
    # Concave groove (lip 2 to inner 5): -90 deg
    assert edge_s[(2, 5)] < -85.0
    # Signed edge weights: flat=1.0, convex >= 0.45, concave ~= 0.02
    w_flat = fl.signed_edge_weights(np.array([0.0]))[0]
    w_conv = fl.signed_edge_weights(np.array([90.0]))[0]
    w_conc = fl.signed_edge_weights(np.array([-90.0]))[0]
    assert w_flat == 1.0
    assert w_conv >= 0.45
    assert w_conc <= 0.05 and w_conv > 8 * w_conc


def test_resolve_faces_lip_snapping_and_bleed_veto():
    # Step mesh: outer top is primary (1), inner plate is secondary (2),
    # lip faces (2, 3) have weak secondary texture (cameras saw inner colour in the gap)
    v = np.array([
        [0., 0., 1.], [1., 0., 1.], [1., 1., 1.], [0., 1., 1.],
        [1., 0., 0.], [1., 1., 0.],
        [2., 0., 0.], [2., 1., 0.],
    ])
    f = np.array([
        [0, 1, 2], [0, 2, 3],
        [1, 4, 5], [1, 5, 2],
        [4, 6, 7], [4, 7, 5],
    ])
    # 10 samples per face: outer=primary (1) strong, inner=secondary (2) strong, lip=secondary (2) moderate (0.45)
    owner = np.repeat(np.arange(6), 10)
    role = np.array([1]*20 + [2]*20 + [2]*20)
    weight = np.array([1.0]*20 + [0.22]*20 + [1.0]*20)  # lip conf ~0.44
    prior = np.full(6, 0.5)
    lab_old, _, _ = fl.resolve_faces(v, f, owner, role, weight, prior, symmetric=False, garments=2)
    lab_new, _, _ = fl.resolve_faces(v, f, owner, role, weight, prior, symmetric=False, garments=2,
                                     crease_mode='signed', lip_weight=0.65)
    # Legacy unsigned leaves lip as secondary (2); signed + lip pulls lip onto outer primary (1)!
    assert list(lab_old[2:4]) == [2, 2]
    assert list(lab_new[2:4]) == [1, 1]
    # Outer and inner plates untouched
    assert list(lab_new[0:2]) == [1, 1]
    assert list(lab_new[4:6]) == [2, 2]


def test_wearcut_signed_potts_respects_concave_groove():
    v = np.array([
        [0., 0., 1.], [1., 0., 1.], [1., 1., 1.], [0., 1., 1.],
        [1., 0., 0.], [1., 1., 0.],
        [2., 0., 0.], [2., 1., 0.],
    ])
    f = np.array([
        [0, 1, 2], [0, 2, 3],
        [1, 4, 5], [1, 5, 2],
        [4, 6, 7], [4, 7, 5],
    ])
    a, b = fl.face_adjacency(f)
    pairs = np.stack([a, b], 1)
    w = wc.signed_potts_weights(v, f, pairs)
    # Evidence: outer top = 1, lip = 0 (uncertain/unseen), inner = 2
    ev = np.array([
        [0., 1., 0.], [0., 1., 0.],
        [0., 0., 0.], [0., 0., 0.],
        [0., 0., 1.], [0., 0., 1.],
    ])
    lab = wc.potts_cost(ev, pairs, bare_cost=np.zeros(6), edge_weights=w, lam=0.5, iterations=12)
    # Because convex edge to outer (1) has much higher weight than concave groove to inner (2), unseen lip takes 1!
    assert list(lab[2:4]) == [1, 1]
