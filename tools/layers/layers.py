"""Swappable LAYERS cut from the generated models (2026-11-24, the user's design).

User: "all we'd be rendering in the game is gloves layer, boots layer, armor layer, and then the head ... each of those layers would contain the
skin colored parts in such a way that they link up seamlessly when we combine different boots and gloves and armors" ... "We need to use the skin
color sections of the outfit mesh and then still have like a stitching stage which joins them together seamlessly with the sliced point".
"I still want the amount slider to change the silhouette to be more in keeping with the base body ... still need to do all the alignment".

A layer is a slice of ONE generated module (aligned on its white anchors as before, shell_slots.load_shell): its garment and its OWN skin. No game
body faces are in a garment layer, so nothing of the base body can poke through it. The seams are the game body's own existing edge loops at
the neck, elbows and knees (the part borders; the same vertices for every layer of a race, and the bare layers end on them already). A layer
keeps WHOLE faces (no slicing) and its edge vertices at a seam are MOVED onto the seam's vertices (merging where several land on one; a triangle
is split only where a seam vertex would be skipped), with the next rows of existing vertices following part of the move: no stitch ribbon
(user 2026-11-24: "move the existing vertices to make them seamless rather than creating a little ribbon of geometry"). Where the generated
model has garment across the seam (a cuff over the elbow) there is no skin to join: that garment overlaps the next layer and is end-capped.

  armour scheme   head (game) + torso (body armour) + lower_arm.r/l (gloves: forearm + hand) + lower_leg.r/l (boots: shin + foot)
  outfit scheme   head (game) + outfit (everything below the neck)
                  or, with separate shoes (user 2026-11-28), one of the two JOINS, both built for every outfit of a race with legs:
                    knee    outfit_above_knee  + lower_leg.r/l (the armour boot seam: shin + foot)
                    ankle   outfit_above_ankle + foot.r/l      (the game body's leg_stretch | foot border)
                  The outfit is generated with footwear on the RIGHT foot only: the right shoe is cut from the module and the left one is its
                  mirror (the armour boots' own mirror step); the generated left shin / foot is not used for the shoe. `join_garment` says
                  which garment is footwear, `shoe_evidence` / `pick_shoes` measure the footwear and pick the default join (see there).
                  Mirror (user 2026-11-29, the 3D tab's None / Left / Right per outfit unit; outfit_mirror.py): with Left / Right the outfit
                  layers are cut from that anatomical half of the module plus its reflection (`mirror_module`: seam welded on the body's
                  plane); the shoes stay the unmirrored right leg's, as above. The HANDS follow the unit's hand join (user 2026-11-29, Left
                  only; Right is the plain half + reflection): Wrist (default) = the outfit layers end at the game body's wrist rings
                  (forearm_stretch | hand) and the right hand, cut from the unmirrored module at that ring, and its mirror are welded into
                  every outfit layer on the ring's vertices (`hand_layers`, `join_hands`); Elbow = the same with the right forearm + hand cut at
                  the elbow rings (arm_stretch | forearm_stretch, the gloves' lower_arm seam); Mirrored = the left half's own hand, no cut.
                  None = nothing changes.
                  Arm fit + hand joins (user 2026-12-03): before anything is cut the generated arms are retargeted onto the game arms
                  (geodiv.fit_outfit_arms); an UNMIRRORED outfit's layers then end at the game body's ELBOW rings and its arm ends are slots of
                  their own (forearm_gen.r/l: elbow to wrist, hand_gen.r/l: below the wrist). The app shows them, or the game's hand.r/l (wrist
                  join) / lower_arm.r/l (elbow join) from the bare layers (the Hands box; `arm_garment`, `pick_hands`, README "Outfit hand joins").
                  Since 2026-12-10 also their reflections for the other side (forearm_gen_fromr.l, hand_gen_fromr.l, forearm_gen_froml.r,
                  hand_gen_froml.r: the app's "Arm ends from" Own / Right / Left).
  bare layers     the game body's own faces of a slot (no gloves / no boots / no shoes / no armour; + hand.r/l since the hand joins)

The Amount morph ('fill'): generated skin inside the game body goes out onto it, then the garment is moved out of the body by one smooth field on
the game body (geodiv.coherent_fill, since 2026-12-02; README "The Amount fill"; FILL_MODE 'legacy' = the old per-vertex geodiv.fill_grouped) and
folds undone (fold guards). Ring vertices never move. For the gnome (SHOULDER_SPLIT_RACES, user 2026-12-03) the outfit layers and the armour torso
write that move as two targets, 'fill' (the rest) and 'fill_shoulders' (the shoulder + neck region), for the app's separate Shoulders slider.

Radial morphs (user 2026-12-05, limb_morphs.py): an armour glove has one more morph target 'glove_size' (slimmer across the arm's bones, never
shorter; the app's Slim gloves slider) and an armour boot / an outfit's knee-join shoe 'boot_top' (the shaft above the knee ring flared out
of the thigh; the Boot tops slider). `module_layers` asks limb_morphs for them after the inside curve; every other layer is unchanged.
Knee size (user 2026-12-05, limb_morphs.py): the torso of a body armour WITH KNEE COPS has the morph target 'knee_cop' (each cop scaled about
its knee joint; the Knee size slider). A module without the knee_cop body part has none.

Production tool (pipeline v2, tools/layers/): moved here from experiments/shell_slots_20261122/ unchanged in what it builds. The per-module API
is `module_layers(module_dir, lod, out_dir)` and `bare_layers(race, out_dir)` below; `build.py` wraps them (fingerprint, atomic publish, CLI).
Writes <out_dir>/<slot>.glb (+ <slot>.json, scenes/<slot>__a0.npz / __a100.npz).

Back faces (user 2026-12-02, backfaces.py): the last step of every module layer turns inside-out pieces and wrongly wound faces the right way and
gives the faces whose back still shows through an opening a BACKING face (the same triangle reversed, 0.5 mm behind, prov 'backing', appended
after every original face), so a game engine that culls back faces shows no holes. The bare layers are the game body's own closed faces: unchanged.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:                                         # `import geodiv` / `import pieces` below, from any cwd
    sys.path.insert(0, str(HERE))
OUT_DIR = None                                                        # where write_layer puts its files (set per build by module_layers / bare_layers)
SEAM_SNAP_MM = 25.0         # an existing vertex this close to a seam (along the body) is MOVED onto it; an edge crossing the seam with no
                            # such vertex at either end is split where it crosses (sparse generated meshes: a 75 cm skin edge must not be dragged)
HEM_SPLIT = True            # select_layer: the layer's own garment vertices on the slot's side of a seam do not count as on it (see there)
SEAM_BAND = 0.8             # a removed/kept skin edge counts as the seam edge of a ring if it lies within this x the ring radius (+ 30 mm)
FOLD_RELAX_ITERS = 30       # after the seam snap: a free vertex of a turned-over triangle goes to the mean of its neighbours, repeated
LIMB_REPLANE_MM = 60.0      # a knee / elbow border straying more than this from flat is re-drawn by the joint plane from the rig
                            # (elf_female: her shin label ran up the outside of the thigh to the hip)
ROW_FRACS = (0.5, 0.2)      # after the seam vertices are moved onto the ring, the next rows of EXISTING vertices follow this much of their
                            # neighbours' move (no new geometry; keeps the row next to the seam from folding)
SKIN_OUT_MM = 1.0
FILL_MODE = 'coherent'      # the Amount fill (2026-12-02, user "New for all"; README "The Amount fill"): 'coherent' = geodiv.coherent_fill (one
                            # smooth field on the game body; its face samples replace the face push, no inflate) with the averaging fold guards
                            # (AVERAGE_FOLD_GUARD); 'legacy' = the fill before it, all of it: geodiv.inflate_to_body + geodiv.fill_grouped + the
                            # face push (LEGACY_FACE_PUSH_ITERS rounds), no averaging guards
AVERAGE_FOLD_GUARD = True   # coherent mode: before every fold_guard and before slider_fold_guard, a turned garment face's corners take the mean
AVERAGE_FOLD_ROUNDS = 30    # move of their turned faces (average_fold_guard), so a face is not pulled back alone and the pieces on it go along
SLIDER_AVERAGE_DEG = 89.0   # ... the angle of the one before slider_fold_guard
PATCH_FOLD_GUARD = True     # coherent mode (2026-12-04, user report: a vertex on the chain_mail_05 gnome chest the Amount slider did not move): the
                            # strict guards (fold_guard, slider_fold_guard) no longer halve a turned face's corners and finally zero them (the
                            # halving cascaded from a few faces at the neck to the chest and left vertices at their Amount 0 place while their
                            # neighbours moved up to 10 cm). Instead (`patch_fold_guard`) the corners + rings around them take the smooth
                            # (harmonic) move of the patch's border, kept only when fewer faces turn (the patch widens up to PATCH_MAX_RINGS);
                            # then a smooth bump scales the move around what still turns by at most max(PATCH_SHRINK), kept only when it helps.
                            # What turns after that is left and reported: a small fold rather than a stuck vertex. Vertices that had no move
                            # before the guard (seam rings, the seam band, garment the fill does not move) stay pinned. False: as before
PATCH_ROUNDS = 8
PATCH_RINGS = 1             # rings around the turned faces' corners in the first round; one more after a rejected round, up to PATCH_MAX_RINGS
PATCH_MAX_RINGS = 3
PATCH_SMOOTH = 40           # Jacobi rounds of the harmonic fill per round
PATCH_SHRINK = (0.25, 0.5, 0.75)   # last resort: the move x (1 - a bump), the bump 1 at the still-turned corners, about 0 two rings out
PATCH_SLIVER_MM = 0.2       # faces thinner than this at Amount 0 (height on their longest edge) are not checked by the patch guards: they cannot
                            # be seen, and their turning (two corners 0.0x mm apart) drove the old cascades
LEGACY_FACE_PUSH_ITERS = 12  # FILL_MODE 'legacy': the face push's rounds
FACE_PUSH_ITERS = 0         # (0 since 2026-12-02: the coherent fill's face samples do it; 12 before) Amount 100: garment FACES are pushed clear of
                            # the base body (low-poly garments: a body point - the sharp knee - can pierce the middle of a big flat face whose
                            # corners are all outside); repeated until nothing pierces
FACE_PUSH_MIN_COS = 0.5     # (b) only: a face more than 60 deg off facing the body has no meaningful footprint along the body normal
FACE_PUSH_POKE_MM = 30.0    # (b) only: a body point counts as poking through a face when it is at most this far in front of it (a knee tip
                            # through a cuff); a tilted knee plate 'in front' of a knee point 7 cm away was shoved 7 cm
FACE_PUSH_SEAM_MM = 80.0    # the face push only acts where the base body can show next to the layer: garment faces within this of a seam, or
                            # past a seam in the neighbour's section (a boot top over the thigh). Inside its own section the base body is never
                            # drawn, and pushing there (crotch, toes) along a sideways body normal made flaps and spikes
FACE_PUSH_SPREAD = 4        # each round's pushes spread this many vertex rings over the layer (a vertex takes its neighbours' mean push when
                            # that is larger): patches move out together as a bulge; single vertices dragged out on a thin plate made spikes
FACE_PUSH_REACH_MM = 80.0   # a body point up to this far in front of a garment face counts as piercing it
LAYER_GUARD = False         # pieces.fill_layer_guard (a move stops short of another garment surface): off, user 2026-11-24 ('we don't need that guard')
INFLATE_LAYERS = False      # (False since 2026-12-02: the coherent fill lifts a slim layer by its own smooth field; FILL_MODE 'legacy' turns it
                            # back on) Amount 100 starts with geodiv.inflate_to_body for a layer generated far too slim (the deepest 5 % of its
                            # garment more than INFLATE_TRIGGER_MM inside the body: the gnome): a smooth widening from the body axis. Without it
                            # the old vertex push moved gnome torsos up to 15 cm point by point and tore them into spikes.
LINE_SNAP_MM = 0.0          # OFF 2026-11-25 (made overlapping faces on seam edges: up to 3 points put on one ring edge; the body strip now gives
                            # the seam its shape). Was 25: after the seam vertices are on the ring vertices: any other vertex of the layer this close to a joined seam's LINE
                            # is moved onto that line (vertex to line: onto the nearest ring edge, or merged into a ring vertex when it lands
                            # within LINE_MERGE_MM of one). The row 1-2 cm above the knee seam made a thin shelf all round the join;
                            # triangles left with all three corners on one ring edge (zero area) are KEPT (the open edge stays the ring edge)
LINE_MERGE_MM = 8.0
FOLD_COLLAPSE = True        # seam folds the relax cannot undo: the folded face's free corner is merged into its neighbouring ring vertex
BODY_BAND = True            # at each seam the layer's own skin reaches all round: the strip of game-body faces from
                            # the seam to the body's next row of vertices goes into the layer as it is, and the generated skin is cut and
                            # snapped at that next row instead. Both sides of the seam then have the body's exact shape (a big generated
                            # face cut across the knee bulge right above the seam: a notch, even with all seam points shared)
SEAM_FULL_MM = 80.0         # Amount 0: exposed skin this close to a seam (along the layer) goes all the way onto the body, fading out by
SEAM_BLEND_MM = 140.0        # Amount 0 too: exposed skin of the layer within this (along the layer) of a seam is moved onto the game body,
                            # fully at the seam, fading to its generated place at this distance (the generator's thigh sat up to 30 mm
                            # inside the body 1-2 cm above the knee seam, folding the surface in right at the join). Moves points only.
SKIN_TO_BODY = True          # Amount 100: a layer's exposed skin lies on the game body (both directions), garments are pushed outside it
RING_TAPER_MM = 50.0        # Amount: the push fades to nothing at the rings over this distance (both layers of a joint do the same, so they
                            # still meet at any Amount; without it a collar pushed out opened a gap above the fixed neck ring)
END_CAPS = True             # close every open edge loop that is not a ring seam (where skin was cut away under a garment that runs past
                            # the ring: a tall boot / long glove / skirt) with a fan in the colour of the face at each edge
NECK_CAP = True             # close the neck ring with a skin cap on BOTH sides (body layers and the head), so a moving head never shows a hole
RING_CAPS = True            # every seam ring is capped like the neck: bare layers cap all their rings, a layer caps the rings its own skin
                            # reaches. A seam a neighbour's garment covers (a bare forearm's top inside a short sleeve) is then closed, not a
                            # hole into the limb; where both sides are skin the two caps sit inside the limb, unseen
BACKFACE_FIX = True          # last step of every module layer (user 2026-12-02; backfaces.py, README "Back faces"): pieces turned inside out and faces
                             # wound against their neighbours are flipped, faces whose back still shows (through openings) get a backing face
                             # (reversed, 0.5 mm behind, prov 'backing'), so a back-face-culling game engine shows no holes
NECK_END_CAP_SKIN = True    # an end cap closing an opening AT THE NECK (its rim's centre within NECK_END_CAP_REACH x a neck ring's radius of
                            # that ring's centre) is skin, not the colour of the garment round it (user 2026-12-11, african_ceremonial_outfit_05:
                            # a high collar crosses the neck ring, its lid runs up inside the game head and showed pink at the chin and jaw)
NECK_END_CAP_REACH = 2.0
NECK_SPOT_BAND = 0.15       # a head with no neck ring (the gnome's): its lowest 15 % of height stands for the ring (`neck_spots`)
NECK_CAP_DOME = 0.15        # the cap bulges this x the ring radius away from its own side (a rounded stump, not a flat disc)


def rings_of(body, slot, gd):
    """The slot's rings on the game body: ordered vertex loops with centre, unit axis pointing INTO the slot, radius and the parts on both sides."""
    from shell_slots import Mesh, boundary_loops
    fm = np.isin(body.part, slot)
    sub = Mesh(body.V, body.F[fm], gd.SKIN, body.part[fm], 'game')
    out = []
    for lp in boundary_loops(sub):
        lp = np.asarray(lp, np.int64)
        if len(lp) < 3:
            continue
        P = body.V[lp]
        c = P.mean(0)
        a = np.linalg.eigh(np.cov((P - c).T))[1][:, 0]
        touch = np.isin(body.F, lp).any(1)
        inside = body.V[body.F[touch & fm]].mean((0, 1))
        if (inside - c) @ a < 0:
            a = -a
        x = P - c
        r = float(np.linalg.norm(x - np.outer(x @ a, a), axis=1).mean())
        parts = sorted(set(body.part[touch].tolist()))
        out.append({'ids': lp, 'P': P, 'c': c, 'a': a, 'r': r, 'parts': parts})
    return out


def ring_field(body, slot, rings):
    """Per game-body vertex: signed distance along the body surface to the nearest ring of the slot (+ inside the slot) and that ring's index."""
    from scipy import sparse
    from scipy.sparse import csgraph
    E = np.unique(np.sort(np.concatenate([body.F[:, [0, 1]], body.F[:, [1, 2]], body.F[:, [2, 0]]]), axis=1), axis=0)
    w = np.linalg.norm(body.V[E[:, 0]] - body.V[E[:, 1]], axis=1) + 1e-12
    n = len(body.V)
    G = sparse.coo_matrix((np.r_[w, w], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    src = np.concatenate([R['ids'] for R in rings])
    lab = np.concatenate([[k] * len(R['ids']) for k, R in enumerate(rings)])
    dist, _, sources = csgraph.dijkstra(G, directed=False, indices=src, min_only=True, return_predecessors=True)
    ring_of = np.full(n, -1)
    okk = sources >= 0
    pos = {int(v): i for i, v in enumerate(src)}
    ring_of[okk] = lab[[pos[int(v)] for v in sources[okk]]]
    fm = np.isin(body.part, slot)
    out_v = np.zeros(n, bool)
    out_v[body.F[~fm].ravel()] = True
    in_v = np.zeros(n, bool)
    in_v[body.F[fm].ravel()] = True
    sign = np.where(in_v & ~out_v, 1., np.where(out_v & ~in_v, -1., 0.))
    return np.where(np.isfinite(dist), dist, 1e3) * sign, ring_of


def select_layer(m, slot, rings, body, gd, field_body=None, garment=None, reach_mm=None, cut_mm=None):
    """The module's faces of the slot. Garment: whole pieces mostly in the slot (geodiv.kept_garment), or exactly the faces of the mask `garment`
    (per face of m: the outfit joins, whose footwear `join_garment` picks). Skin: by the signed distance along the game
    body from the slot's rings (ring_field, read at each vertex's closest game-body point). Snap-or-cut at each seam: a vertex within
    SEAM_SNAP_MM of the seam counts as ON it (it will be moved onto the ring, no new geometry); a skin face with vertices clearly on both sides
    is split where its edges cross the seam (a new vertex, only on edges with no on-seam vertex: sparse meshes). Returns (Mesh, seam halfedges
    [(a, b, ring, face)]: open edges of kept skin faces with both ends on the seam, near ring `ring`, notes).
    `reach_mm` (the hands of a mirrored outfit, HAND_REACH_MM): vertices up to this far INSIDE the slot count as on the seam too, so skin
    that starts short of the ring is still moved onto it.
    `cut_mm` (the 'strip' stitch, STRIP_BACK_MM; None = everything above): the skin is cut that far INSIDE the slot from the seam instead, with
    `_strip_snap` in place of the SEAM_SNAP_MM rule (nothing is moved onto the ring later), and the halfedges returned are the layer's whole
    border towards the ring for `strip_to_rings`: every open edge (the cut's, and the layer's own garment hem where the skin under it was cut
    away) with both ends between STRIP_MIN_MM from the ring and the cut."""
    from shell_slots import Mesh
    nF, nV = len(m.F), len(m.V)
    garm = m.role != gd.SKIN
    keepG = (np.asarray(garment, bool) & garm) if garment is not None else gd.kept_garment(m, slot, None, body)[0]
    if not rings:                                                     # a slot with no border (the gnome's outfit: her head is a separate piece)
        member = np.where(garm, keepG, np.isin(m.part, slot))
        keep = np.flatnonzero(member)
        used = np.unique(m.F[keep])
        idx = np.full(nV, -1)
        idx[used] = np.arange(len(used))
        return Mesh(m.V[used], idx[m.F[keep]], m.role[keep], m.part[keep], m.prov[keep]), [], {'seam_edges': 0}
    sb, rb = ring_field(field_body if field_body is not None else body, slot, rings)
    fbody = field_body if field_body is not None else body
    _, tri, w = fbody.closest(m.V)
    sv = (w * sb[fbody.F[tri]]).sum(1)
    rv = rb[fbody.F[tri][np.arange(nV), np.argmax(w, axis=1)]]
    on = (np.abs(sv) < SEAM_SNAP_MM / 1000) if reach_mm is None else ((sv > -SEAM_SNAP_MM / 1000) & (sv < reach_mm / 1000))
    if HEM_SPLIT:
        # a vertex of the layer's OWN garment is never ON a skin seam (2026-12-05, scale_mail_15 halfling_female; extended 2026-12-12 to
        # sv <= 0 as well, colonial_warm_outfit_07 dwarf_male: BODY_BAND width 1.0 placed its inner ring right on the sock top, snapping 3
        # garment vertices 35-52 mm onto the ring and creating a deep crease). Skin faces crossing the seam are split on the edge instead.
        gv = np.zeros(nV, bool)
        gv[m.F[garm & keepG].ravel()] = True
        on &= ~gv
    MV, sc, snap_notes = m.V, sv, {}
    if cut_mm is not None:                                            # the strip stitch: the cut lies cut_mm inside the slot, its own snap
        MV, on, sc, slid, stay = _strip_snap(m, sv - cut_mm / 1000, garm)
        snap_notes = {'cut_mm': cut_mm, 'cut_slid': slid, 'cut_kept_in_place': stay}
    s2 = np.where(on, 0., sc)
    V = [*MV]
    on_l, ring_l = [*on], [*rv]
    cross = {}
    F, src = [], []
    split = 0

    def xv(a_, b_):
        key = (min(a_, b_), max(a_, b_))
        if key not in cross:
            t = s2[a_] / (s2[a_] - s2[b_])
            V.append(MV[a_] + t * (MV[b_] - MV[a_]))
            on_l.append(True)
            ring_l.append(rv[a_] if abs(t) < .5 else rv[b_])
            cross[key] = len(V) - 1
        return cross[key]

    for f in range(nF):
        t3 = m.F[f]
        if garm[f]:
            if keepG[f]:
                F.append(tuple(t3))
                src.append(f)
            continue
        s = s2[t3]
        if (s >= 0).all():
            if (s > 0).any() or sc[t3].mean() > 0:
                F.append(tuple(t3))
                src.append(f)
            continue
        if (s <= 0).all():
            continue
        poly = []
        for i in range(3):
            j = (i + 1) % 3
            if s[i] >= 0:
                poly.append(int(t3[i]))
            if (s[i] > 0 > s[j]) or (s[i] < 0 < s[j]):
                poly.append(xv(int(t3[i]), int(t3[j])))
        split += 1
        for i in range(1, len(poly) - 1):
            F.append((poly[0], poly[i], poly[i + 1]))
            src.append(f)
    # a kept GARMENT face sharing an edge that a skin face was split on gets the same split (else it keeps the whole edge while the skin has
    # a vertex in its middle: a T-junction that opens into a crack when the seam moves that vertex)
    gsplit = 0
    for key, X in cross.items():
        for i in range(len(F)):
            if not garm[src[i]] or key[0] not in F[i] or key[1] not in F[i]:
                continue
            t = list(F[i])
            for _ in range(3):
                if {t[0], t[1]} == set(key):
                    break
                t = t[1:] + t[:1]
            if {t[0], t[1]} != set(key):
                continue
            F[i] = (t[0], X, t[2])
            F.append((X, t[1], t[2]))
            src.append(src[i])
            gsplit += 1
    V = np.array(V)
    F = np.array(F, np.int64).reshape(-1, 3)
    src = np.array(src, np.int64)
    on_a, ring_a = np.array(on_l), np.array(ring_l)
    # seam halfedges: open edges of kept skin faces with both ends on the seam, near the same ring
    d = np.stack([F, np.roll(F, -1, axis=1)], axis=2).reshape(-1, 2)
    hf = np.repeat(np.arange(len(F)), 3)
    nVV = len(V)
    und = np.sort(d, 1)
    _, inv, cnt = np.unique(und[:, 0] * nVV + und[:, 1], return_inverse=True, return_counts=True)
    inc = cnt[inv]                                                    # faces on each halfedge's (undirected) edge: open = exactly one
    seam, rejected, far, mixed = [], [], 0, 0
    if cut_mm is None:
        cand_h = np.flatnonzero(~garm[src[hf]] & on_a[d[:, 0]] & on_a[d[:, 1]] & (inc == 1))
        band_extra = 0.
    else:                                                             # the border towards the ring: open edges between the ring and the cut
        act = np.r_[sc, np.zeros(nVV - nV)]                           # (0 on the cut; a garment vertex kept in place has its own small value)
        near = (act <= STRIP_SNAP_MAX_MM / 1000 + 1e-9) & (act >= (STRIP_MIN_MM - cut_mm) / 1000)
        cand_h = np.flatnonzero(near[d[:, 0]] & near[d[:, 1]] & (inc == 1))
        # A garment-face border edge is only a skin seam if in the source mesh it actually bordered a skin face (e.g. a boot cuff ending near
        # a bare knee/ankle); never stretch a fake skin transition strip across a trouser-to-trouser or boot-to-trouser cut (user 2026-12-20).
        if len(cand_h) and garm[src[hf[cand_h]]].any():
            sf = m.F[~garm]
            if len(sf):
                se = np.sort(np.concatenate([sf[:, [0, 1]], sf[:, [1, 2]], sf[:, [2, 0]]]), axis=1)
                skin_e = set((se[:, 0].astype(np.int64) * nV + se[:, 1].astype(np.int64)).tolist())
                keep_c = np.array([
                    (not garm[src[hf[h]]]) or (
                        d[h, 0] < nV and d[h, 1] < nV and
                        (min(int(d[h, 0]), int(d[h, 1])) * nV + max(int(d[h, 0]), int(d[h, 1]))) in skin_e
                    )
                    for h in cand_h
                ], bool)
                cand_h = cand_h[keep_c]
            else:
                cand_h = cand_h[~garm[src[hf[cand_h]]]]
        band_extra = (cut_mm + STRIP_SNAP_MAX_MM) / 1000
    for h in cand_h:
        a_, b_ = int(d[h, 0]), int(d[h, 1])
        ka, kb = int(ring_a[a_]), int(ring_a[b_])
        if ka >= 0 and kb >= 0 and ka != kb:                          # the ends lie by different rings: not one seam
            mixed += 1
            continue
        k = ka if ka >= 0 else kb
        if k < 0:
            continue
        R = rings[k]
        A, B = R['P'], np.roll(R['P'], -1, 0)
        ok = True
        for v in (a_, b_):
            t_ = np.clip(((V[v] - A) * (B - A)).sum(1) / np.maximum(((B - A) ** 2).sum(1), 1e-18), 0, 1)
            if np.linalg.norm(A + t_[:, None] * (B - A) - V[v], axis=1).min() > SEAM_BAND * R['r'] + .03 + band_extra:
                ok = False
        if not ok:
            far += 1
            rejected.append((a_, b_, k, int(hf[h])))
            continue
        seam.append((a_, b_, k, int(hf[h])))
    # Coherently offset limb loop rescue (user 2026-12-19, e.g. african_ceremonial_17 human_female right ankle shifted 47 mm back):
    # when part of a ring's seam passed and rejected edges are connected to it along the same loop, check them against the ring re-centred
    # onto that connected loop's centroid so the back half of an offset ankle/wrist is not dropped.
    if rejected:
        for k in sorted({e[2] for e in rejected}):
            acc_k = [e for e in seam if e[2] == k]
            rej_k = [e for e in rejected if e[2] == k]
            if not acc_k:
                continue
            adj = {}
            for a_, b_, _, _ in acc_k + rej_k:
                adj.setdefault(a_, set()).add(b_)
                adj.setdefault(b_, set()).add(a_)
            reach = set()
            stack = [v for e in acc_k for v in (e[0], e[1])]
            while stack:
                u_ = stack.pop()
                if u_ in reach:
                    continue
                reach.add(u_)
                stack.extend(adj.get(u_, ()) - reach)
            conn_rej = [e for e in rej_k if e[0] in reach or e[1] in reach]
            if not conn_rej:
                continue
            R = rings[k]
            c_loop = V[sorted(reach)].mean(0)
            if float(np.linalg.norm(c_loop - R['c'])) > 2.5 * R['r'] + 0.06:
                continue
            P_off = R['P'] - R['c'] + c_loop
            A, B = P_off, np.roll(P_off, -1, 0)
            lim = SEAM_BAND * R['r'] + .03 + band_extra
            for e in conn_rej:
                ok = True
                for v in (e[0], e[1]):
                    t_ = np.clip(((V[v] - A) * (B - A)).sum(1) / np.maximum(((B - A) ** 2).sum(1), 1e-18), 0, 1)
                    if np.linalg.norm(A + t_[:, None] * (B - A) - V[v], axis=1).min() > lim:
                        ok = False
                if ok:
                    seam.append(e)
                    far -= 1
    used = np.unique(F)
    idx = np.full(nVV, -1)
    idx[used] = np.arange(len(used))
    lay = Mesh(V[used], idx[F], m.role[src], m.part[src], m.prov[src])
    seam = [(int(idx[a_]), int(idx[b_]), k, f) for a_, b_, k, f in seam]
    return lay, seam, {'seam_edges': len(seam), 'seam_edges_too_far': far, 'seam_edges_two_rings': mixed, 'faces_split': split,
                       'vertices_added': len(cross), 'garment_faces_split': gsplit, **snap_notes}


def _arc(P):
    """Cumulative arc length at each vertex of the closed polyline P, and its total length."""
    L = np.linalg.norm(np.roll(P, -1, 0) - P, axis=1)
    return np.r_[0., np.cumsum(L)[:-1]], float(L.sum())


def _arc_of(X, P):
    """Arc position (closed polyline P) of the closest point to each of X."""
    cum, L = _arc(P)
    A, B = P, np.roll(P, -1, 0)
    AB = B - A
    t = np.clip(((X[:, None] - A[None]) * AB[None]).sum(2) / np.maximum((AB ** 2).sum(1), 1e-18)[None], 0, 1)
    D = np.linalg.norm(A[None] + t[..., None] * AB[None] - X[:, None], axis=2)
    j = D.argmin(1)
    return cum[j] + t[np.arange(len(X)), j] * np.linalg.norm(AB[j], axis=1), cum, L


SEAM_ORDERED = False         # True: a vertex that would step back against its run merges into the previous one (made 23 cm moves where a
                             # skin tongue crosses the seam and its edge runs out and back); False: plain nearest ring vertex
SEAM_RECENTRE_RATIO = 0.45   # if a wrapping (>210 deg) seam loop's centroid is offset > this * ring radius from the game ring, re-centre
                             # onto R['c'] before mapping around the ring so an offset ankle/wrist does not collapse onto one side (user 2026-12-19)


def _ordered(jr, K):
    cyc = lambda x: (x + K // 2) % K - K // 2                       # noqa: E731  signed step round the ring
    sgn = 1 if cyc(np.diff(jr)).sum() >= 0 else -1
    j = [int(jr[0])]
    for t in range(1, len(jr)):
        j.append(int(jr[t]) if cyc(jr[t] - j[-1]) * sgn >= 0 else j[-1])
    return np.array(j)


RELAX_KEEP_AREA = 0.9       # the hand-aligned variant's hand_gen slots only (user 2026-12-10; `_RELAX_KEEP`): a fold relax that leaves the layer less
                            # than this share of its area is dropped (the state before the relax is kept). A low-poly hand that sits ON the wrist
                            # ring has long triangles from the seam to the fingertips; the relax averaged their free corners towards the wrist
                            # and shrank the hand to a stub (african_tribal_05 human_male 0p2 hand_gen.l: 113 of 391 cm2; 342 without the relax)
_RELAX_KEEP = [None]        # None everywhere else: snap_to_rings is exactly what it was


SEAM_SPREAD_MM = 0.0        # OFF (2026-12-10, tried and measured; 0 = the two follow rows of ROW_FRACS): > 0 carries the seam vertices' move onto the
SEAM_SPREAD_EDGES = 2.5     # ring into the layer as a smooth field instead (`_spread_move`: harmonic over the layer's edges, fading to nothing at this
                            # distance ALONG THE LAYER from them, or SEAM_SPREAD_EDGES x the median edge at the seam on a coarser mesh). Scratch builds
                            # with 50 mm (and 100 mm / 4 edges), five units: the triangles the snap turns over drop (68 -> 20 in all), but the tangential
                            # move (median 44-53 mm per slot) then shears every row in reach: faces under 5 degrees within 60 mm of a seam
                            # 0.0 -> 1.9 % (chain_mail_05 orc gloves / boots), 4.5 -> 10.1 % (african_tribal_05 dwarf_male), more faces turning
                            # over along the Amount slider (dwarf 11 -> 14 / 29). Not a gain: kept as a switch only


def _spread_move(V0, E, disp, done, hold):
    """SEAM_SPREAD_MM: fills `disp` (in place) for the free vertices within reach of the moved ones (`done`) with the harmonic interpolation of
    the moved vertices' displacements (edge weights 1 / length; zero at `hold` vertices) times a smooth fall-off to nothing at the reach.
    Returns the number of vertices that follow, or None when it cannot be solved (the caller then uses the follow rows)."""
    from scipy import sparse
    from scipy.sparse import csgraph
    from scipy.sparse.linalg import spsolve
    nV = len(V0)
    wt = np.linalg.norm(V0[E[:, 0]] - V0[E[:, 1]], axis=1) + 1e-12
    at = done[E[:, 0]] | done[E[:, 1]]
    reach = max(SEAM_SPREAD_MM / 1000, SEAM_SPREAD_EDGES * float(np.median(wt[at]))) if at.any() else SEAM_SPREAD_MM / 1000
    G = sparse.coo_matrix((np.r_[wt, wt], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nV, nV)).tocsr()
    d = csgraph.dijkstra(G, directed=False, indices=np.flatnonzero(done), min_only=True, limit=reach)
    free = np.isfinite(d) & (d < reach) & ~done & ~hold
    if not free.any():
        return 0
    fv = np.flatnonzero(free)
    inn = (free | done | hold)[E].all(1)                              # the field lives on the reach: nothing pulls it to zero but the
    c = 1. / wt[inn]                                                  # held vertices; the fall-off below takes it to nothing at the reach
    Ei = E[inn]
    A = sparse.coo_matrix((np.r_[c, c], (np.r_[Ei[:, 0], Ei[:, 1]], np.r_[Ei[:, 1], Ei[:, 0]])), shape=(nV, nV)).tocsr()
    deg = np.asarray(A.sum(1)).ravel()
    ok = deg[fv] > 0
    fv = fv[ok]
    if not len(fv):
        return 0
    rhs = A[fv][:, np.flatnonzero(done)] @ disp[done]                 # (a held neighbour is 0)
    Lf = (sparse.diags(deg[fv]) - A[fv][:, fv] + sparse.identity(len(fv)) * 1e-9 * float(deg[fv].mean())).tocsc()
    sol = np.column_stack([spsolve(Lf, rhs[:, k]) for k in range(3)]).reshape(len(fv), 3)
    if not np.isfinite(sol).all():
        return None
    x = np.clip(1 - d[fv] / reach, 0, 1)
    sol *= (x * x * (3 - 2 * x))[:, None]
    disp[fv] = sol
    return int(len(fv))


def snap_to_rings(lay, seam, rings, gd, body=None, hold=None):
    """Make the layer end EXACTLY on the game body's ring vertices by MOVING its existing seam vertices onto them (no slicing, no ribbon):
    along each run of seam edges, every vertex goes to the ring vertex nearest to it along the ring (kept in order along the run); vertices that
    land on the same ring vertex merge (the triangles between them vanish). Only where a seam edge would skip a ring vertex (this model has
    fewer vertices there than the ring) is its triangle split into a fan through the skipped ring vertices: new triangles, no new positions.
    The next rows of existing vertices follow part of the move (ROW_FRACS). Returns (Mesh, notes).
    `hold` (bool per vertex; ELBOW_SEAM): vertices that stay where they are: never a seam vertex, never in a follow row (the border of a divided
    sleeve is shared with another layer: forearm_gen's follow rows moved it by up to 8.5 mm away from the outfit's, colonial_warm_33 0p4c)."""
    from shell_slots import Mesh
    V0 = lay.V
    nV = len(V0)
    hold = np.zeros(nV, bool) if hold is None else np.asarray(hold, bool)
    V = [*V0]
    ring_ids = []
    for R in rings:
        ring_ids.append(np.arange(len(V), len(V) + len(R['P'])))
        V.extend(R['P'])
    V = np.array(V)
    target = np.full(nV, -1)
    notes = []
    for k, R in enumerate(rings):
        hs = [(a, b) for a, b, kk, f in seam if kk == k]
        nk = {'ring': k, 'seam_edges': len(hs)}
        notes.append(nk)
        if not hs:
            continue
        K = len(R['P'])
        verts = np.unique(np.array(hs).ravel())
        X_raw = V0[verts]
        s_all, cum, L = _arc_of(X_raw, R['P'])
        # Only re-centre onto R['c'] when raw snapping collapses a CLOSED, limb-sized wrapping (>210 deg) offset loop onto <= half the ring vertices
        # (e.g. african_ceremonial_17 human_female right ankle: 3/6 -> 6/6) AND re-centring strictly increases distinct ring vertices hit.
        if len(verts) >= 4 and len(hs) >= len(verts) and K >= 4 and R['r'] > 1e-6:
            j_raw = np.round(np.interp(s_all % L, np.r_[cum, L], np.r_[np.arange(K), K])).astype(int) % K
            n_raw = len(set(j_raw.tolist()))
            if n_raw <= K // 2:
                c_v = X_raw.mean(0)
                off = float(np.linalg.norm(c_v - R['c']))
                rad_v = float(np.linalg.norm(X_raw - c_v, axis=1).mean())
                if off > SEAM_RECENTRE_RATIO * R['r'] and rad_v >= 0.45 * R['r']:
                    Q = R['P'] - R['c']
                    eigvecs = np.linalg.eigh(np.cov(Q.T))[1]
                    e1, e2 = eigvecs[:, 1], eigvecs[:, 2]
                    rel = X_raw - c_v
                    ang = np.sort(np.arctan2(rel @ e2, rel @ e1))
                    gaps = np.diff(np.r_[ang, ang[0] + 2 * np.pi])
                    if float(gaps.max()) < np.radians(150.0):
                        s_rec, cum_r, L_r = _arc_of(X_raw - c_v + R['c'], R['P'])
                        j_rec = np.round(np.interp(s_rec % L_r, np.r_[cum_r, L_r], np.r_[np.arange(K), K])).astype(int) % K
                        if len(set(j_rec.tolist())) > n_raw:
                            s_all, cum, L = s_rec, cum_r, L_r
                            nk['recentred_mm'] = round(off * 1000, 1)
        s_of = dict(zip(verts.tolist(), s_all.tolist()))
        nxt = {}
        prv = {}
        for a, b in hs:
            nxt.setdefault(a, b)
            prv.setdefault(b, a)
        seen = set()
        chains = []
        for v0 in sorted(verts.tolist(), key=lambda v: v in prv):     # chain starts (no predecessor) first, then cycles
            if v0 in seen:
                continue
            ch = [v0]
            seen.add(v0)
            while ch[-1] in nxt and nxt[ch[-1]] not in seen:
                ch.append(nxt[ch[-1]])
                seen.add(ch[-1])
            chains.append(ch)
        for ch in chains:
            jr = np.round(np.interp(np.array([s_of[v] for v in ch]) % L, np.r_[cum, L], np.r_[np.arange(K), K])).astype(int) % K
            j = jr if not SEAM_ORDERED else _ordered(jr, K)          # each vertex to its OWN nearest ring vertex
            for v, jj in zip(ch, j):
                if target[v] < 0 and not hold[v]:
                    target[v] = ring_ids[k][jj]
        nk['chains'] = len(chains)
    moved = np.flatnonzero(target >= 0)
    disp = np.zeros_like(V0)
    disp[moved] = V[target[moved]] - V0[moved]
    E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
    done = target >= 0
    # kept garment vertices (not cut-crossing seam vertices) stay put: ROW_FRACS, FOLD_RELAX and FOLD_COLLAPSE must not drag or collapse
    # a garment hem / sock top inward onto a skin ring (colonial_warm_outfit_07 dwarf_male: dragged a sock rim 45 mm inward, deep crease)
    garm_v = np.zeros(nV, bool)
    if len(lay.F):
        garm_v[lay.F[lay.role != gd.SKIN].ravel()] = True
    hold_follow = hold | (garm_v & ~done)
    spread = None
    if SEAM_SPREAD_MM > 0 and len(moved):
        spread = _spread_move(V0, E, disp, done, hold_follow)
    # next rows: existing vertices follow part of their moved neighbours' displacement
    for frac in (ROW_FRACS if spread is None else ()):
        acc = np.zeros_like(V0)
        cnt = np.zeros(nV)
        for x, y in ((E[:, 0], E[:, 1]), (E[:, 1], E[:, 0])):
            sel = done[x] & ~done[y]
            np.add.at(acc, y[sel], disp[x[sel]])
            np.add.at(cnt, y[sel], 1)
        row = (cnt > 0) & ~done & ~hold_follow
        disp[row] = frac * acc[row] / cnt[row, None]
        done = done | row
    V[:nV] = V0 + disp
    remap = np.arange(len(V))
    remap[moved] = target[moved]
    F = remap[lay.F]                                                  # the LIVE faces; parent[i] = the layer face live face i comes from
    parent = np.arange(len(lay.F))
    ring_sets = [set(map(int, ids)) for ids in ring_ids]
    n0 = np.cross(V0[lay.F[:, 1]] - V0[lay.F[:, 0]], V0[lay.F[:, 2]] - V0[lay.F[:, 0]])   # each parent's original normal

    def distinct(Fx):
        return (Fx[:, 0] != Fx[:, 1]) & (Fx[:, 1] != Fx[:, 2]) & (Fx[:, 0] != Fx[:, 2])

    def folded(Fx, Vx, par):                                          # live faces turned over against their parent's original normal
        nn = np.cross(Vx[Fx[:, 1]] - Vx[Fx[:, 0]], Vx[Fx[:, 2]] - Vx[Fx[:, 0]])
        return distinct(Fx) & ((n0[par] * nn).sum(1) < 0)

    def defects(Fx):                                                  # (duplicate triangles, edges with more than two faces)
        Fk = Fx[distinct(Fx)]
        if not len(Fk):
            return 0, 0
        st = np.sort(Fk, 1)
        dup = len(st) - len(np.unique(st, axis=0))
        e = np.sort(np.concatenate([Fk[:, [0, 1]], Fk[:, [1, 2]], Fk[:, [2, 0]]]), axis=1)
        _, c = np.unique(e, axis=0, return_counts=True)
        return int(dup), int((c > 2).sum())

    # a seam edge whose ends landed on non-neighbouring ring vertices of ITS ring: its CURRENT triangle is fanned through the skipped ring
    # vertices. The live list is edited in place, so a triangle with two such edges is split once per edge, in turn, never twice over.
    inserted = 0
    for a, b, k, f in seam:
        ra, rb_ = int(remap[a]), int(remap[b])
        if ra == rb_ or ra not in ring_sets[k] or rb_ not in ring_sets[k]:
            continue
        K = len(rings[k]['P'])
        i, j = ra - int(ring_ids[k][0]), rb_ - int(ring_ids[k][0])
        fw, bw = (j - i) % K, (i - j) % K
        if min(fw, bw) <= 1:
            continue
        step = 1 if fw <= bw else -1
        path = [int(ring_ids[k][(i + step * t) % K]) for t in range(min(fw, bw) + 1)]
        g, t3 = None, None
        for h in np.flatnonzero((F == ra).any(1) & (F == rb_).any(1)):
            tt = [int(x) for x in F[h]]
            r0 = tt.index(ra)
            tt = tt[r0:] + tt[:r0]
            if tt[1] == rb_:
                g, t3 = h, tt
                break
        if g is None:
            continue
        new = np.array([(path[t], path[t + 1], t3[2]) for t in range(len(path) - 1)], np.int64)
        F[g] = new[0]
        F = np.vstack([F, new[1:]])
        parent = np.r_[parent, [parent[g]] * (len(new) - 1)]
        inserted += len(new) - 1
    # vertex to line (LINE_SNAP_MM): only vertices of the layer's SKIN alone (no garment face on them), within 2 edges of this ring's seam,
    # and only onto ring edges the layer actually joins (an edge it has); garment and uncovered stretches of a ring are left alone
    line_snapped = line_merged = 0
    fixed_line = set()
    if LINE_SNAP_MM > 0:
        for k, R in enumerate(rings):
            ok_ = distinct(F)
            Fo, ro = F[ok_], lay.role[parent[ok_]]
            skin_only = np.ones(len(V), bool)
            skin_only[Fo[ro != gd.SKIN].ravel()] = False
            used = np.zeros(len(V), bool)
            used[Fo.ravel()] = True
            Eu = {tuple(sorted(e)) for e in np.concatenate([Fo[:, [0, 1]], Fo[:, [1, 2]], Fo[:, [2, 0]]]).tolist()}
            ids = [int(x) for x in ring_ids[k]]
            K = len(ids)
            segs = [i for i in range(K) if tuple(sorted((ids[i], ids[(i + 1) % K]))) in Eu]
            if not segs:
                continue
            nb = {}
            for x, y in Eu:
                nb.setdefault(x, set()).add(y)
                nb.setdefault(y, set()).add(x)
            near = {x for x in ids if used[x]}
            for _ in range(2):
                near |= {y for x in list(near) for y in nb.get(x, ())}
            cand = np.array(sorted(v for v in near if v < nV and used[v] and skin_only[v] and v not in fixed_line), np.int64)
            if not len(cand):
                continue
            A = R['P'][segs]
            B = R['P'][[(i + 1) % K for i in segs]]
            AB = B - A
            X = V[cand]
            t_ = np.clip(((X[:, None] - A[None]) * AB[None]).sum(2) / np.maximum((AB ** 2).sum(1), 1e-18)[None], 0, 1)
            Q = A[None] + t_[..., None] * AB[None]
            dd = np.linalg.norm(Q - X[:, None], axis=2)
            sj = dd.argmin(1)
            dmin = dd[np.arange(len(cand)), sj]
            for c_ in np.flatnonzero(dmin < LINE_SNAP_MM / 1000):
                v = int(cand[c_])
                q = Q[c_, sj[c_]]
                i = segs[sj[c_]]
                ends = (ids[i], ids[(i + 1) % K])
                de = [np.linalg.norm(V[e] - q) for e in ends]
                if min(de) < LINE_MERGE_MM / 1000:
                    F = np.where(F == v, ends[int(np.argmin(de))], F)
                    line_merged += 1
                else:
                    V[v] = q
                    fixed_line.add(v)
                    line_snapped += 1
        # a triangle left with its three corners on one ring edge has no area and draws nothing; it is KEPT, so the layer's open edge stays the
        # ring edge itself, exactly the neighbour's (dropping it put the vertex in the middle of the open edge: a T-junction, pinhole cracks)
    fixed = np.zeros(len(V), bool)
    fixed[nV:] = True                                                 # ring vertices never move
    fixed[:nV] |= hold_follow                                         # nor do held / garment vertices (never relaxed or collapsed onto the ring)
    fixed[list(fixed_line)] = True                                    # nor do vertices put on a ring line
    # folds: LIVE faces turned over against their parent; relax their free vertices towards their neighbours, keeping the best state
    folded_first = None
    V_first = V.copy()                                                # the state before any relax step (RELAX_KEEP_AREA)
    best = (None, V.copy())
    for it in range(FOLD_RELAX_ITERS + 1):
        bad = folded(F, V, parent)
        folded_first = int(bad.sum()) if folded_first is None else folded_first
        if best[0] is None or bad.sum() < best[0]:                    # a relax step can make it worse
            best = (int(bad.sum()), V.copy())
        if not bad.any() or it == FOLD_RELAX_ITERS:
            break
        free = np.unique(F[bad])
        free = free[~fixed[free]]
        if not len(free):
            break
        Fk = F[distinct(F)]
        Ea = np.unique(np.sort(np.concatenate([Fk[:, [0, 1]], Fk[:, [1, 2]], Fk[:, [2, 0]]]), axis=1), axis=0)
        acc = np.zeros_like(V)
        cnt = np.zeros(len(V))
        for x, y in ((Ea[:, 0], Ea[:, 1]), (Ea[:, 1], Ea[:, 0])):
            np.add.at(acc, x, V[y])
            np.add.at(cnt, x, 1)
        V[free] = acc[free] / np.maximum(cnt[free], 1)[:, None]
    V = best[1]
    relax_dropped = None
    if _RELAX_KEEP[0] is not None:                                    # (the hand-aligned variant's hand_gen slots: RELAX_KEEP_AREA)
        Fk = F[distinct(F)]

        def area_of(Vx):
            return float(np.linalg.norm(np.cross(Vx[Fk[:, 1]] - Vx[Fk[:, 0]], Vx[Fk[:, 2]] - Vx[Fk[:, 0]]), axis=1).sum()) / 2.
        a0, a1 = area_of(V_first), area_of(V)
        relax_dropped = bool(a1 < _RELAX_KEEP[0] * a0)
        if relax_dropped:
            V = V_first
    # what the relax leaves folded: a free corner of a folded face next to a ring vertex is merged into the nearest such ring vertex (a point
    # moved onto the seam, no new geometry). Accepted only if no face that was fine turns over, the folds drop, and it adds no duplicate
    # triangle and no edge with more than two faces
    collapsed = 0
    if FOLD_COLLAPSE:
        bad = folded(F, V, parent)
        for f in np.flatnonzero(bad):
            if not folded(F[f:f + 1], V, parent[f:f + 1])[0]:
                continue
            Fk = F[distinct(F)]
            nbr = {}
            for x, y in np.concatenate([Fk[:, [0, 1]], Fk[:, [1, 2]], Fk[:, [2, 0]]]).tolist():
                nbr.setdefault(x, set()).add(y)
                nbr.setdefault(y, set()).add(x)
            for v in F[f]:
                v = int(v)
                rn = [r for r in nbr.get(v, ()) if fixed[r]]
                if fixed[v] or not rn:
                    continue
                r = min(rn, key=lambda r_: np.linalg.norm(V[r_] - V[v]))
                F2 = np.where(F == v, r, F)
                b1, b2 = folded(F, V, parent), folded(F2, V, parent)
                d1, d2 = defects(F), defects(F2)
                if b2.sum() < b1.sum() and not (b2 & ~b1).any() and d2[0] <= d1[0] and d2[1] <= d1[1]:
                    F = F2
                    collapsed += 1
                    break
    folded_n = int(folded(F, V, parent).sum())
    # exact duplicate triangles (same three vertices): keep the first
    ok = distinct(F)
    st = np.sort(F, 1)
    _, first = np.unique(st, axis=0, return_index=True)
    dup = np.ones(len(F), bool)
    dup[first] = False
    dup &= ok
    keep = ok & ~dup
    d_left = defects(F[keep])
    m2 = Mesh(V, F[keep], lay.role[parent[keep]], lay.part[parent[keep]], lay.prov[parent[keep]])
    summary = {'rings': notes, 'vertices_moved': int(len(moved)), 'merged_away': int(len(moved) - len(np.unique(target[moved]))),
               'faces_collapsed': int((~ok).sum()), 'triangles_inserted': inserted, 'faces_folded': folded_n, 'faces_folded_before_relax': folded_first,
               'fold_corners_merged_onto_ring': collapsed, 'line_snapped': line_snapped, 'line_merged': line_merged,
               'duplicate_faces_dropped': int(dup.sum()), 'non_manifold_edges': d_left[1],
               'max_move_mm': round(float(np.linalg.norm(disp[moved], axis=1).max() * 1000) if len(moved) else 0., 1)}
    if relax_dropped is not None:                                     # (only where the guard is on: the notes of every other layer are what they were)
        summary['fold_relax_dropped'] = relax_dropped
    return m2, summary

def neck_rings(body, rings, gd, head_slot=False):
    """The rings between the head and the body: for the head slot all its rings, otherwise the rings touching a head part."""
    if head_slot:
        return list(rings)
    hp = set(gd.parts(body, 'head.x'))
    return [R for R in rings if hp & set(R['parts'])]


def neck_spots(body, rings, gd):
    """Where the neck is, for NECK_END_CAP_SKIN: the layer's neck rings (`neck_rings`), or, for a body whose head is a closed piece of its own
    with no ring between it and the body (the gnome), one ring-like spot at the bottom of the head: the centre of the head's lowest
    NECK_SPOT_BAND of its height and the mean horizontal distance of those vertices from it ({'c', 'r'} only)."""
    necks = neck_rings(body, rings, gd)
    if necks:
        return necks
    head = gd.parts(body, 'head.x')
    fm = np.isin(body.part, head)
    if not fm.any() or rings_of(body, head, gd):                      # (a head with a ring: this layer just does not reach the neck)
        return []
    P = body.V[np.unique(body.F[fm])]
    z = P[:, 2]
    band = P[z <= z.min() + NECK_SPOT_BAND * (np.ptp(z) + 1e-12)]
    c = band.mean(0)
    return [{'c': c, 'r': float(np.linalg.norm((band - c)[:, :2], axis=1).mean()) + 1e-6}]


def add_caps(lay, U1, caps, gd):
    """Each cap closes one ring with a fan of skin faces (prov 'cap') from a centre point domed NECK_CAP_DOME x the ring radius away from the
    layer's own side (R['a'] points into the layer's slot). The ring's own vertices are used (added if the layer has garment over that stretch
    of ring), so the cap ends exactly on the ring. Returns (Mesh, U1 or None, notes)."""
    from shell_slots import Mesh
    V = [*lay.V]
    U = [*U1] if U1 is not None else None
    q = {tuple(x): i for i, x in enumerate(np.round(lay.V * 1e7).astype(np.int64))}
    F, notes = [], []
    for R in caps:
        ids = []
        for P in R['P']:
            key = tuple(np.round(P * 1e7).astype(np.int64))
            if key not in q:
                q[key] = len(V)
                V.append(P)
                if U is not None:
                    U.append(P)
            ids.append(q[key])
        out = -R['a']
        c = R['P'].mean(0) + out * NECK_CAP_DOME * R['r']
        ci = len(V)
        V.append(c)
        if U is not None:
            U.append(c)
        T = np.array([(ci, ids[i], ids[(i + 1) % len(ids)]) for i in range(len(ids))], np.int64)
        Vv = np.array(V)
        n = np.cross(Vv[T[:, 1]] - Vv[T[:, 0]], Vv[T[:, 2]] - Vv[T[:, 0]])
        if (n @ out).sum() < 0:
            T = T[:, [0, 2, 1]]
        F.extend(T.tolist())
        notes.append({'ring_vertices': len(ids), 'radius_mm': round(R['r'] * 1000, 1)})
    if not F:
        return lay, U1, notes
    F = np.array(F, np.int64)
    part = int(np.bincount(lay.part[lay.part >= 0]).argmax()) if (lay.part >= 0).any() else 0
    m = Mesh(np.array(V), np.concatenate([lay.F, F]), np.r_[lay.role, [gd.SKIN] * len(F)], np.r_[lay.part, [part] * len(F)],
             np.r_[lay.prov, ['cap'] * len(F)])
    return m, (np.array(U) if U is not None else None), notes


END_CAP_MESH = True         # an end cap whose rim is one simple loop is triangulated in the rim's plane (`cap_triangulation`: Delaunay of the rim's
                            # vertices, with the centre as one more point when that is better) instead of fanned to its centre (2026-12-10, user: "it
                            # sometimes creates very small triangles"; the fan of an uneven or elongated rim is slivers: 9.0 % of the fan triangles
                            # of 1,248 published rims under 5 degrees / 1 mm2 / 2 mm, 7.3 % so). Any other opening keeps the fan. False: fans only


def _cap_quality(P, T):
    """Per triangle: (min corner angle in degrees, area)."""
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]

    def ang(p, q, r):
        u, v = q - p, r - p
        return np.degrees(np.arctan2(np.linalg.norm(np.cross(u, v), axis=1), (u * v).sum(1)))
    return np.minimum(np.minimum(ang(a, b, c), ang(b, c, a)), ang(c, a, b)), np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2


def _cap_simple(Q):
    """True when the closed 2D polygon Q does not touch or cross itself."""
    n = len(Q)
    A, B = Q, np.roll(Q, -1, 0)

    def orient(p, q, r):
        return (q[..., 0] - p[..., 0]) * (r[..., 1] - p[..., 1]) - (q[..., 1] - p[..., 1]) * (r[..., 0] - p[..., 0])
    i, j = np.triu_indices(n, 1)
    k = ((j - i) > 1) & ~((i == 0) & (j == n - 1))                   # edges that share no vertex
    i, j = i[k], j[k]
    d1, d2 = orient(A[i], B[i], A[j]), orient(A[i], B[i], B[j])
    d3, d4 = orient(A[j], B[j], A[i]), orient(A[j], B[j], B[i])
    return not bool(((d1 * d2 <= 0) & (d3 * d4 <= 0)).any())


def _cap_inside(Q, X):
    """Per 2D point of X: inside the closed polygon Q (even-odd)."""
    A, B = Q[None], np.roll(Q, -1, 0)[None]
    x, y = X[:, :1], X[:, 1:]
    cr = (A[..., 1] > y) != (B[..., 1] > y)
    with np.errstate(divide='ignore', invalid='ignore'):
        xi = A[..., 0] + (y - A[..., 1]) * (B[..., 0] - A[..., 0]) / (B[..., 1] - A[..., 1])
    return (cr & (x < xi)).sum(1) % 2 == 1


def cap_triangulation(P, steiner=True):
    """A triangulation of the closed rim P (n x 3, in order) that is better than the fan to its centre where it can be: the rim is projected
    onto its best-fit plane; if it is a simple polygon there, the Delaunay triangulation of its vertices (plus, with `steiner`, its centre when
    that lies inside) is taken, cut to the polygon, and accepted only when it is a complete triangulation with every rim edge in exactly one
    triangle. Returns (T, W): triangles over [rim vertices..., extra points], W the extra points as weights of the rim vertices (k x n; a
    point's position at any Amount is W @ the rim's), wound like the rim's order seen in the plane; or None (the caller keeps the fan)."""
    from scipy.spatial import Delaunay, QhullError
    n = len(P)
    if n < 4:
        return None
    L = np.linalg.norm(np.roll(P, -1, 0) - P, axis=1)
    if L.min() <= 1e-9:
        return None
    wv = (L + np.roll(L, 1)) / (2 * L.sum())                          # the centre: the length-weighted mean of the rim's edges
    c = wv @ P
    ax = np.linalg.svd(P - c, full_matrices=False)[2]
    Q = (P - c) @ ax[:2].T
    scale = float(np.abs(Q).max())
    if scale <= 1e-9 or not _cap_simple(Q):
        return None
    area2 = float((Q[:, 0] * np.roll(Q[:, 1], -1) - np.roll(Q[:, 0], -1) * Q[:, 1]).sum())
    if abs(area2) < 1e-4 * scale * scale:
        return None
    rim = {(i, (i + 1) % n) for i in range(n)}
    best = None
    for extra in ((True, False) if steiner else (False,)):
        X, W = Q, np.zeros((0, n))
        if extra:
            A, B = Q, np.roll(Q, -1, 0)
            t = np.clip(-(A * (B - A)).sum(1) / np.maximum(((B - A) ** 2).sum(1), 1e-18), 0, 1)
            clear = float(np.linalg.norm(A + t[:, None] * (B - A), axis=1).min())        # the centre's distance to the rim
            if not _cap_inside(Q, np.zeros((1, 2)))[0] or clear < 0.5 * float(np.median(L)):
                continue
            X, W = np.r_[Q, np.zeros((1, 2))], wv[None]
        try:
            T = Delaunay(X).simplices.astype(np.int64)
        except (QhullError, ValueError):
            continue
        T = T[_cap_inside(Q, X[T].mean(1))]
        cr = (X[T[:, 1], 0] - X[T[:, 0], 0]) * (X[T[:, 2], 1] - X[T[:, 0], 1]) - (X[T[:, 1], 1] - X[T[:, 0], 1]) * (X[T[:, 2], 0] - X[T[:, 0], 0])
        T = T[np.abs(cr) > 1e-12 * scale * scale]
        cr = cr[np.abs(cr) > 1e-12 * scale * scale]
        if len(T) != n - 2 + 2 * len(W):
            continue
        T[cr < 0] = T[cr < 0][:, [0, 2, 1]]                          # counter-clockwise in the plane
        e = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
        und = np.sort(e, 1)
        _, inv, cnt = np.unique(und, axis=0, return_inverse=True, return_counts=True)
        cnt = cnt[inv.ravel()]
        on_rim = np.array([(int(a), int(b)) in rim or (int(b), int(a)) in rim for a, b in e])
        if on_rim.sum() != n or (cnt[on_rim] != 1).any() or (cnt[~on_rim] != 2).any():
            continue
        if area2 < 0:                                                 # wound like the rim
            T = T[:, [0, 2, 1]]
        P3 = np.r_[P, W @ P]
        q = _cap_quality(P3, T)[0]
        score = (float(np.sort(q)[:max(1, len(q) // 4)].mean()), extra)
        if best is None or score > best[0]:
            best = (score, T, W)
    return None if best is None else (best[1], best[2])


def _cap_loop(hd, pos):
    """The rim halfedges `hd` (a -> b) as ONE closed loop of vertices in their direction, or None (several loops, a branch, a mixed direction).
    It starts at the vertex with the smallest position, so two layers with the same rim (the two sides of a divided sleeve) get the same cap."""
    nxt = {}
    for a_, b_ in hd.tolist():
        if a_ in nxt:
            return None
        nxt[a_] = b_
    if len(set(nxt.values())) != len(nxt) or set(nxt.values()) != set(nxt):
        return None
    st = min(nxt, key=lambda v: pos[v])
    loop = [st]
    while nxt[loop[-1]] != st:
        loop.append(nxt[loop[-1]])
        if len(loop) > len(nxt):
            return None
    return np.array(loop, np.int64) if len(loop) == len(nxt) else None


def add_end_caps(lay, U1, seam_keys, gd, necks=(), lip=None):
    """Close every opening of the layer that is not a ring seam: where skin was cut away under a garment that runs past its ring (a tall boot,
    a long glove, a skirt, a collar) the garment would otherwise be hollow. No loop tracing (these boundaries are often not clean loops: runs
    that touch at a vertex, inconsistent winding): every OPEN edge is taken as it is (with the odd-count edges that continue a rim, below),
    rim edges that share vertices form one opening, and each rim edge of an opening is fanned to the opening's centre (length-weighted mean of
    its edges). Seam openings still open here are closed whole too (the closed caps only take seams joined all round; a seam left nearly joined
    would otherwise stay a hole). Each fan triangle takes the role
    (colour) and part of the face owning its edge and is wound opposite to that face's edge, so it matches it; whatever is worn next to the
    layer passes through the cap (a leg into a boot). The centre moves with the Amount morph. prov 'endcap'.
    END_CAP_MESH (2026-12-10): an opening whose rim is one simple loop is triangulated in the rim's plane instead (`cap_triangulation`; at most one
    extra vertex, the same centre), with the same roles / parts / winding rule; notes `meshed` counts those.
    NECK_END_CAP_SKIN (2026-12-11): an opening whose rim centre lies within NECK_END_CAP_REACH x the radius of one of `necks` (the layer's rings
    between the head and the body) of that ring's centre is closed in SKIN (parts as above): the lid sits inside the game head, and where it
    shows (a short neck, a high collar) it matches the neck. Notes `neck_skin` counts those openings.
    `lip` (the 'socket' / 'garment' stitch; None = everything above): {'body', 'axis'}. An opening whose rim is one simple loop of GARMENT faces
    (a boot top, a glove cuff, a shoe collar; not at the neck, not smaller than LIP_MIN_RADIUS_MM) gets an inward LIP instead of the flat cap:
    ONE row of new vertices (`_lip_row`), the rim joined to it (each quad split along its better diagonal; the rim face's role, prov 'lip') and
    the row closed like an end cap (skin: it is inside; prov 'lip'). The row has its rim vertex's Amount move. Notes `lips`, `lip_faces`,
    `lid_faces`, `lip_rims`, and `_follow` = [(new vertex, source vertices, weights)] for the other morph targets (`follow_apply`)."""
    from shell_slots import Mesh
    n = len(lay.V)
    # edges are counted by POSITION (one vertex per position), and the rim of an opening is every edge with an ODD number of faces, not only
    # the open ones (1 face): a rim that runs on through an edge the model itself uses three times (a flap or a second sheet meeting the rim)
    # would otherwise stop there, and the fan spoke at that vertex had one triangle only (a slit). At any vertex the edges with an odd face
    # count come in pairs, so with them every spoke of the fan gets exactly its partner triangle. The fan triangle of an edge is wound against
    # the edge's unpaired direction (the one more of its faces run along)
    kq = np.round(lay.V * 1e7).astype(np.int64)
    _, first, canon = np.unique(kq, axis=0, return_index=True, return_inverse=True)
    rep = first[canon.ravel()]
    if U1 is not None and (rep != np.arange(n)).any():               # copies of one position move as one along the slider (else a cap welded to
        U1 = U1[rep].copy()                                           # the first copy opens from the others at Amount 100)
    Fr = rep[lay.F]
    d = np.stack([Fr, np.roll(Fr, -1, axis=1)], axis=2).reshape(-1, 2)              # halfedge h: face h // 3
    hl = np.flatnonzero(d[:, 0] != d[:, 1])
    fwd = d[hl, 0] < d[hl, 1]
    _, inv, cnt = np.unique(np.sort(d[hl], axis=1), axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    net = np.bincount(inv, weights=np.where(fwd, 1., -1.), minlength=len(cnt))
    m_ = (cnt[inv] % 2 == 1) & (fwd == (net[inv] > 0))
    _, fi = np.unique(inv[m_], return_index=True)
    hs = hl[m_][fi]                                                                 # one halfedge per odd edge, in its unpaired direction
    hcnt = cnt[inv[m_][fi]]
    notes = {'openings': 0, 'seams': 0, 'capped': 0, 'cap_edges': 0, 'largest_mm': 0., 'through_3way': 0}
    if not (hcnt == 1).any():
        return lay, U1, notes
    pos = [tuple(x) for x in kq]
    parent = np.arange(n)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a_, b_ in d[hs]:
        ra, rb = find(a_), find(b_)
        if ra != rb:
            parent[ra] = rb
    comp = np.array([find(a_) for a_ in d[hs, 0]])
    seam = np.array([frozenset((pos[a_], pos[b_])) in seam_keys for a_, b_ in d[hs]], bool)   # a real seam edge (consecutive ring vertices)
    V, U = [*lay.V], ([*U1] if U1 is not None else None)
    F, role, part = [], [], []
    prov, follow = [], []                                             # (prov: 'endcap' for every cap face, 'lip' for a lip's)
    for cid in np.unique(comp):
        sel = hs[comp == cid]
        if not (hcnt[comp == cid] == 1).any():                        # only three-way edges: no hole there
            continue
        notes['openings'] += 1
        own = ~seam[comp == cid]
        verts = np.unique(d[sel])
        if len(verts) < 3:
            continue
        notes['through_3way'] += int((hcnt[comp == cid] > 1).sum())
        notes['seams'] += int(not own.any())                          # a seam opening the closed caps did not take (not joined all round)
        own[:] = True                                                 # every opening still open is closed WHOLE, its seam edges too
        notes['mixed'] = notes.get('mixed', 0) + int((~own).any() or seam[comp == cid].any())   # (fanning only part left open spokes)
        A, B = lay.V[d[sel, 0]], lay.V[d[sel, 1]]
        w = np.linalg.norm(B - A, axis=1) + 1e-12
        rim_c = ((A + B) / 2 * w[:, None]).sum(0) / w.sum()
        at_neck = NECK_END_CAP_SKIN and any(np.linalg.norm(rim_c - R['c']) <= NECK_END_CAP_REACH * R['r'] for R in necks)
        notes['neck_skin'] = notes.get('neck_skin', 0) + int(at_neck)
        loop = _cap_loop(d[sel], pos) if END_CAP_MESH or lip is not None else None
        if lip is not None and loop is not None and not at_neck:      # the inward lip of a garment rim (stitch 'socket' / 'garment')
            own_h = {int(a_): int(h) for a_, h in zip(d[sel, 0], sel)}
            hr = np.array([own_h[int(v)] for v in loop], np.int64)    # the halfedge that starts at each rim vertex
            Q, ln = (None, 'not a garment rim')
            if (lay.role[hr // 3] != gd.SKIN).all():
                Q, ln = _lip_row(lay.V[loop], lay.V[lay.F[hr // 3]].mean((0, 1)), lip.get('body'), lip.get('axis'))
            if Q is None:
                notes.setdefault('lips_skipped', []).append(ln)
            else:
                nl = len(loop)
                row = len(V) + np.arange(nl)
                V.extend(Q)
                if U is not None:
                    U.extend(U1[loop] + (Q - lay.V[loop]))
                follow += [(int(row[i]), np.array([int(loop[i])]), np.ones(1)) for i in range(nl)]
                Pl = lay.V[loop]
                nf = len(F)
                for i in range(nl):
                    j = (i + 1) % nl
                    a_, b_, a2, b2 = int(loop[i]), int(loop[j]), int(row[i]), int(row[j])
                    A_, B_, A2, B2 = Pl[i][None], Pl[j][None], Q[i][None], Q[j][None]
                    if min(_tri_min_angle(B_, A_, A2)[0], _tri_min_angle(B_, A2, B2)[0]) >= min(_tri_min_angle(B_, A_, B2)[0], _tri_min_angle(A_, A2, B2)[0]):
                        F += [(b_, a_, a2), (b_, a2, b2)]
                    else:
                        F += [(b_, a_, b2), (a_, a2, b2)]
                    role += [lay.role[hr[i] // 3]] * 2
                    part += [lay.part[hr[i] // 3]] * 2
                wall = len(F) - nf
                lid = cap_triangulation(Q) if END_CAP_MESH else None
                if lid is not None:
                    T, W = lid
                    ids = np.r_[row, len(V) + np.arange(len(W))]
                    V.extend(W @ Q)
                    if U is not None:
                        Uq = np.array(U[int(row[0]):int(row[0]) + nl])
                        U.extend(W @ Uq)
                    follow += [(int(ids[nl + i]), row.copy(), W[i].copy()) for i in range(len(W))]
                    mid_q = (Q + np.roll(Q, -1, 0)) / 2
                    Pm_q = np.r_[Q, W @ Q]
                    for t3 in T:
                        F.append((int(ids[t3[0]]), int(ids[t3[2]]), int(ids[t3[1]])))
                        on_q = [ii for ii in range(3) if t3[ii] < nl and t3[(ii + 1) % 3] == (t3[ii] + 1) % nl]
                        jj = int(t3[on_q[0]]) if on_q else int(np.linalg.norm(mid_q - Pm_q[t3].mean(0), axis=1).argmin())
                        role.append(lay.role[hr[jj] // 3])
                        part.append(lay.part[hr[jj] // 3])
                    nlid = len(T)
                else:
                    cq = len(V)
                    wq = np.full(nl, 1. / nl)
                    V.append(wq @ Q)
                    if U is not None:
                        U.append(wq @ np.array(U[int(row[0]):int(row[0]) + nl]))
                    follow.append((cq, row.copy(), wq))
                    for i in range(nl):
                        F.append((int(row[(i + 1) % nl]), int(row[i]), cq))
                        role.append(lay.role[hr[i] // 3])
                        part.append(lay.part[hr[i] // 3])
                    nlid = nl
                prov += ['lip'] * (len(F) - nf)
                notes['capped'] += 1
                notes['lips'] = notes.get('lips', 0) + 1
                notes['lip_faces'] = notes.get('lip_faces', 0) + wall
                notes['lid_faces'] = notes.get('lid_faces', 0) + nlid
                notes.setdefault('lip_rims', []).append(ln)
                notes['cap_edges'] += int(own.sum())
                notes['largest_mm'] = max(notes['largest_mm'], round(float(np.ptp(lay.V[verts], axis=0).max()) * 1000, 0))
                continue
        mesh = cap_triangulation(lay.V[loop]) if loop is not None and END_CAP_MESH else None
        if mesh is not None:                                          # the rim is one simple loop: triangulated in its plane, no fan
            T, W = mesh
            nl = len(loop)
            ids = np.r_[loop, len(V) + np.arange(len(W))]
            V.extend(W @ lay.V[loop])
            if U is not None:
                U.extend(W @ U1[loop])
            owner = {int(a_): int(h) for a_, h in zip(d[sel, 0], sel)}   # rim vertex -> the halfedge that starts there
            mid = (lay.V[loop] + lay.V[np.roll(loop, -1)]) / 2
            Pm = np.r_[lay.V[loop], W @ lay.V[loop]]
            for t3 in T:
                on = [i for i in range(3) if t3[i] < nl and t3[(i + 1) % 3] == (t3[i] + 1) % nl]
                j = int(t3[on[0]]) if on else int(np.linalg.norm(mid - Pm[t3].mean(0), axis=1).argmin())   # its own rim edge, else the nearest
                h = owner[int(loop[j])]
                F.append((int(ids[t3[0]]), int(ids[t3[2]]), int(ids[t3[1]])))   # wound against the rim's halfedges, like a fan triangle
                role.append(gd.SKIN if at_neck else lay.role[h // 3])
                part.append(lay.part[h // 3])
                prov.append('endcap')
            notes['capped'] += 1
            notes['meshed'] = notes.get('meshed', 0) + 1
            notes['cap_edges'] += int(own.sum())
            notes['largest_mm'] = max(notes['largest_mm'], round(float(np.ptp(lay.V[verts], axis=0).max()) * 1000, 0))
            continue
        c = len(V)
        V.append(((A + B) / 2 * w[:, None]).sum(0) / w.sum())
        if U is not None:
            UA, UB = U1[d[sel, 0]], U1[d[sel, 1]]
            U.append(((UA + UB) / 2 * w[:, None]).sum(0) / w.sum())
        for h in sel[own]:
            a_, b_ = d[h]
            F.append((b_, a_, c))
            role.append(gd.SKIN if at_neck else lay.role[h // 3])
            part.append(lay.part[h // 3])
            prov.append('endcap')
        notes['capped'] += 1
        notes['cap_edges'] += int(own.sum())
        notes['largest_mm'] = max(notes['largest_mm'], round(float(np.ptp(lay.V[verts], axis=0).max()) * 1000, 0))
    if not F:
        return lay, U1, notes
    m = Mesh(np.array(V), np.concatenate([lay.F, np.array(F, np.int64)]), np.r_[lay.role, role], np.r_[lay.part, part],
             np.r_[lay.prov, prov])
    if follow:
        notes['_follow'] = follow
    return m, (np.array(U) if U is not None else None), notes


def _part_groups(body, gd):
    """Per body part: its group (geodiv.INFLATE_GROUPS: torso, arm.l/r, leg.l/r; any other part is its own group)."""
    g = {}
    for name, parts in gd.INFLATE_GROUPS.items():
        for pn in parts:
            g[pn] = name
    return np.array([g.get(pn, pn) for pn in body.part_names])


_FACE_SAMPLES = np.array([[a, b, 1 - a - b] for a in np.linspace(0, 1, 5) for b in np.linspace(0, 1, 5) if a + b <= 1 + 1e-9])


def face_push(lay, U, body, gd, margin, fixed, slot=None, rings=(), iters=None):
    """Push garment FACES (not just vertices) clear of the base body, in place on U. A body point (vertex or face centre of the game body) of the
    same body group as the face (the leg / arm / torso it covers) that lies in front of the face, or less than `margin` behind it, along the body's
    outward normal at the face, with its projection along that normal inside the triangle, pierces it: the face's three corners move out by
    enough to put that point `margin` behind it. Corners take the largest push of their faces, along the mean outward direction. Repeated
    (`iters`, default FACE_PUSH_ITERS). `fixed` vertices (the seams) never move."""
    from scipy.spatial import cKDTree
    grp = _part_groups(body, gd)
    vpart = np.zeros(len(body.V), np.int64)
    for k in range(3):
        vpart[body.F[:, k]] = body.part
    P = np.r_[body.V, body.V[body.F].mean(1)]
    Pg = np.r_[grp[vpart], grp[body.part]]
    tree = cKDTree(P)
    G = np.flatnonzero(lay.role != gd.SKIN)
    if slot is not None and len(G):                                  # only where the base body can show (see FACE_PUSH_SEAM_MM)
        T0 = U[lay.F[G]]
        pts = np.concatenate([T0.mean(1)[:, None], T0], 1).reshape(-1, 3)   # centre and corners: a big face crossing a seam counts
        _, tri0, _ = body.closest(pts)
        away = (~np.isin(body.part[tri0], slot)).reshape(len(G), 4).any(1)
        near = np.zeros(len(pts), bool)
        for R in rings:
            A, B = R['P'], np.roll(R['P'], -1, 0)
            AB = B - A
            t_ = np.clip(((pts[:, None] - A[None]) * AB[None]).sum(2) / np.maximum((AB ** 2).sum(1), 1e-18)[None], 0, 1)
            dd = np.linalg.norm(A[None] + t_[..., None] * AB[None] - pts[:, None], axis=2).min(1)
            near |= dd < FACE_PUSH_SEAM_MM / 1000
        G = G[away | near.reshape(len(G), 4).any(1)]
    U_in = U.copy()
    reach = FACE_PUSH_REACH_MM / 1000
    E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
    notes = {'pierced': [], 'max_push_mm': 0.}
    if not len(G):
        return notes
    for it in range(FACE_PUSH_ITERS if iters is None else iters):
        T = U[lay.F[G]]
        c = T.mean(1)
        _, tri, _ = body.closest(c)
        o = body.tri_n[tri]
        fg = grp[body.part[tri]]
        nf = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
        nf /= np.maximum(np.linalg.norm(nf, axis=1), 1e-18)[:, None]
        rad = np.linalg.norm(T - c[:, None], axis=2).max(1)
        lists = tree.query_ball_point(c, rad + reach)
        need = np.zeros(len(U))
        dirs = np.zeros_like(U)
        hit = 0
        # (a) the face's own points INSIDE the body: the face moves out along the body normal by the deepest one's depth + margin (all points of
        # the face move by the same vector, so no tilt correction). A face merely closer than margin is left alone: squeezed between two body
        # surfaces (beside a belly) it can never satisfy both, and crept out 10 mm a round
        # Each pierce is shared over the corners by its barycentric weights w (corner i moves w_i * need / sum(w^2): the least movement that
        # moves that point by `need`), so a pierce at one corner moves that corner only; corners already clear are not dragged out with it
        dsa = body.measure(np.einsum('kj,fjd->fkd', _FACE_SAMPLES, T).reshape(-1, 3))['d'].reshape(len(G), -1)
        nd = np.where((dsa < 0) & (dsa > -reach), margin - dsa, 0.)                 # need per face sample
        cw = _FACE_SAMPLES / (_FACE_SAMPLES ** 2).sum(1, keepdims=True)              # w / sum(w^2) per sample
        corner = (nd[:, :, None] * cw[None]).max(1)                                  # per face corner: its largest share
        for gi in np.flatnonzero(corner.max(1) > 0):
            hit += 1
            for k, v in enumerate(lay.F[G[gi]]):
                if corner[gi, k] > need[v]:
                    need[v] = corner[gi, k]
                    dirs[v] = o[gi]
        # (b) body points (the sharp knee) inside the face's footprint, in front of it or closer than margin
        for gi, idx in enumerate(lists):
            if not idx:
                continue
            idx = np.asarray(idx)
            idx = idx[Pg[idx] == fg[gi]]
            if not len(idx):
                continue
            on = float(o[gi] @ nf[gi])
            if abs(on) < FACE_PUSH_MIN_COS:                           # face far from facing along the body normal: no meaningful footprint
                continue
            A, B, C = T[gi]
            p = P[idx]
            t = ((p - A) @ nf[gi]) / on                               # distance from the face to the point along o (> 0: point in front)
            q = p - t[:, None] * o[gi]                                # the point's footprint on the face plane
            v0, v1, v2 = B - A, C - A, q - A
            d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
            d20, d21 = v2 @ v0, v2 @ v1
            den = d00 * d11 - d01 * d01
            if abs(den) < 1e-18:
                continue
            bb = (d11 * d20 - d01 * d21) / den
            cc = (d00 * d21 - d01 * d20) / den
            inside = (bb >= -.02) & (cc >= -.02) & (bb + cc <= 1.02)
            sel = inside & (t > 0) & (t < FACE_PUSH_POKE_MM / 1000)    # the point really pokes through the face
            if not sel.any():
                continue
            w = np.clip(np.c_[1 - bb[sel] - cc[sel], bb[sel], cc[sel]], 0, 1)
            w /= w.sum(1, keepdims=True)
            share = ((t[sel] + margin)[:, None] * w / (w ** 2).sum(1, keepdims=True)).max(0)   # t is measured along o
            hit += 1
            for k, v in enumerate(lay.F[G[gi]]):
                if share[k] > need[v]:                                # each corner takes its single largest share (averaging directions
                    need[v] = share[k]                                # left faces short of clear)
                    dirs[v] = o[gi]
        notes['pierced'].append(hit)
        if not hit:
            break
        D = dirs * need[:, None]
        for _ in range(FACE_PUSH_SPREAD):                             # spread: a vertex takes its neighbours' mean push when that is larger
            acc = np.zeros_like(D)
            cnt = np.zeros(len(D))
            for x, y in ((E[:, 0], E[:, 1]), (E[:, 1], E[:, 0])):
                np.add.at(acc, x, D[y])
                np.add.at(cnt, x, 1)
            avg = acc / np.maximum(cnt, 1)[:, None]
            take = np.linalg.norm(avg, axis=1) > np.linalg.norm(D, axis=1)
            D[take] = avg[take]
            D[fixed] = 0.
        mv = (np.linalg.norm(D, axis=1) > 0) & ~fixed
        U[mv] += D[mv]
        need = np.linalg.norm(D, axis=1)
        notes['max_push_mm'] = max(notes['max_push_mm'], round(float(need[mv].max()) * 1000, 1) if mv.any() else 0.)
    return notes


def seam_blend(lay, body, ring_v, gd):
    """Move the layer's exposed skin vertices (not on a garment, not on a ring) within SEAM_BLEND_MM of a seam, measured along the layer, onto
    the game body (SKIN_OUT_MM out), by 1 - smoothstep(distance / SEAM_BLEND_MM). Faces the move would turn over have their moves halved
    (fold_guard). In place on lay.V; returns notes."""
    from scipy import sparse
    from scipy.sparse import csgraph
    if SEAM_BLEND_MM <= 0 or not len(ring_v):
        return {}
    E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
    wt = np.linalg.norm(lay.V[E[:, 0]] - lay.V[E[:, 1]], axis=1) + 1e-12
    nV = len(lay.V)
    G = sparse.coo_matrix((np.r_[wt, wt], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nV, nV)).tocsr()
    d = csgraph.dijkstra(G, directed=False, indices=ring_v, min_only=True, limit=SEAM_BLEND_MM / 1000 * 1.01)
    d = np.where(np.isfinite(d), d, 1e3)
    x = np.clip((d - SEAM_FULL_MM / 1000) / ((SEAM_BLEND_MM - SEAM_FULL_MM) / 1000), 0, 1)
    wb = 1 - x * x * (3 - 2 * x)                                      # 1 up to SEAM_FULL_MM, 0 from SEAM_BLEND_MM
    skin_v = np.unique(lay.F[lay.role == gd.SKIN])
    gar_v = np.unique(lay.F[lay.role != gd.SKIN])
    sv = np.setdiff1d(skin_v, np.r_[gar_v, ring_v])
    sv = sv[wb[sv] > 0]
    if not len(sv):
        return {'vertices': 0}
    _, tri, w = body.closest(lay.V[sv])
    Q = w[:, :1] * body.A[tri] + w[:, 1:2] * body.B[tri] + w[:, 2:] * body.C[tri] + body.tri_n[tri] * SKIN_OUT_MM / 1000
    Vb = lay.V.copy()
    Vb[sv] += (Q - lay.V[sv]) * wb[sv, None]
    moved = np.linalg.norm(Vb[sv] - lay.V[sv], axis=1)
    fg = fold_guard(lay, Vb)
    lay.V[:] = Vb
    return {'vertices': int(len(sv)), 'max_move_mm': round(float(moved.max()) * 1000, 1), 'fold_guard': fg}


def amount_morph(lay, body, ring_v, gd, rings=(), slot=None):
    """Amount 100: generated skin inside the game body goes out onto it, then the garment is moved out of the body (FILL_MODE: geodiv.coherent_fill
    with the ring vertices pinned, or the legacy geodiv.fill_grouped + face push) with the fold guards. Ring vertices never move."""
    import pieces as pc
    from shell_slots import Mesh
    legacy = _legacy_fill()
    V = lay.V.copy()
    skin_v = np.unique(lay.F[lay.role == gd.SKIN])
    gar_v = np.unique(lay.F[lay.role != gd.SKIN])
    sv = np.setdiff1d(skin_v, np.r_[gar_v, ring_v])
    notes = {'fill_mode': FILL_MODE}
    if (INFLATE_LAYERS or legacy) and len(gar_v):
        deep = float(np.percentile(body.measure(V[gar_v])['d'], 5)) * 1000
        notes['inflate'] = {'garment_p5_depth_mm': round(deep, 1)}
        if deep < -gd.INFLATE_TRIGGER_MM:
            im = Mesh(V, lay.F, lay.role, lay.part, lay.prov)
            notes['inflate']['passes'] = [gd.inflate_to_body(im, body) for _ in range(gd.INFLATE_PASSES)]
            V = im.V.copy()
            V[ring_v] = lay.V[ring_v]
    if len(sv):
        d, tri, w = body.closest(V[sv])
        Q = w[:, :1] * body.A[tri] + w[:, 1:2] * body.B[tri] + w[:, 2:] * body.C[tri]
        n = body.tri_n[tri]
        if SKIN_TO_BODY:                                              # all exposed skin onto the body: any neighbour's garment (pushed out of
            V[sv] = Q + n * SKIN_OUT_MM / 1000                       # the body) is then outside it (elf: thigh skin over a tall boot's top)
            notes['skin_onto_body'] = int(len(sv))
        else:
            inside = ((V[sv] - Q) * n).sum(1) < SKIN_OUT_MM / 1000
            V[sv[inside]] = Q[inside] + n[inside] * SKIN_OUT_MM / 1000
            notes['skin_moved_out'] = int(inside.sum())
    tmp = Mesh(V, lay.F, lay.role, lay.part, lay.prov)
    margin = gd.fl.DEFAULTS['margin_pct'] / 100 * body.H
    if legacy:
        U1, notes['fill'] = gd.fill_grouped(tmp, body, margin)
    else:
        U1, notes['fill'] = gd.coherent_fill(tmp, body, margin, ring_v=ring_v)
    failed = [g for g, v in notes['fill'].items() if isinstance(v, str)]
    if failed:
        notes['warnings'] = [f'fill failed for group {g}: {notes["fill"][g]}' for g in failed]
    if RING_TAPER_MM > 0 and len(rings) and len(ring_v):
        from scipy import sparse
        from scipy.sparse import csgraph
        E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
        wt = np.linalg.norm(lay.V[E[:, 0]] - lay.V[E[:, 1]], axis=1) + 1e-12
        nV = len(lay.V)
        G = sparse.coo_matrix((np.r_[wt, wt], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nV, nV)).tocsr()
        d = csgraph.dijkstra(G, directed=False, indices=ring_v, min_only=True, limit=RING_TAPER_MM / 1000 * 1.01)
        d = np.where(np.isfinite(d), d, 1e3)                         # distance ALONG THE LAYER from the seam: a garment that only overlaps the
        x = np.clip(d / (RING_TAPER_MM / 1000), 0, 1)                # seam (a tall boot) is not connected to it and is pushed out in full
        w = x * x * (3 - 2 * x)
        U1 = V + (U1 - V) * w[:, None]                               # from V: exposed skin stays ON the body up to the seam (fading from
        notes['ring_taper_vertices'] = int((w < 1).sum())            # lay.V kept the generator's shape within 5 cm of it: a crease)
    notes['fold_guard'] = fold_guard(lay, U1)                         # before the face push: it would halve the pushes again
    push_iters = LEGACY_FACE_PUSH_ITERS if legacy else FACE_PUSH_ITERS
    if push_iters:                                                    # after the seam fade: a face the body still pierces is pushed in full
        fixed = np.zeros(len(U1), bool)
        fixed[ring_v] = True
        U_pre = U1.copy()
        notes['face_push'] = face_push(lay, U1, body, gd, margin, fixed, slot, rings, iters=push_iters)
        notes['face_push']['fold_guard'] = fold_guard(type('M', (), {'V': U_pre, 'F': lay.F, 'role': lay.role})(), U1)   # scales back only the push on faces it flips
        n0 = np.cross(lay.V[lay.F[:, 1]] - lay.V[lay.F[:, 0]], lay.V[lay.F[:, 2]] - lay.V[lay.F[:, 0]])
        n1 = np.cross(U1[lay.F[:, 1]] - U1[lay.F[:, 0]], U1[lay.F[:, 2]] - U1[lay.F[:, 0]])
        notes['face_push']['faces_flipped_after'] = int(((n0 * n1).sum(1) < 0).sum())
    if LAYER_GUARD:
        notes['fill_layer_guard'] = pc.fill_layer_guard(lay, U1, gd)
    if HIDDEN_STAY_MM > 0 and slot is not None:
        notes['hidden_kept'] = keep_hidden(lay, U1, body, gd, slot)
    U1[ring_v] = lay.V[ring_v]
    return U1, notes


HIDDEN_STAY_MM = 5.0         # Amount 100: garment OUTSIDE the layer's slot that lies wholly inside the body at Amount 0 (deeper than this at its
                             # centre and corners) is hidden by the neighbouring layer there, and stays (a plate cop's lower lining 7-15 mm inside
                             # the shin was pushed out below the cop as a flap: magic plate mail 15). Garment only partly sunk in is still pushed


def keep_hidden(lay, U1, body, gd, slot):
    """In place on U1: garment vertices outside the layer's slot that lie inside the body at Amount 0 keep their Amount 0 position, in full from
    HIDDEN_STAY_MM deep, fading to the normal push at the body surface (vertices of skin faces, and garment in the slot, are pushed as before).
    Deliberate (Codex review 2026-11-25 item 3, tried and reverted): a vertex shared with a face that shows at Amount 0 is also kept, so such a
    face can sink back into the body at Amount 100 exactly as far as it is at Amount 0; requiring every face of the vertex to be buried (and
    keeping shown corners out) brought back the flap below the plate cop that this rule is for."""
    gv = np.unique(lay.F[lay.role != gd.SKIN])
    gv = np.setdiff1d(gv, np.unique(lay.F[lay.role == gd.SKIN]))
    if not len(gv):
        return 0
    ms = body.measure(lay.V[gv])
    out_slot = ~np.isin(np.asarray(ms['part']), slot)
    w = np.clip(-ms['d'] / (HIDDEN_STAY_MM / 1000), 0, 1) * out_slot
    v = gv[w > 0]
    U1[v] = U1[v] + (lay.V[v] - U1[v]) * w[w > 0, None]
    return int(len(v))


def _seg_tri(P0, P1, T, params=False):
    """Per row: does segment P0-P1 pass through triangle T (Moller-Trumbore, both ends included)? With params: (hit, t along the segment,
    barycentric u, v in T)."""
    e1, e2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]
    d = P1 - P0
    h = np.cross(d, e2)
    a = (e1 * h).sum(1)
    ok = np.abs(a) > 1e-14
    f = 1 / np.where(ok, a, 1.)
    s = P0 - T[:, 0]
    u = f * (s * h).sum(1)
    q = np.cross(s, e1)
    v = f * (d * q).sum(1)
    t = f * (e2 * q).sum(1)
    hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1)
    return (hit, t, u, v) if params else hit


def _bary(P, T):
    """Barycentric coordinates of points P (projected) in triangles T, per row."""
    v0, v1, v2 = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0], P - T[:, 0]
    d00, d01, d11 = (v0 * v0).sum(1), (v0 * v1).sum(1), (v1 * v1).sum(1)
    d20, d21 = (v2 * v0).sum(1), (v2 * v1).sum(1)
    den = np.where(np.abs(d00 * d11 - d01 * d01) > 1e-24, d00 * d11 - d01 * d01, 1.)
    b = (d11 * d20 - d01 * d21) / den
    c = (d00 * d21 - d01 * d20) / den
    return np.c_[1 - b - c, b, c]


def wall_sides(lay, body, gd):
    """Per face: +1 garment facing away from the body (an outer wall), -1 garment facing it (an inner wall: the generator makes cloth and armour
    as closed thin slabs, outer surface + an inward-facing one 5-15 mm inside), 0 skin, caps, strips and edge-on faces (rims)."""
    T = lay.V[lay.F]
    nf = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    nf /= np.maximum(np.linalg.norm(nf, axis=1), 1e-18)[:, None]
    _, tri, _ = body.closest(T.mean(1))
    dot = (nf * body.tri_n[tri]).sum(1)
    side = np.where(dot > WALL_SIDE_COS, 1, np.where(dot < -WALL_SIDE_COS, -1, 0))
    side[(lay.role == gd.SKIN) | np.isin(lay.prov, ['cap', 'endcap', 'seamband', 'skinfill', 'backing'])] = 0
    return side


def _pair_hits(X, F, pi, po):
    """For face pairs (inner pi, outer po): every edge of one passing through the other, where neither end of the edge is a corner the two
    faces share (pairs sharing an edge are neighbours, not crossings). Returns (pair index, barycentric weights of the crossing point ON THE
    INNER FACE (n, 3))."""
    A, B = X[F[pi]], X[F[po]]
    FA, FB = F[pi], F[po]
    nshare = (FA[:, :, None] == FB[:, None, :]).any(2).sum(1)
    out_k, out_w = [], []
    for k in range(3):
        k1 = (k + 1) % 3
        # an inner edge through the outer face: the point on the inner face's edge k -> k1
        ok = nshare < 2
        okA = ok & ~(FA[:, [k]] == FB).any(1) & ~(FA[:, [k1]] == FB).any(1)
        hit, t, _, _ = _seg_tri(A[:, k], A[:, k1], B, params=True)
        idx = np.flatnonzero(hit & okA)
        w = np.zeros((len(idx), 3))
        w[:, k], w[:, k1] = 1 - t[idx], t[idx]
        out_k.append(idx)
        out_w.append(w)
        # an outer edge through the inner face: the point inside the inner face
        okB = ok & ~(FB[:, [k]] == FA).any(1) & ~(FB[:, [k1]] == FA).any(1)
        hit, _, u, v = _seg_tri(B[:, k], B[:, k1], A, params=True)
        idx = np.flatnonzero(hit & okB)
        out_k.append(idx)
        out_w.append(np.c_[1 - u[idx] - v[idx], u[idx], v[idx]])
    return np.concatenate(out_k), np.concatenate(out_w)


def wall_crossings(X, F, side, reach=None):
    """Pairs (inner face, outer face) of a garment that pass through each other (an edge of one through the other, an edge not ending at a
    corner they share; pairs sharing an edge are left out), at positions X. Returns (inner ids, outer ids)."""
    from scipy.spatial import cKDTree
    I, O = np.flatnonzero(side < 0), np.flatnonzero(side > 0)
    if not len(I) or not len(O):
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    T = X[F]
    c = T.mean(1)
    rad = np.linalg.norm(T - c[:, None], axis=2).max(1)
    tree = cKDTree(c[O])
    lists = tree.query_ball_point(c[I], rad[I] + rad[O].max() + 1e-6)
    pi = np.repeat(I, [len(x) for x in lists])
    if not len(pi):
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    po = O[np.concatenate([np.asarray(x, np.int64) for x in lists])]
    close = np.linalg.norm(c[pi] - c[po], axis=1) <= rad[pi] + rad[po]
    pi, po = pi[close], po[close]
    k, _ = _pair_hits(X, F, pi, po)
    k = np.unique(k)
    return pi[k], po[k]


WALL_CLEAR = True            # the inner wall of a garment slab must stay behind the outer surface over it: where the polygon reduction (or the
WALL_GAP_MM = 1.5            # Amount push) made them cross, its back showed through (red in the viewer; magic leather 08). The inner wall's
WALL_MAX_MM = 15.0           # free vertices move inward until it is WALL_GAP_MM behind, at most WALL_MAX_MM in all (it is only ever seen from
WALL_ROUNDS = 10             # inside an opening, so moving it in is safe); outer walls, skin and the rings never move
WALL_SIDE_COS = 0.3
WALL_TURN_OUTER_DEG = 25.0   # a clearance move may tilt an outer-wall face (it shows) at most this much, any other face at most WALL_TURN_DEG
WALL_TURN_DEG = 60.0


def wall_clearance(lay, X, side, fixed):
    """Move inner-wall vertices of the positions X (in place) inward until no inner face passes through an outer one. For each crossing pair the
    inner face must lie WALL_GAP_MM behind the outer face's plane wherever the two overlap along the outer normal: sample points of both faces,
    and the points where an edge of one passes through the other, give the need at a point of the inner face, shared over its corners by
    barycentric weight (least-norm share, the corner keeps its largest), along the outer face's inward normal. Vertices only of outer-wall
    faces, of skin faces and `fixed` ones are pinned. A move that turns any face (an outer one by WALL_TURN_OUTER_DEG, any other by
    WALL_TURN_DEG) from how it was when this started is taken back. Returns notes."""
    from shell_slots import SKIN
    F = lay.F
    pinned = fixed.copy()
    pinned[np.unique(F[side > 0])] = True                             # outer-wall vertices stay, except at a rim (a vertex of inner faces too:
    pinned[np.unique(F[side < 0])] = False                            # a thin low-poly slab's walls meet at one edge, its inner faces have only
    pinned[np.unique(F[lay.role == SKIN])] = True                     # rim corners and one free one), skin and rings always
    pinned |= fixed
    gap, cap = WALL_GAP_MM / 1000, WALL_MAX_MM / 1000
    X0 = X.copy()
    n_start = np.cross(X0[F[:, 1]] - X0[F[:, 0]], X0[F[:, 2]] - X0[F[:, 0]])
    a_start = np.linalg.norm(n_start, axis=1)
    live = a_start > 1e-12
    lim = np.where(side > 0, np.cos(np.radians(WALL_TURN_OUTER_DEG)), np.cos(np.radians(WALL_TURN_DEG)))
    vf = [[] for _ in range(len(X))]
    for f, tri in enumerate(F):
        for v in tri:
            vf[v].append(f)
    S = _FACE_SAMPLES
    cw = S / (S ** 2).sum(1, keepdims=True)
    first, refused, rnd = None, 0, 0
    best, best_X = None, X.copy()
    pi = po = np.zeros(0, np.int64)
    for rnd in range(WALL_ROUNDS):
        pi, po = wall_crossings(X, F, side)
        first = len(pi) if first is None else first
        if best is None or len(pi) < best:                            # the state with the fewest crossings is kept: a round that makes more
            best, best_X = len(pi), X.copy()                          # (a moved rim corner meeting another sheet) ends the clearance
        elif len(pi) > best:
            break
        if not len(pi):
            break
        Ti, To = X[F[pi]], X[F[po]]
        ng = np.cross(To[:, 1] - To[:, 0], To[:, 2] - To[:, 0])
        ng /= np.maximum(np.linalg.norm(ng, axis=1), 1e-18)[:, None]
        nf = np.cross(Ti[:, 1] - Ti[:, 0], Ti[:, 2] - Ti[:, 0])
        nf /= np.maximum(np.linalg.norm(nf, axis=1), 1e-18)[:, None]
        corner = np.zeros((len(pi), 3))
        # (a) points of the inner face in front of (or within gap behind) the outer face, over it
        P = np.einsum('kj,fjd->fkd', S, Ti)                                       # (pairs, samples, 3)
        sd = ((P - To[:, None, 0]) * ng[:, None]).sum(2)
        Pp = P - sd[..., None] * ng[:, None]
        w = _bary(Pp.reshape(-1, 3), np.repeat(To, len(S), axis=0)).reshape(len(pi), len(S), 3)
        need = np.where((w >= -1e-6).all(2) & (sd > -gap), sd + gap, 0.)
        corner = np.maximum(corner, (need[:, :, None] * cw[None]).max(1))
        # (b) points of the outer face with the inner face in front of them (projected along the outer normal onto the inner face)
        Q = np.einsum('kj,fjd->fkd', S, To)
        den = (ng * nf).sum(1)
        den = np.where(np.abs(den) > 1e-6, den, -1e-6)
        t = -((Q - Ti[:, None, 0]) * nf[:, None]).sum(2) / den[:, None]            # inner face point = Q + t ng
        Pf = Q + t[..., None] * ng[:, None]
        wf = _bary(Pf.reshape(-1, 3), np.repeat(Ti, len(S), axis=0)).reshape(len(pi), len(S), 3)
        ok = (wf >= -1e-6).all(2) & (t > -gap)
        nd = np.where(ok, t + gap, 0.)
        sh = np.clip(wf, 0, None) / np.maximum((wf ** 2).sum(2, keepdims=True), 1e-12)
        corner = np.maximum(corner, (nd[..., None] * sh).max(1))
        # (c) the crossing points themselves (two thin triangles can cross between both sample grids): there the inner face needs `gap`
        hk, hw = _pair_hits(X, F, pi, po)
        if len(hk):
            share_c = hw * gap / np.maximum((hw ** 2).sum(1, keepdims=True), 1e-12)
            np.maximum.at(corner, hk, share_c)
        need_v = np.zeros(len(X))
        dirs = np.zeros_like(X)
        for k in range(3):
            v = F[pi, k]
            np.maximum.at(need_v, v, corner[:, k])
            np.add.at(dirs, v, -ng * corner[:, k:k + 1])
        need_v[pinned] = 0.
        mv = np.flatnonzero(need_v > 1e-7)
        if not len(mv):
            break
        X_prev = X.copy()
        dn = dirs[mv] / np.maximum(np.linalg.norm(dirs[mv], axis=1), 1e-18)[:, None]
        X[mv] += dn * need_v[mv, None]
        D = X[mv] - X0[mv]                                                        # at most WALL_MAX_MM from where it started
        L = np.linalg.norm(D, axis=1)
        X[mv] = X0[mv] + D * np.minimum(1., cap / np.maximum(L, 1e-18))[:, None]
        moved = set(mv.tolist())
        for _ in range(6):                                                        # take back moves that turn a face
            fs = np.unique(np.concatenate([np.asarray(vf[v], np.int64) for v in moved])) if moved else np.zeros(0, np.int64)
            if not len(fs):
                break
            n1 = np.cross(X[F[fs, 1]] - X[F[fs, 0]], X[F[fs, 2]] - X[F[fs, 0]])
            cs = (n_start[fs] * n1).sum(1) / np.maximum(a_start[fs] * np.linalg.norm(n1, axis=1), 1e-30)
            bad = fs[live[fs] & (cs < lim[fs])]
            if not len(bad):
                break
            back = [v for v in np.unique(F[bad]).tolist() if v in moved]
            if not back:
                break
            X[back] = X_prev[back]
            refused += len(back)
            moved -= set(back)
        if not moved:
            break
    X[:] = best_X
    disp = np.linalg.norm(X - X0, axis=1)
    left = len(wall_crossings(X, F, side)[0]) if first else 0
    n1 = np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])
    turned = int((live & ((n_start * n1).sum(1) < 0)).sum())
    return {'crossing_pairs': first, 'left': int(left), 'rounds': rnd + 1 if first else 0, 'vertices_moved': int((disp > 1e-6).sum()),
            'max_move_mm': round(float(disp.max()) * 1000, 1) if len(disp) else 0., 'moves_taken_back': int(refused), 'faces_turned_over': turned}


def slider_fold_guard(m, U1, rounds=12, pinned=None):
    """No face may turn over ANYWHERE along the Amount slider: per face, its area along its ORIGINAL normal is a quadratic in the slider t
    (n0 . (e1 + t d1) x (e2 + t d2)); its minimum over [0, 1] (both ends and an interior minimum) must stay above 0.1 % of the start. Offending
    faces get their vertices' moves halved, every face re-checked each round; after `rounds` halvings the moves are removed (the face is then
    exactly as at Amount 0, which is fine). Faces with no area to start with (on a ring edge) are skipped. In place on U1.
    Coherent mode (PATCH_FOLD_GUARD): `patch_fold_guard` instead of halving / zeroing, with `pinned` (default: the vertices with no move)."""
    V, F = m.V, m.F
    e1, e2 = V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]
    n0 = np.cross(e1, e2)
    a0 = (n0 * n0).sum(1)
    live = a0 > 1e-16
    D = U1 - V
    if _patch_guards():                                               # (2026-12-04) the patch fallback instead of halving / zeroing

        def turning(Dx):
            d1, d2 = Dx[F[:, 1]] - Dx[F[:, 0]], Dx[F[:, 2]] - Dx[F[:, 0]]
            b_ = (n0 * (np.cross(e1, d2) + np.cross(d1, e2))).sum(1)
            c_ = (n0 * np.cross(d1, d2)).sum(1)
            tm = np.clip(np.where(c_ > 0, -b_ / np.where(c_ > 0, 2 * c_, 1.), 1.), 0, 1)
            return live & (np.minimum(a0 + b_ + c_, a0 + b_ * tm + c_ * tm * tm) <= 1e-3 * a0)
        pn = patch_fold_guard(V, F, D, turning, pinned)
        U1[:] = V + D
        return {'faces_turning_over': pn['faces'], 'rounds': pn['rounds'], 'left': pn['left'], 'patch': pn}
    first, it, bad = None, 0, np.zeros(len(F), bool)
    for it in range(rounds + 60):
        d1, d2 = D[F[:, 1]] - D[F[:, 0]], D[F[:, 2]] - D[F[:, 0]]
        b_ = (n0 * (np.cross(e1, d2) + np.cross(d1, e2))).sum(1)
        c_ = (n0 * np.cross(d1, d2)).sum(1)
        tm = np.clip(np.where(c_ > 0, -b_ / np.where(c_ > 0, 2 * c_, 1.), 1.), 0, 1)
        fmin = np.minimum(a0 + b_ + c_, a0 + b_ * tm + c_ * tm * tm)
        bad = live & (fmin <= 1e-3 * a0)
        first = int(bad.sum()) if first is None else first
        if not bad.any():
            break
        D[np.unique(F[bad])] *= 0. if it >= rounds - 1 else .5
    U1[:] = V + D
    return {'faces_turning_over': first, 'rounds': it, 'left': int(bad.sum())}


def _legacy_fill():
    """True for FILL_MODE 'legacy' (the whole Amount fill as before 2026-12-02), False for 'coherent'."""
    if FILL_MODE not in ('coherent', 'legacy'):
        raise ValueError(f"FILL_MODE must be 'coherent' or 'legacy', got {FILL_MODE!r}")
    return FILL_MODE == 'legacy'


def _average_guards():
    return AVERAGE_FOLD_GUARD and not _legacy_fill()


def _patch_guards():
    return PATCH_FOLD_GUARD and not _legacy_fill()


def _vertex_adjacency(F, n):
    """(csr adjacency of the vertex graph of faces F over n vertices, degree per vertex)."""
    from scipy import sparse
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    A = sparse.coo_matrix((np.ones(2 * len(E)), (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    return A, np.asarray(A.sum(1)).ravel()


def patch_fold_guard(V, F, D, turning, pinned=None, rounds=None):
    """The strict fold guards' fallback in coherent mode (PATCH_FOLD_GUARD, 2026-12-04), in place on the displacement D (n, 3). `turning(D)` -> bool
    per face; faces thinner than PATCH_SLIVER_MM at Amount 0 are not checked. While faces turn: their corners + k rings around them (k from
    PATCH_RINGS) take the harmonic interpolation of the move at the patch's border (PATCH_SMOOTH Jacobi rounds of 'the mean of the neighbours',
    every vertex outside the patch fixed), so the patch moves WITH its surroundings and no single vertex is held back. A round is kept only when
    fewer faces turn; a rejected one widens the patch (k + 1, up to PATCH_MAX_RINGS, then stop). Faces still turning: a bump (1 at their corners,
    about 1/2 and 1/4 one and two rings out) scales the move by 1 - a, a in PATCH_SHRINK, the a with the fewest turned faces kept (none if no a
    helps). What then still turns is left (a small fold rather than a stuck vertex). Pinned vertices (`pinned`, default: those with no move at
    all: seam rings, the seam band, garment kept hidden) are set to no move and stay. Returns notes {faces (first), left, rounds, rejected,
    vertices (moved by a kept round), shrink (the a kept, 0 = none), slivers (sliver faces turned, not checked)}."""
    n = len(V)
    pinned = np.linalg.norm(D, axis=1) <= 1e-9 if pinned is None else np.asarray(pinned, bool)
    D[pinned] = 0.
    rounds = PATCH_ROUNDS if rounds is None else rounds
    T = V[F]
    longest = np.linalg.norm(T - np.roll(T, -1, axis=1), axis=2).max(1)
    height = np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1) / np.maximum(longest, 1e-12)
    thick = height >= PATCH_SLIVER_MM / 1000

    def check(Dx):
        return turning(Dx) & thick
    bad = check(D)
    nb = first = int(bad.sum())
    notes = {'faces': first, 'left': first, 'rounds': 0, 'rejected': 0, 'vertices': 0, 'shrink': 0.}
    if first:
        A, deg = _vertex_adjacency(F, n)
        inv = 1. / np.maximum(deg, 1)

        def grow(mask, k):
            for _ in range(k):
                mask = mask | (A @ mask.astype(np.float64) > 0)
            return mask
        k, it, moved = PATCH_RINGS, 0, np.zeros(n, bool)
        for it in range(rounds):
            if not nb:
                break
            core = np.zeros(n, bool)
            core[F[bad].ravel()] = True
            free = np.flatnonzero(grow(core, k) & ~pinned & (deg > 0))
            Dt = D.copy()
            for _ in range(PATCH_SMOOTH):
                Dt[free] = (A @ Dt)[free] * inv[free, None]
            bt = check(Dt)
            if int(bt.sum()) < nb:                                    # kept: fewer faces turn
                D[:] = Dt
                bad, nb = bt, int(bt.sum())
                moved[free] = True
            else:                                                     # rejected: a wider patch, or stop
                notes['rejected'] += 1
                if k >= PATCH_MAX_RINGS:
                    break
                k += 1
        notes['rounds'] = it + 1
        notes['vertices'] = int(moved.sum())
        if nb and PATCH_SHRINK:
            core = np.zeros(n, bool)
            core[F[bad].ravel()] = True
            P = grow(core, 2)
            bump = core.astype(np.float64)
            for _ in range(2):                                        # 1 at the corners, about 1/2 and 1/4 one and two rings out, 0 beyond
                bump = np.where(P, np.maximum(bump, 0.5 * (A @ bump) * inv), 0.)
            bump[pinned] = 0.
            D0 = D.copy()
            for a in PATCH_SHRINK:
                Dt = D0 * (1. - a * bump)[:, None]
                bt = check(Dt)
                if int(bt.sum()) < nb:
                    D[:] = Dt
                    bad, nb = bt, int(bt.sum())
                    notes['shrink'] = float(a)
                if not nb:
                    break
    notes['left'] = nb
    notes['slivers'] = int((turning(D) & ~thick).sum())
    return notes


def average_fold_guard(m, U1, rounds=AVERAGE_FOLD_ROUNDS, deg=90.):
    """Coherent fold guard (2026-12-02, run before fold_guard / slider_fold_guard): the corners of a garment face the morph turns further than
    `deg` take the MEAN move of their turned faces' corners (a face moved by one vector cannot turn; nothing is pulled back, so no coverage is lost
    and the pieces lying on it go along). Skin faces (the generator's skin moved onto the body) halve their skin-only vertices' moves. Repeated
    up to `rounds`; in place on U1. Whatever still turns is left to the strict guard after it."""
    V, F = m.V, m.F
    n0 = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    live = np.linalg.norm(n0, axis=1) > 1e-10
    from shell_slots import SKIN
    D = U1 - V
    skin = m.role == SKIN
    gverts = np.unique(F[~skin])
    per, bad, it = [], np.zeros(len(F), bool), 0
    for it in range(rounds):
        X = V + D
        n1 = np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])
        cs = (n0 * n1).sum(1) / np.maximum(np.linalg.norm(n0, axis=1) * np.linalg.norm(n1, axis=1), 1e-18)
        bad = live & (cs < np.cos(np.radians(deg)))
        if not bad.any():
            break
        gb = np.flatnonzero(bad & ~skin)
        sb = bad & skin
        per.append(int(len(gb)))
        if len(gb):
            mean = D[F[gb]].mean(1)
            acc = np.zeros_like(D)
            cnt = np.zeros(len(V))
            for k in range(3):
                np.add.at(acc, F[gb, k], mean)
                np.add.at(cnt, F[gb, k], 1)
            v = cnt > 0
            D[v] = acc[v] / cnt[v, None]
        if sb.any():
            D[np.setdiff1d(np.unique(F[sb]), gverts)] *= .5
    U1[:] = V + D
    return {'garment_faces_per_round': per, 'left_folded': int(bad.sum()), 'rounds': it}


def fold_guard(m, U1, rounds=10, deg=90.):
    """Any face (skin or garment) the Amount morph turns further than `deg` has its vertices' moves halved until none is (in place). In coherent
    mode average_fold_guard runs first (its notes under 'average'); with PATCH_FOLD_GUARD the vertices with no move before it stay pinned."""
    pinned = np.linalg.norm(U1 - m.V, axis=1) <= 1e-9 if _patch_guards() else None
    pre = average_fold_guard(m, U1, AVERAGE_FOLD_ROUNDS, deg) if _average_guards() else None
    res = _fold_guard_halve(m, U1, rounds, deg, pinned)
    if pre is not None:
        res['average'] = pre
    return res


def _fold_guard_halve(m, U1, rounds=10, deg=90., pinned=None):
    n0 = np.cross(m.V[m.F[:, 1]] - m.V[m.F[:, 0]], m.V[m.F[:, 2]] - m.V[m.F[:, 0]])
    D = U1 - m.V
    if _patch_guards():                                               # (2026-12-04) the patch fallback instead of halving / zeroing
        nn0 = np.linalg.norm(n0, axis=1)
        live = nn0 > 1e-10
        lim = np.cos(np.radians(deg))

        def turning(Dx):
            X = m.V + Dx
            n1 = np.cross(X[m.F[:, 1]] - X[m.F[:, 0]], X[m.F[:, 2]] - X[m.F[:, 0]])
            return live & ((n0 * n1).sum(1) / np.maximum(nn0 * np.linalg.norm(n1, axis=1), 1e-18) < lim)
        pn = patch_fold_guard(m.V, m.F, D, turning, pinned)
        U1[:] = m.V + D
        return {'faces_folded': pn['faces'], 'left_folded': pn['left'], 'patch': pn}
    first = None
    bad = np.zeros(len(m.F), bool)
    for it in range(rounds):
        X = m.V + D
        n1 = np.cross(X[m.F[:, 1]] - X[m.F[:, 0]], X[m.F[:, 2]] - X[m.F[:, 0]])
        cs = (n0 * n1).sum(1) / np.maximum(np.linalg.norm(n0, axis=1) * np.linalg.norm(n1, axis=1), 1e-18)
        bad = cs < np.cos(np.radians(deg))
        first = int(bad.sum()) if first is None else first
        if not bad.any():
            break
        D[np.unique(m.F[bad])] *= 0. if it == rounds - 1 else .5
    U1[:] = m.V + D
    return {'faces_folded': first, 'left_folded': int(bad.sum())}


def _halfedges(lay):
    """{(a, b): number of faces with the directed edge a -> b}. Triangles with no area (three corners on one ring edge, kept so the open edge
    stays the ring edge) are not counted: they draw nothing and join nothing; two real faces on a seam edge still count as two."""
    h = {}
    V, F = lay.V, lay.F
    area2 = np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1)
    for f in F[area2 > 1e-10].tolist():
        for e in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            h[e] = h.get(e, 0) + 1
    return h


def _ring_edge_use(lay, R, h=None):
    """Per edge of ring R: (real faces a -> b, real faces b -> a) in the layer. A ring edge may be split by vertices put ON it (LINE_SNAP: the
    real faces then run a - x - b along the line, held together by a zero-area triangle on a - b); every piece must then agree, else (-1, -1).
    None where a ring vertex is missing."""
    h = _halfedges(lay) if h is None else h
    q = {tuple(x): i for i, x in enumerate(np.round(lay.V * 1e7).astype(np.int64))}
    ids = [q.get(tuple(x)) for x in np.round(R['P'] * 1e7).astype(np.int64)]
    n = len(ids)
    out = []
    for i in range(n):
        a, b = ids[i], ids[(i + 1) % n]
        if a is None or b is None:
            out.append(None)
            continue
        A, AB = lay.V[a], lay.V[b] - lay.V[a]
        t = ((lay.V - A) @ AB) / max(float(AB @ AB), 1e-18)
        dist = np.linalg.norm(A + t[:, None] * AB - lay.V, axis=1)
        on = np.flatnonzero((dist < 1e-7) & (t > 1e-9) & (t < 1 - 1e-9))
        chain = [a] + [int(x) for x in on[np.argsort(t[on])]] + [b]
        uses = {(h.get((u, v), 0), h.get((v, u), 0)) for u, v in zip(chain, chain[1:])}
        if len(chain) > 2:                                            # a face on the whole edge a - b covers every piece too
            da, db = h.get((a, b), 0), h.get((b, a), 0)
            uses = {(f_ + da, g_ + db) for f_, g_ in uses}
        out.append(uses.pop() if len(uses) == 1 else (-1, -1))
    return out


def _joined(lay, R, h=None):
    """'a/n': how many of ring R's edges are OPEN seam edges of the layer (exactly one face has the edge: an edge two of the layer's own faces
    already share is internal, not a place for the neighbour to attach)."""
    use = _ring_edge_use(lay, R, h)
    return f"{sum(1 for u in use if u is not None and sum(u) == 1)}/{len(use)}"


def _full(j):
    a, b = j.split('/')
    return a == b and b != '0'


def _strip(body, slot, R):
    """The game body's faces of the slot that touch ring R: the strip from the seam to the body's next row of vertices."""
    return np.isin(body.part, slot) & np.isin(body.F, R['ids']).any(1)


SKIN_BRIDGE = False          # OFF (2026-12-10: own shoes + own trousers then showed game skin through the trousers at a low Amount; the app's bare
                             # lower leg under another outfit's knee shoes covers the shin gap instead). outfit shoe joins (user 2026-12-10: "swapping an outfit's shoes leaves a blank band of shin"): a layer of a shoe join
SKIN_BRIDGE_SLOTS = ('outfit_above_knee', 'outfit_above_ankle', 'lower_leg', 'foot')   # (these slots of an OUTFIT module) whose knee / ankle ring its own
SKIN_BRIDGE_UNDER_MM = 20.0  # (the deepest a bridge vertex follows the module's own garment into the body, + the tuck)
SKIN_BRIDGE_TUCK_MM = 4.0    # generated skin does not join all round gets the GAME body's own faces there (`skin_bridge`, prov 'skinfill'): a donor's
                             # knee shoe that was worn under trousers is only the floating shoe, and a host whose own boot went up the shin has no skin
                             # down to the ring. Vertices of those faces that lie under the layer's own faces are tucked this far into the body


def _ray_covered(P, N, V, F, inside, outside, depth=False):
    """Per point of P: a triangle of (V, F) lies on the line along N from `inside` behind the point to `outside` in front of it (the test of
    geodiv.covered_count, for any points). `depth`: instead, how far behind the point the deepest such triangle BEHIND it lies (0 = none)."""
    hit = np.zeros(len(P), float if depth else bool)
    if not len(F) or not len(P):
        return hit
    TA = V[F[:, 0]]
    e1, e2 = V[F[:, 1]] - TA, V[F[:, 2]] - TA
    O, D = P - N * inside, N * (inside + outside)
    for k in range(0, len(P), 256):
        o, d = O[k:k + 256, None, :], D[k:k + 256, None, :]
        pv = np.cross(d, e2[None])
        det = (e1[None] * pv).sum(2)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1. / np.where(ok, det, 1.), 0.)
        tv = o - TA[None]
        u = (tv * pv).sum(2) * inv
        qv = np.cross(tv, e1[None])
        v = (d * qv).sum(2) * inv
        t = (e2[None] * qv).sum(2) * inv
        on = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1)
        hit[k:k + 256] = np.where(on, inside - t * (inside + outside), 0.).max(1).clip(0) if depth else on.any(1)
    return hit


def skin_bridge(lay, U1, ob, slot, rings0, joined, leg_parts, gd, under=None):
    """SKIN_BRIDGE: for every knee / ankle ring of the slot (a ring with a part of `leg_parts` on one side) that the layer does not join all
    round (`joined`: 'a/n' per ring of rings0), add the game body's faces (`ob`, the output body the rings are from) of the slot that
      * touch the ring (so the layer then joins it all round; never one whose ring edge the layer already has a face on), unless the layer
        covers every one of them (garment crosses the ring all round: nothing to bridge, the end caps close it as before);
      * are reached from those over faces the layer does not cover (covered: at least 3 of geodiv.covered_count's 4 samples have a layer
        face on their normal line, at Amount 0 AND at Amount 100), i.e. the bare band down to the shoe collar / up to the hem;
      * and one more row of covered faces round that (the overlap under the hem or collar: no crack).
    A vertex of the added faces that the layer covers at Amount 0 (and every vertex only the overlap row has) is tucked SKIN_BRIDGE_TUCK_MM
    into the body, ring vertices never; and a vertex with garment of `under` ((V, F): the whole MODULE's garment, e.g. the trousers the
    outfit layer keeps over this shoe's shin) inside the body behind it goes that much deeper, so it lies under that garment too (at most
    SKIN_BRIDGE_UNDER_MM: generated legs are often thinner than the game leg, and game skin on the body's surface would show through the
    module's own trousers at a low Amount). The faces are skin, prov 'skinfill', the same at every Amount (U1 = V), welded to the layer's
    vertices by position (the ring's). Returns (Mesh, U1, notes): notes `faces` (0 = nothing added) and per knee / ankle ring its `status`:
    'joined' (it was), 'covered' (garment all round), 'open' (the caller sets 'bridged' once the new faces join it all round)."""
    from shell_slots import Mesh
    legs = [k for k, R in enumerate(rings0) if set(R['parts']) & set(leg_parts)]
    notes = {'faces': 0, 'rings': {k: {'joined_before': joined[k], 'status': 'joined' if _full(joined[k]) else 'open'} for k in legs}}
    todo = [k for k in legs if not _full(joined[k])]
    if not todo:
        return lay, U1, notes
    key = lambda P: [tuple(x) for x in np.round(np.asarray(P) * 1e7).astype(np.int64)]   # noqa: E731
    in_slot = np.isin(ob.part, slot)
    area2 = np.linalg.norm(np.cross(lay.V[lay.F[:, 1]] - lay.V[lay.F[:, 0]], lay.V[lay.F[:, 2]] - lay.V[lay.F[:, 0]]), axis=1)
    LF = lay.F[area2 > 1e-10]
    A0, B0, C0 = ob.V[ob.F[:, 0]], ob.V[ob.F[:, 1]], ob.V[ob.F[:, 2]]
    fn = np.cross(B0 - A0, C0 - A0)
    vn = np.zeros_like(ob.V)
    for i in range(3):
        np.add.at(vn, ob.F[:, i], fn)
    vn /= np.linalg.norm(vn, axis=1, keepdims=True) + 1e-12
    fn /= np.linalg.norm(fn, axis=1, keepdims=True) + 1e-12
    cen = (A0 + B0 + C0) / 3
    ci, co = gd.COVER_IN_MM / 1000, gd.COVER_OUT_MM / 1000
    known = {}

    def covered(fi):                                                  # per game face of fi: covered at Amount 0 and at Amount 100
        new = np.array([f for f in fi if f not in known], np.int64)
        if len(new):
            P = np.concatenate([cen[new], (2 * cen[new] + A0[new]) / 3, (2 * cen[new] + B0[new]) / 3, (2 * cen[new] + C0[new]) / 3])
            N = np.concatenate([fn[new]] * 4)
            c0 = _ray_covered(P, N, lay.V, LF, ci, co).reshape(4, -1).sum(0) >= 3
            c1 = _ray_covered(P, N, U1, LF, ci, co).reshape(4, -1).sum(0) >= 3
            known.update(zip(new.tolist(), (c0 & c1).tolist()))
        return np.array([known[f] for f in fi], bool)
    # a game face with a ring edge the layer already has a face on is never added (that edge would get a second face)
    h = _halfedges(lay)
    q = {k_: i for i, k_ in enumerate(key(lay.V))}
    ring_v = np.zeros(len(ob.V), bool)
    taken = set()
    for R in rings0:
        ids = [int(x) for x in R['ids']]
        ring_v[ids] = True
        lv = [q.get(k_) for k_ in key(R['P'])]
        for i in range(len(ids)):
            a, b = lv[i], lv[(i + 1) % len(ids)]
            if a is not None and b is not None and (h.get((a, b), 0) or h.get((b, a), 0)):
                taken.add(frozenset((ids[i], ids[(i + 1) % len(ids)])))
    blocked = np.zeros(len(ob.F), bool)
    if taken:
        for i in range(3):
            blocked |= np.array([frozenset(e) in taken for e in ob.F[:, [i, (i + 1) % 3]].tolist()], bool)
    ok = in_slot & ~blocked
    # face neighbours over shared edges, among the slot's usable faces
    fo = np.flatnonzero(ok)
    e = np.sort(np.concatenate([ob.F[fo][:, [0, 1]], ob.F[fo][:, [1, 2]], ob.F[fo][:, [2, 0]]]), axis=1)
    ef = np.tile(fo, 3)
    _, inv = np.unique(e, axis=0, return_inverse=True)
    inv = inv.ravel()
    order = np.argsort(inv, kind='stable')
    nb = {}
    for g in np.split(ef[order], np.flatnonzero(np.diff(inv[order])) + 1):
        for x in g.tolist():
            nb.setdefault(x, set()).update(y for y in g.tolist() if y != x)
    add = np.zeros(len(ob.F), bool)
    for k in todo:
        strip = np.flatnonzero(ok & np.isin(ob.F, rings0[k]['ids']).any(1))
        nk = notes['rings'][k]
        nk['strip_faces'] = int(len(strip))
        if not len(strip):
            continue
        cs = covered(strip.tolist())
        nk['strip_covered'] = int(cs.sum())
        if cs.all():                                                  # garment over the ring all round: nothing to bridge
            nk['status'] = 'covered'
            continue
        region = set(strip.tolist())
        front = set(strip[~cs].tolist())
        while front:
            cand = sorted({y for x in front for y in nb.get(x, ())} - region)
            if not cand:
                break
            cv = covered(cand)
            front = {f for f, c_ in zip(cand, cv.tolist()) if not c_}
            region |= front
        nk['faces'] = len(region)
        add[sorted(region)] = True
    if not add.any():
        return lay, U1, notes
    in_add = np.zeros(len(ob.V), bool)
    in_add[ob.F[add].ravel()] = True
    over = ok & ~add & in_add[ob.F].any(1)                            # the overlap row
    faces = np.flatnonzero(add | over)
    vs = np.unique(ob.F[faces])
    tuck = ~in_add[vs]                                                # vertices only the overlap row has ...
    tuck |= _ray_covered(ob.V[vs], vn[vs], lay.V, LF, ci, co)         # ... and those under the layer's own faces at Amount 0
    deep = np.zeros(len(vs))
    if under is not None and len(under[1]):                           # the module's garment inside the body behind the vertex
        deep = np.minimum(_ray_covered(ob.V[vs], vn[vs], under[0], under[1], SKIN_BRIDGE_UNDER_MM / 1000, 0., depth=True), SKIN_BRIDGE_UNDER_MM / 1000)
    tuck |= deep > 0
    tuck &= ~ring_v[vs]
    P = ob.V[vs] - vn[vs] * np.where(tuck, deep + SKIN_BRIDGE_TUCK_MM / 1000, 0.)[:, None]
    Vn, Un = [*lay.V], [*U1]
    at = {}
    for v, x, tk in zip(vs.tolist(), P, tuck.tolist()):
        j = None if tk else q.get(key(x[None])[0])
        if j is not None and np.abs(U1[j] - lay.V[j]).max() > 1e-9:   # (never onto a vertex that moves with the Amount)
            j = None
        if j is None:
            j = len(Vn)
            Vn.append(x.copy())
            Un.append(x.copy())
        at[v] = j
    Fb = np.array([[at[int(v)] for v in f] for f in ob.F[faces]], np.int64)
    out = Mesh(np.array(Vn), np.r_[lay.F, Fb], np.r_[lay.role, [gd.SKIN] * len(Fb)], np.r_[lay.part, ob.part[faces]],
               np.r_[lay.prov, ['skinfill'] * len(Fb)])
    notes.update({'faces': int(add.sum()), 'overlap_faces': int(over.sum()), 'tucked_vertices': int(tuck.sum()),
                  'tucked_under_garment': int((tuck & (deep > 0)).sum()), 'tuck_mm_max': round(float(np.where(tuck, deep, 0.).max()) * 1000 + SKIN_BRIDGE_TUCK_MM, 1),
                  'area_cm2': round(float(np.linalg.norm(np.cross(B0[add] - A0[add], C0[add] - A0[add]), axis=1).sum()) * 5e3, 1)})
    return out, np.array(Un), notes


# ----------------------------------------------------------------------------------------------- stitch methods (limb pieces)
# Stitch methods (user 2026-12-11; README "Stitch methods"): how a LIMB piece (an armour glove / boot, an outfit's shoe: STITCH_LIMBS) ends at its
# joint. Only the limb side differs; every method still meets the same game ring (or, 'garment', deliberately has no skin there), so the pieces stay
# swappable between sets. `module_layers(..., stitch=)` / `build.py module --stitch`; every other slot is always 'weld'.
#   weld     (default, the layer as it has always been) select_layer -> snap_to_rings (ROW_FRACS, fold relax / collapse) -> BODY_BAND -> caps
#   strip    the generated skin is cut back STRIP_BACK_MM inside the slot (the same signed field; at the layer's own hem where that is nearer the
#            ring) and a strip of new triangles joins that border to the ring's own vertices (`strip_to_rings`); no snap, no follow rows, no band
#   socket   weld, with an inward LIP (one row of vertices, `_lip_row`) at every garment rim an end cap would close flat, and a skin PLUG (one row
#            past the ring into the neighbouring slot, `add_plugs`) in place of every ring cap
#   garment  only the garment faces: no generated skin, no ring weld, no cap, no band, nothing pinned at the ring; open rims get the lip. The slot
#            JSON says `stitch: 'garment', bare_under: true` (the app draws the race's bare limb under it)
STITCH = 'weld'
STITCH_METHODS = ('weld', 'strip', 'socket', 'garment')
STITCH_LIMBS = {'right_gauntlet_boot': ('lower_arm', 'lower_arm_handfit', 'lower_leg', 'lower_leg_footfit'), 'outfit': ('lower_leg', 'foot')}
STRIP_BACK_MM = 30.0         # strip: the skin is cut this far inside the slot from the ring (along the game body)
STRIP_SNAP_FRAC = 0.25       # ... a vertex whose edge crosses the cut within this share of the edge from it is ON the cut (a skin vertex slides
STRIP_SNAP_MAX_MM = 10.0     # along the edge onto it, a garment vertex stays where it is), at most this far from it: no slivers along the cut
STRIP_MIN_MM = 3.0           # ... a border vertex nearer the ring than this (or past it: garment over the ring) gets no strip (the end caps close it)
STRIP_MIN_EDGE_MM = 3.0      # ... a border edge shorter than this is merged away (a skin vertex snapped onto the edge's other vertex; garment never moves)
STRIP_MIN_ANGLE_DEG = 8.0    # ... and the strip has as few triangles with a corner under this as the two polylines allow (`_zipper`)
STRIP_SLIVER_EDGE_MM = 20.0  # ... a skin face at the border thinner than that angle (a wedge the cut left) loses its shortest edge, when that is under this
LIP_THICK_MM = 8.0           # socket / garment: the lip's row lies this far towards the limb's axis from the rim ...
LIP_DEPTH_MM = 12.0          # ... and this far along the axis into the garment
LIP_CLEAR_MM = 2.0           # ... never nearer the game body than this (the inward move is shortened, to nothing where the rim itself is that near)
LIP_MAX_RADIUS = 0.25        # ... and never more than this share of the rim vertex's distance from the axis
LIP_MIN_RADIUS_MM = 15.0     # an opening smaller than this (mean distance of its rim from its centre) keeps the flat end cap
PLUG_DEPTH_MM = 30.0         # socket: the plug's row lies this far past the ring, away from the slot ...
PLUG_INSET_MM = 5.0          # ... and this far towards the ring's axis (at most PLUG_MAX_RADIUS of the vertex's distance from it)
PLUG_MAX_RADIUS = 0.25
PLUG_UNDER_MM = 2.0          # ... and, where that still leaves it outside the game body (an upper arm thinner than its elbow ring), further in until it
PLUG_TUCK_MAX_RADIUS = 0.6   # lies this far INSIDE the body, at most this share of the vertex's distance from the axis in all
PLUG_SAMPLES = 6             # ... and every plug FACE is checked against the body (a barycentric grid of this many steps per side): each sample must lie
PLUG_FIT_ROUNDS = 24         # under the surface by PLUG_UNDER_MM x min(1, 2 x its share of the row) (0 on the ring, the full depth from mid-wall on);
PLUG_FIT_STEP_MM = 2.0       # the row vertices of a failing face go further in (at least this step a round, to PLUG_TUCK_MAX_RADIUS), then the
PLUG_MIN_DEPTH_MM = 8.0      # plug gets shorter there (x 0.75 a round, never under this); a ring that still fails keeps the ring cap (`fallback`)
UNDER_CLEAR_MM = 2.0         # garment: the under-limb (`under_limb`) lies at least this far inside the piece's garment at Amount 0 ...
UNDER_ROUNDS = 8             # ... reached in at most this many rounds of vertex moves towards the limb's bone line ...
UNDER_MAX_RADIUS = 0.85      # ... a vertex never moving more than this share of its distance from that line
UNDER_SAMPLES = 4            # ... with every face that lies under garment with all three corners checked on a grid of this many steps per side


def stitch_of(module, slot_key, stitch):
    """The stitch method layer `slot_key` of a module of kind `module` is built with: `stitch` for a limb piece (STITCH_LIMBS), else 'weld'."""
    return stitch if stitch in STITCH_METHODS and slot_key.rsplit('.', 1)[0] in STITCH_LIMBS.get(module, ()) else 'weld'


def stitch_constants(method):
    """The constants a stitch method was built with (the slot JSON's notes.stitch.constants)."""
    lip = {'lip_thick_mm': LIP_THICK_MM, 'lip_depth_mm': LIP_DEPTH_MM, 'lip_clear_mm': LIP_CLEAR_MM, 'lip_max_radius': LIP_MAX_RADIUS,
           'lip_min_radius_mm': LIP_MIN_RADIUS_MM}
    return {'strip': {'strip_back_mm': STRIP_BACK_MM, 'strip_snap_frac': STRIP_SNAP_FRAC, 'strip_snap_max_mm': STRIP_SNAP_MAX_MM, 'strip_min_mm': STRIP_MIN_MM,
                      'strip_min_edge_mm': STRIP_MIN_EDGE_MM, 'strip_min_angle_deg': STRIP_MIN_ANGLE_DEG, 'strip_sliver_edge_mm': STRIP_SLIVER_EDGE_MM},
            'socket': lip | {'plug_depth_mm': PLUG_DEPTH_MM, 'plug_inset_mm': PLUG_INSET_MM, 'plug_max_radius': PLUG_MAX_RADIUS,
                             'plug_under_mm': PLUG_UNDER_MM, 'plug_tuck_max_radius': PLUG_TUCK_MAX_RADIUS, 'plug_min_depth_mm': PLUG_MIN_DEPTH_MM},
            'garment': lip | {'under_clear_mm': UNDER_CLEAR_MM, 'under_max_radius': UNDER_MAX_RADIUS}}.get(method, {})


def stitch_axis(race, slot_key, gd):
    """The bone line of a limb slot for the lips ((k, 3) joints for limb_morphs.chain_closest): elbow, wrist, hand end of an arm slot; knee, ankle,
    foot end of a leg / foot slot. None without the rig bones (the lip then uses its rim's own centre line)."""
    import limb_morphs
    try:
        bones = limb_morphs.rig_bones(race, gd)
    except Exception:  # noqa: BLE001  (no rig cache: the rim's own centre line)
        return None
    limb, _, side = slot_key.rpartition('.')
    if limb.startswith('lower_arm'):
        return limb_morphs.arm_chain(bones, side)
    leg, foot = bones.get(f'leg.{side}'), bones.get(f'foot.{side}')
    if leg is None:
        return None
    return np.array([leg[0], leg[1]] + ([foot[1]] if foot is not None else []))


def _strip_snap(m, sc, garm):
    """The strip cut's snap (STRIP_SNAP_FRAC, cut_at_plane's slide): a vertex of a skin face whose edge crosses the cut (sc = 0) within that share
    of the edge from it, at most STRIP_SNAP_MAX_MM from the cut, is ON the cut; nearest crossings first. A vertex only skin faces use slides along
    that edge onto the cut (not when a face at it would turn over or lose nearly all its area: that edge is then split as usual); a vertex of a
    garment face stays where it is. Returns (positions, on per vertex, the field with 0 at the slid vertices, slid, kept in place)."""
    V = m.V.copy()
    F = m.F
    sc = sc.copy()
    on = np.zeros(len(V), bool)
    slid = stay = 0
    skin = ~garm
    if not skin.any():
        return V, on, sc, 0, 0
    gv = np.zeros(len(V), bool)
    gv[F[garm].ravel()] = True
    E = np.unique(np.sort(np.concatenate([F[skin][:, [0, 1]], F[skin][:, [1, 2]], F[skin][:, [2, 0]]]), axis=1), axis=0)
    E = E[sc[E[:, 0]] * sc[E[:, 1]] < 0]
    t = sc[E[:, 0]] / (sc[E[:, 0]] - sc[E[:, 1]])
    ln = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
    cand = [(tv * ll, int(v), int(o)) for (a, b), tt, ll in zip(E.tolist(), t.tolist(), ln.tolist()) for v, o, tv in ((a, b, tt), (b, a, 1 - tt))
            if tv < STRIP_SNAP_FRAC and abs(float(sc[v])) <= STRIP_SNAP_MAX_MM / 1000]
    if not cand:
        return V, on, sc, 0, 0
    order = np.argsort(F.ravel(), kind='stable')
    start = np.searchsorted(F.ravel()[order], np.arange(len(V) + 1))
    for _, v, o in sorted(cand):
        if on[v] or on[o] or sc[v] * sc[o] > 0 or sc[v] == 0 or sc[o] == 0:
            continue
        if gv[v]:                                                     # a garment vertex is never moved: it counts as on the cut where it is
            on[v] = True
            stay += 1
            continue
        X = V[v] + sc[v] / (sc[v] - sc[o]) * (V[o] - V[v])
        T = F[order[start[v]:start[v + 1]] // 3]
        n0 = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
        W = np.where((T == v)[..., None], X[None, None], V[T])
        n1 = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0])
        if ((n0 * n1).sum(1) <= 0.1 * (n0 * n0).sum(1)).any():
            continue
        V[v] = X
        sc[v] = 0.
        on[v] = True
        slid += 1
    return V, on, sc, slid, stay


def _tri_min_angle(A, B, C):
    """Per triangle (A, B, C: n x 3 corners): its smallest corner angle in degrees."""
    def ang(p, q, r):
        u, v = q - p, r - p
        return np.degrees(np.arctan2(np.linalg.norm(np.cross(u, v), axis=-1), (u * v).sum(-1)))
    return np.minimum(np.minimum(ang(A, B, C), ang(B, C, A)), ang(C, A, B))


def _zipper_dp(C, R, c, a, orient=1.):
    """Dynamic programme for `_zipper`: chooses a monotonic strip of triangles between C[0..n] and R[0..k] minimizing
    (back_facing_count, sum_cross_edge_len_sq, sum_area, -min_corner_angle).
    Minimizing squared cross-edge length (with area and angle tie-breaks) connects each vertex to its geometrically corresponding
    neighbour on the other loop and picks the shorter diagonal of every quad, instead of twisting across the limb to chase wider
    triangle angles (colonial_warm_outfit_07 dwarf_male: old min-angle-only DP made 228 mm chords cutting across the knee).
    Returns (steps, min_angle_deg, cost)."""
    n, k = len(C) - 1, len(R) - 1

    def stats(A, B, D):
        nn = np.cross(B - A, D - A)
        area2 = np.linalg.norm(nn, axis=-1)
        x = (A + B + D) / 3 - c
        rad = x - (x @ a)[..., None] * a
        back = orient * (nn * rad).sum(-1) < -0.2 * area2 * np.linalg.norm(rad, axis=-1)
        q = _tri_min_angle(A, B, D)
        return back, area2 * 0.5, q
    if n:
        bc, ac, qc = stats(C[1:, None], C[:-1, None], R[None, :])       # (n, k + 1): advance the border at ring j
        ec = ((C[1:, None] - R[None, :]) ** 2).sum(-1)                  # squared length of new cross-edge (C[i + 1], R[j])
    else:
        bc = ac = qc = ec = np.zeros((0, k + 1))
    if k:
        br, ar, qr = stats(C[:, None], R[None, :-1], R[None, 1:])       # (n + 1, k): advance the ring at border i
        er = ((C[:, None] - R[None, 1:]) ** 2).sum(-1)                  # squared length of new cross-edge (C[i], R[j + 1])
    else:
        br = ar = qr = er = np.zeros((n + 1, 0))
    best = [[None] * (k + 1) for _ in range(n + 1)]
    back = [[None] * (k + 1) for _ in range(n + 1)]
    best[0][0] = (0, 0., 0., -1e9)                                      # (back-facing count, sum cross-edge^2, sum area, -min angle)

    def more(b, is_back, esq, area, ang):
        return (b[0] + int(is_back), b[1] + esq, b[2] + area, max(b[3], -ang))
    for i in range(n + 1):
        for j in range(k + 1):
            if i == 0 and j == 0:
                continue
            opts = []
            if i > 0 and best[i - 1][j] is not None:
                opts.append((more(best[i - 1][j], bool(bc[i - 1, j]), float(ec[i - 1, j]), float(ac[i - 1, j]), float(qc[i - 1, j])), ('c', i - 1, j)))
            if j > 0 and best[i][j - 1] is not None:
                opts.append((more(best[i][j - 1], bool(br[i, j - 1]), float(er[i, j - 1]), float(ar[i, j - 1]), float(qr[i, j - 1])), ('r', i, j - 1)))
            if opts:
                best[i][j], back[i][j] = min(opts, key=lambda o: o[0])
    out = []
    i, j = n, k
    while (i, j) != (0, 0):
        step = back[i][j]
        out.append(step)
        i, j = (step[1], step[2])
    cost = best[n][k]
    return out[::-1], float(-cost[3]), cost


def _zipper(C, R, c, a, orient=1.):
    """The strip of triangles between the polyline C (the layer's border, in the direction of its halfedges) and the polyline R (ring vertices, the
    same way round): a list of ('c', i, j) = triangle (C[i + 1], C[i], R[j]) and ('r', i, j) = triangle (C[i], R[j], R[j + 1]), every step
    advancing one side, chosen by dynamic programming (`_zipper_dp`) to avoid back-facing triangles and minimize total squared cross-edge length
    (with surface area and smallest corner angle as tie-breaks). Returns (steps, the strip's smallest corner angle)."""
    steps, q, _ = _zipper_dp(C, R, c, a, orient)
    return steps, q


def _strip_merge(lay, seam, gd):
    """No slivers along the strip's border: (1) every border edge (`seam` halfedges (a, b, ring, face)) shorter than STRIP_MIN_EDGE_MM is merged
    away, shortest first: one end is snapped onto the other, existing, vertex (the edge's faces go; no vertex is added and none moves but the
    one that goes); (2) a SKIN face with a border vertex and a corner under STRIP_MIN_ANGLE_DEG (the wedge the cut leaves where it crosses a
    face at a flat angle) loses its shortest edge the same way, when that is under STRIP_SLIVER_EDGE_MM, the border vertex going where the
    edge has one. A vertex of a garment face never goes (an edge of the garment's own hem stays as it is), and no merge that would turn a face
    over, squash one flat, pinch the mesh (the two ends may share only the corners of the edge's own faces) or leave a face thinner than the
    thinnest was (under STRIP_MIN_ANGLE_DEG). Returns (Mesh, seam, merged) with the faces renumbered; the same objects when nothing was merged."""
    from shell_slots import Mesh
    lim = STRIP_MIN_EDGE_MM / 1000
    V, F = lay.V, lay.F.copy()
    if not seam:
        return lay, seam, 0
    gv = np.zeros(len(V), bool)
    gv[F[lay.role != gd.SKIN].ravel()] = True
    bv = np.zeros(len(V), bool)
    bv[[a for a, _, _, _ in seam] + [b for _, b, _, _ in seam]] = True
    alive = np.ones(len(F), bool)
    rep = np.arange(len(V))

    def find(x):
        while rep[x] != x:
            rep[x] = rep[rep[x]]
            x = rep[x]
        return int(x)

    def angle(T):
        return _tri_min_angle(V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]) if len(T) else np.zeros(0)

    def collapse(gone, keep):
        fg = np.flatnonzero(alive & (F == gone).any(1))
        fk = np.flatnonzero(alive & (F == keep).any(1))
        both = (F[fg] == keep).any(1)
        link = (set(F[fg].ravel().tolist()) & set(F[fk].ravel().tolist())) - {gone, keep}
        if len(link) != int(both.sum()):                              # the ends share another neighbour: the merge would pinch the mesh
            return False
        T0 = F[fg[~both]]
        T1 = np.where(T0 == gone, keep, T0)
        n0 = np.cross(V[T0[:, 1]] - V[T0[:, 0]], V[T0[:, 2]] - V[T0[:, 0]])
        n1 = np.cross(V[T1[:, 1]] - V[T1[:, 0]], V[T1[:, 2]] - V[T1[:, 0]])
        if ((n0 * n1).sum(1) <= 0.1 * (n0 * n0).sum(1)).any():        # a face would turn over or lose nearly all its area
            return False
        if len(T1) and angle(T1).min() < min(STRIP_MIN_ANGLE_DEG, angle(F[fg]).min()) - 1e-9:   # a face thinner than the thinnest there was
            return False
        F[fg[~both]] = T1
        alive[fg[both]] = False
        rep[gone] = keep
        gv[keep] |= gv[gone]
        bv[keep] |= bv[gone]
        return True

    def merge(a, b, prefer_border):
        a, b = find(a), find(b)
        if a == b or (gv[a] and gv[b]):
            return False
        order = [(b, a)] if gv[a] else [(a, b)] if gv[b] else [(a, b), (b, a)]
        if prefer_border and len(order) == 2 and bv[b] and not bv[a]:
            order = order[::-1]                                       # (the border vertex goes: the border then runs through the other one)
        return any(collapse(gone, keep) for gone, keep in order)
    merged = 0
    for ln, a, b in sorted((float(np.linalg.norm(V[a] - V[b])), a, b) for a, b, _, _ in seam):   # (1) the short border edges
        if ln < lim and np.linalg.norm(V[find(a)] - V[find(b)]) < lim:
            merged += merge(a, b, False)
    for _ in range(4):                                                # (2) the wedges at the border
        sk = np.flatnonzero(alive & (lay.role == gd.SKIN) & bv[F].any(1))
        thin = sk[angle(F[sk]) < STRIP_MIN_ANGLE_DEG] if len(sk) else sk
        done = 0
        for f in thin:
            if not alive[f]:
                continue
            t = F[f]
            L = [float(np.linalg.norm(V[t[i]] - V[t[(i + 1) % 3]])) for i in range(3)]
            i = int(np.argmin(L))
            if L[i] < STRIP_SLIVER_EDGE_MM / 1000:
                done += merge(int(t[i]), int(t[(i + 1) % 3]), True)
        merged += done
        if not done:
            break
    if not merged:
        return lay, seam, 0
    F2 = F[alive]
    out = Mesh(V, F2, lay.role[alive], lay.part[alive], lay.prov[alive])
    d = np.stack([F2, np.roll(F2, -1, axis=1)], axis=2).reshape(-1, 2)
    und = np.sort(d, 1)
    _, inv, cnt = np.unique(und[:, 0] * len(V) + und[:, 1], return_inverse=True, return_counts=True)
    owner = {(int(x), int(y)): h // 3 for h, (x, y) in enumerate(d.tolist()) if cnt[inv.ravel()[h]] == 1}   # the open halfedges after the merges
    seam2, seen = [], set()
    for a, b, k, _ in seam:
        a, b = find(a), find(b)
        if a != b and (a, b) in owner and (a, b) not in seen:
            seen.add((a, b))
            seam2.append((a, b, k, int(owner[(a, b)])))
    return out, seam2, merged


def strip_to_rings(lay, seam, rings, gd, body=None):
    """The 'strip' stitch: join the layer's border (`seam`: the open edges select_layer found on the cut and on the layer's own hem, as halfedges
    (a, b, ring, face)) to the ring's OWN vertices with a strip of new skin triangles (prov 'strip'), instead of moving the layer's vertices onto
    the ring. The ring's vertices are added to the layer (exactly as snap_to_rings adds them: the layer ends on them); no other vertex is added and
    none of the layer's is moved. Per ring the border edges are chained into closed loops and open arcs (garment over part of the ring); a loop is
    joined to the whole ring, an arc to the ring vertices between its ends (by arc position along the ring, `_arc_of`), both by `_zipper`. A loop
    that does not go round the ring, or a border of one vertex, is left to the end caps. Border edges shorter than STRIP_MIN_EDGE_MM are merged
    away first (`_strip_merge`: the only change to the layer's own faces; notes `border_edges_merged`). With `body` the triangles are chosen
    for the border as it will lie after `seam_blend` (its skin vertices on the game body by the blend's own weight for their distance from the
    ring), so a triangle that is fine as cut but thin once blended is not picked. Returns (Mesh, notes)."""
    from shell_slots import Mesh
    lay, seam, merged = _strip_merge(lay, seam, gd)
    V0 = lay.V
    VQ = V0                                                           # the positions the strip's triangles are judged at
    if body is not None and seam and rings and SEAM_BLEND_MM > 0 and hasattr(body, 'closest'):
        gvx = np.zeros(len(V0), bool)
        gvx[lay.F[lay.role != gd.SKIN].ravel()] = True
        bvx = np.unique([v for a, b, _, _ in seam for v in (a, b)])
        bvx = bvx[~gvx[bvx]]
        if len(bvx):
            dr = np.min([np.linalg.norm(V0[bvx][:, None] - R['P'][None], axis=2).min(1) for R in rings], axis=0)
            x = np.clip((dr - SEAM_FULL_MM / 1000) / ((SEAM_BLEND_MM - SEAM_FULL_MM) / 1000), 0, 1)
            wb = 1 - x * x * (3 - 2 * x)
            _, tri, w = body.closest(V0[bvx])
            Q = w[:, :1] * body.A[tri] + w[:, 1:2] * body.B[tri] + w[:, 2:] * body.C[tri] + body.tri_n[tri] * SKIN_OUT_MM / 1000
            VQ = V0.copy()
            VQ[bvx] += (Q - V0[bvx]) * wb[:, None]
    nV = len(V0)
    ring_ids = []
    off = nV
    for R in rings:
        ring_ids.append(np.arange(off, off + len(R['P'])))
        off += len(R['P'])
    V = np.concatenate([V0] + [R['P'] for R in rings]) if rings else V0.copy()
    F, part = [], []
    notes = []
    worst = None
    for k, R in enumerate(rings):
        hs = [(a, b, f) for a, b, kk, f in seam if kk == k]
        nk = {'ring': k, 'seam_edges': len(hs), 'loops': 0, 'arcs': 0, 'left': 0, 'strip_faces': 0}
        notes.append(nk)
        if not hs:
            continue
        K = len(R['P'])
        nxt, prv, owner = {}, {}, {}
        for a, b, f in hs:
            if a not in nxt and b not in prv:
                nxt[a], prv[b], owner[a] = b, a, f
        verts = sorted(set(nxt) | set(prv))
        seen, chains = set(), []
        for v0 in sorted(verts, key=lambda v: v in prv):              # chain starts (no predecessor) first, then cycles
            if v0 in seen or v0 not in nxt:
                continue
            ch = [v0]
            seen.add(v0)
            while ch[-1] in nxt and nxt[ch[-1]] not in seen:
                ch.append(nxt[ch[-1]])
                seen.add(ch[-1])
            closed = ch[-1] in nxt and nxt[ch[-1]] == ch[0]
            chains.append((ch, closed))
        cum, L = _arc(R['P'])
        for ch, closed in chains:
            ch = np.array(ch, np.int64)
            s = _arc_of(V0[ch], R['P'])[0]
            ds = np.diff(np.r_[s, s[0]] if closed else s)
            ds = (ds + L / 2) % L - L / 2                             # each step the short way round
            turn = float(ds.sum())
            if (closed and abs(turn) < L / 2) or len(ch) < 2:        # a loop that does not go round the ring (a hole beside it)
                nk['left'] += 1
                continue
            step = 1 if turn >= 0 else -1
            if closed:
                D = np.linalg.norm(VQ[ch][:, None] - R['P'][None], axis=2)
                i0 = int(D.min(1).argmin())                            # fix the border vertex nearest the ring, then try every ring start j0
                ch = np.r_[ch[i0:], ch[:i0]]
                cs = np.r_[ch, ch[:1]]
                of = lay.F[[owner[int(v)] for v in cs[:-1]]]          # the layer's own faces along this border: which way they face
                x = V0[of].mean(1) - R['c']
                orient = 1. if (np.cross(V0[of[:, 1]] - V0[of[:, 0]], V0[of[:, 2]] - V0[of[:, 0]]) * (x - np.outer(x @ R['a'], R['a']))).sum() >= 0 else -1.
                Cp = VQ[cs]
                best_loop = None
                for j0 in range(K):
                    rs_try = [(j0 + step * t) % K for t in range(K + 1)]
                    steps_try, q_try, cost_try = _zipper_dp(Cp, R['P'][rs_try], R['c'], R['a'], orient)
                    if best_loop is None or cost_try < best_loop[0]:
                        best_loop = (cost_try, rs_try, steps_try, q_try)
                _, rs, steps, q = best_loop
            else:
                cs = ch
                pos = np.r_[s[0], s[0] + np.cumsum(ds)]               # unwrapped arc positions of the border's vertices
                lo, hi = (pos[0], pos[-1]) if step > 0 else (pos[-1], pos[0])
                w0 = int(np.floor(lo / L)) - 1
                cand = [(cum[j] + L * w, j) for w in range(w0, int(np.ceil(hi / L)) + 2) for j in range(K)]
                cand.sort()
                ca = np.array([x for x, _ in cand])
                ia, ib = int(np.abs(ca - pos[0]).argmin()), int(np.abs(ca - pos[-1]).argmin())
                rs = [cand[t][1] for t in range(ia, ib + step, step)] if (ib - ia) * step >= 0 else [cand[ia][1]]
                Cp, Rp = VQ[cs], R['P'][rs]
                of = lay.F[[owner[int(v)] for v in cs[:-1]]]          # the layer's own faces along this border: which way they face
                x = V0[of].mean(1) - R['c']
                orient = 1. if (np.cross(V0[of[:, 1]] - V0[of[:, 0]], V0[of[:, 2]] - V0[of[:, 0]]) * (x - np.outer(x @ R['a'], R['a']))).sum() >= 0 else -1.
                steps, q = _zipper(Cp, Rp, R['c'], R['a'], orient)
            worst = q if worst is None else min(worst, q)
            for kind, i, j in steps:
                if kind == 'c':
                    F.append((int(cs[i + 1]), int(cs[i]), int(ring_ids[k][rs[j]])))
                else:
                    F.append((int(cs[i]), int(ring_ids[k][rs[j]]), int(ring_ids[k][rs[j + 1]])))
                part.append(int(lay.part[owner[int(cs[min(i, len(cs) - 2)])]]))
            nk['loops' if closed else 'arcs'] += 1
            nk['strip_faces'] += len(steps)
    summary = {'stitch': 'strip', 'rings': notes, 'strip_faces': int(len(F)), 'strip_min_angle_deg': None if worst is None else round(worst, 1),
               'border_edges_merged': int(merged),
               'vertices_moved': 0, 'merged_away': 0, 'faces_collapsed': 0, 'triangles_inserted': 0, 'faces_folded': 0, 'faces_folded_before_relax': 0,
               'fold_corners_merged_onto_ring': 0, 'line_snapped': 0, 'line_merged': 0, 'duplicate_faces_dropped': 0, 'non_manifold_edges': 0, 'max_move_mm': 0.}
    if not F:
        return Mesh(V, lay.F, lay.role, lay.part, lay.prov), summary
    F = np.array(F, np.int64)
    ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2])
    F, part = F[ok], np.array(part, np.int64)[ok]
    summary['strip_faces'] = int(len(F))
    return Mesh(V, np.r_[lay.F, F], np.r_[lay.role, [gd.SKIN] * len(F)], np.r_[lay.part, part], np.r_[lay.prov, ['strip'] * len(F)]), summary


def select_garment(m, slot, body, gd, garment=None):
    """The 'garment' stitch: the module's garment faces of the slot alone (select_layer's garment rule: whole pieces mostly in the slot, or exactly
    the mask `garment`), no skin and no seam. Returns (Mesh, [], notes)."""
    from shell_slots import Mesh
    garm = m.role != gd.SKIN
    keepG = (np.asarray(garment, bool) & garm) if garment is not None else gd.kept_garment(m, slot, None, body)[0]
    keep = np.flatnonzero(keepG & garm)
    used = np.unique(m.F[keep])
    idx = np.full(len(m.V), -1)
    idx[used] = np.arange(len(used))
    sk = np.flatnonzero(~garm)                                        # the generated skin the other methods would keep here (about: by the part under
    left = int(np.isin(np.asarray(body.measure(m.V[m.F[sk]].mean(1))['part']), slot).sum()) if len(sk) else 0   # each face's centre)
    return Mesh(m.V[used], idx[m.F[keep]].reshape(-1, 3), m.role[keep], m.part[keep], m.prov[keep]), [],         {'seam_edges': 0, 'garment_only': True, 'skin_faces_left_out': left}


def _lip_row(P, towards, body=None, axis=None):
    """The inner row of a LIP at the rim P (n x 3, a closed loop): every rim vertex moved towards the limb's axis by LIP_THICK_MM (never more than
    LIP_MAX_RADIUS of its distance from the axis, never nearer than LIP_CLEAR_MM to the game body `body`: shortened, to nothing where the rim
    itself is that near) and LIP_DEPTH_MM along the axis into the garment (the side of `towards`, a point inside the garment next to the rim).
    The axis is the bone line `axis` ((k, 3) joints, limb_morphs.chain_closest) when it runs through the rim (within half the rim's mean radius
    of its centre), else the rim's own centre line (through its centre, along its plane's normal). Returns (Q, notes) or (None, why)."""
    n = len(P)
    L = np.linalg.norm(np.roll(P, -1, 0) - P, axis=1)
    if n < 3 or L.min() <= 1e-9:
        return None, 'a degenerate rim'
    c = ((L + np.roll(L, 1)) / (2 * L.sum())) @ P
    nrm = np.linalg.svd(P - c, full_matrices=False)[2][2]
    x = P - c
    rm = float(np.linalg.norm(x - np.outer(x @ nrm, nrm), axis=1).mean())
    if rm * 1000 < LIP_MIN_RADIUS_MM:
        return None, 'a small opening'
    A, u, bone = c + np.outer(x @ nrm, nrm), nrm, False
    if axis is not None and len(axis) >= 2:
        import limb_morphs
        if float(np.linalg.norm(limb_morphs.chain_closest(c[None], axis)[0] - c)) <= 0.5 * rm:
            A = limb_morphs.chain_closest(P, axis)
            d = limb_morphs.chain_closest((c + nrm * 0.02)[None], axis)[0] - limb_morphs.chain_closest((c - nrm * 0.02)[None], axis)[0]
            if np.linalg.norm(d) > 1e-9:
                u = d / np.linalg.norm(d)
            bone = True
    if (np.asarray(towards) - c) @ u < 0:
        u = -u
    inw = A - P
    inw = inw - np.outer(inw @ u, u)
    rad = np.linalg.norm(inw, axis=1)
    inw = inw / np.maximum(rad, 1e-12)[:, None]
    t = np.minimum(LIP_THICK_MM / 1000, LIP_MAX_RADIUS * rad)
    shortened = 0
    if body is not None:
        clear = LIP_CLEAR_MM / 1000
        d0 = np.asarray(body.measure(P)['d'], np.float64)
        t0 = t.copy()
        t = np.minimum(t, np.maximum(d0 - clear, 0.))
        for _ in range(4):                                            # the row itself: where it is nearer the body than the rim allows, pulled back
            bad = (np.asarray(body.measure(P + inw * t[:, None] + u * LIP_DEPTH_MM / 1000)['d'], np.float64) < np.minimum(clear, d0) - 1e-6) & (t > 0)
            if not bad.any():
                break
            t[bad] *= 0.5
        shortened = int((t < t0 - 1e-9).sum())
    Q = P + inw * t[:, None] + u * LIP_DEPTH_MM / 1000
    return Q, {'rim_vertices': int(n), 'radius_mm': round(rm * 1000, 1), 'axis': 'bone' if bone else 'rim', 'thick_mm_mean': round(float(t.mean()) * 1000, 1),
               'thick_mm_min': round(float(t.min()) * 1000, 1), 'shortened': shortened}


def _bary_grid(n):
    """The barycentric weights ((n + 1)(n + 2) / 2, 3) of a triangle's grid with n steps per side (corners and edges included)."""
    i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing='ij')
    k = (i + j) <= n
    return np.stack([i[k], j[k], n - i[k] - j[k]], 1) / float(n)


def _plug_faces(P, Q):
    """The triangles of a plug with ring P and row Q (both K x 3, the layer's faces running P[i] -> P[i + 1] along the ring): (F, X, W) with F
    indexing [P (0..K-1), Q (K..2K-1), X (2K..)]; the wall (each quad split along its better diagonal) and the row's end (`cap_triangulation`
    with its extra points X = W @ Q, else a fan to the row's mean)."""
    K = len(P)
    F = []
    for i in range(K):
        j = (i + 1) % K
        A, B, A2, B2 = P[i][None], P[j][None], Q[i][None], Q[j][None]
        if min(_tri_min_angle(B, A, A2)[0], _tri_min_angle(B, A2, B2)[0]) >= min(_tri_min_angle(B, A, B2)[0], _tri_min_angle(A, A2, B2)[0]):
            F += [(j, i, K + i), (j, K + i, K + j)]
        else:
            F += [(j, i, K + j), (i, K + i, K + j)]
    mesh = cap_triangulation(Q) if END_CAP_MESH else None
    if mesh is not None:
        T, W = mesh
        W = np.asarray(W, np.float64).reshape(-1, K)
        F += [(K + t3[0], K + t3[2], K + t3[1]) for t3 in np.asarray(T).tolist()]
    else:
        W = np.full((1, K), 1. / K)
        F += [(K + (i + 1) % K, K + i, 2 * K) for i in range(K)]
    return np.array(F, np.int64), W @ Q, W


def _plug_fit(P, a, inw, rn, body):
    """The row of a plug at the ring P (K x 3; `a` the ring's axis into the slot, `inw` the unit directions towards it, `rn` the distances from
    it) that stays INSIDE the game body `body` everywhere: (Q, notes), or (None, why) when no row does (the ring then keeps its ring cap).
    Each vertex starts PLUG_DEPTH_MM past the ring and PLUG_INSET_MM in (at most PLUG_MAX_RADIUS of its distance from the axis) and goes
    further in until it lies PLUG_UNDER_MM inside the body (to PLUG_TUCK_MAX_RADIUS). Then the FACES: every triangle of the plug is sampled
    (PLUG_SAMPLES) and each sample must lie under the body's surface by PLUG_UNDER_MM x min(1, 2 w), w its share of the row's vertices (0 on the
    ring, which is the body's own edge); the row vertices of a failing face go further in (to PLUG_TUCK_MAX_RADIUS), then the plug gets
    shorter there (x 0.75 a round, never under PLUG_MIN_DEPTH_MM: a steeper wall), for at most PLUG_FIT_ROUNDS rounds."""
    K = len(P)
    inset = np.minimum(PLUG_INSET_MM / 1000, PLUG_MAX_RADIUS * rn)
    depth = np.full(K, PLUG_DEPTH_MM / 1000)
    cap = PLUG_TUCK_MAX_RADIUS * rn

    def row():
        return P - a * depth[:, None] + inw * inset[:, None]
    if body is None:
        return row(), {'tucked': 0, 'inset': inset, 'depth': depth}
    base = inset.copy()
    for _ in range(6):                                                # the vertices
        over = np.asarray(body.measure(row())['d'], np.float64) + PLUG_UNDER_MM / 1000
        more = (over > 0) & (inset < cap - 1e-9)
        if not more.any():
            break
        inset[more] = np.minimum(inset[more] + over[more] + 0.001, cap[more])
    G = _bary_grid(PLUG_SAMPLES)
    worst = None
    for rounds in range(PLUG_FIT_ROUNDS + 1):                         # the faces
        Q = row()
        F, X, W = _plug_faces(P, Q)
        Vl = np.concatenate([P, Q, X])
        wr = np.r_[np.zeros(K), np.ones(K + len(X))]
        S = np.einsum('sk,fkc->fsc', G, Vl[F])
        w = G @ wr[F].T                                               # (samples, faces): each sample's share of the row
        d = np.asarray(body.measure(S.reshape(-1, 3))['d'], np.float64).reshape(len(F), -1)
        need = np.where(w.T > 1e-9, d + PLUG_UNDER_MM / 1000 * np.minimum(1., 2 * w.T), 0.)
        worst = float(d[w.T > 1e-9].max())
        bad = need.max(1) > 1e-9
        if not bad.any():
            return Q, {'tucked': int((inset > base + 1e-9).sum()), 'inset': inset, 'depth': depth, 'rounds': rounds, 'max_d': worst}
        if rounds == PLUG_FIT_ROUNDS:
            break
        ex = np.zeros(K)
        for f in np.flatnonzero(bad):
            for v in F[f]:
                if K <= v < 2 * K:
                    ex[v - K] = max(ex[v - K], need[f].max())
                elif v >= 2 * K:
                    src = W[v - 2 * K] > 1e-12
                    ex[src] = np.maximum(ex[src], need[f].max())
        hit = ex > 0
        can = hit & (inset < cap - 1e-9)
        stuck = hit & ~can
        if not can.any() and (depth[stuck] <= PLUG_MIN_DEPTH_MM / 1000 + 1e-9).all():
            break
        inset[can] = np.minimum(inset[can] + np.maximum(ex[can], PLUG_FIT_STEP_MM / 1000), cap[can])
        depth[stuck] = np.maximum(depth[stuck] * 0.75, PLUG_MIN_DEPTH_MM / 1000)
    return None, f'a plug face would leave the game body ({worst * 1000:.1f} mm over its surface at the shortest, deepest plug)'


def add_plugs(lay, U1, caps, gd, body=None):
    """The 'socket' stitch's PLUG, in place of `add_caps`: every ring the layer's own skin joins all round gets, instead of the domed cap, a skin
    skirt running on past the ring into the neighbouring slot: ONE new row = each ring vertex moved PLUG_DEPTH_MM along -R['a'] (away from the
    slot) and PLUG_INSET_MM towards the ring's axis (at most PLUG_MAX_RADIUS of its distance from it), the ring joined to the row (each quad split
    along its better diagonal) and the row's end closed (`cap_triangulation`, else a fan). Wound against the layer's own faces on the ring edges.
    With `body` (the game body) the plug stays INSIDE it everywhere (`_plug_fit`): a row vertex goes further towards the axis until it is
    PLUG_UNDER_MM inside, and every plug FACE is checked on a grid of samples; where a face would leave the body its row vertices go further in
    and then the plug gets shorter. A ring whose plug cannot be kept inside gets the ring cap of `add_caps` instead (its note says
    `fallback: 'cap'` and why). The same at every Amount (U1 = V on the new vertices). prov 'plug'. Returns (Mesh, U1 or None, notes)."""
    from shell_slots import Mesh
    V = [*lay.V]
    U = [*U1] if U1 is not None else None
    q = {tuple(x): i for i, x in enumerate(np.round(lay.V * 1e7).astype(np.int64))}
    h = _halfedges(lay)
    F, notes, capped = [], [], []

    def new(P):
        V.append(P)
        if U is not None:
            U.append(P)
        return len(V) - 1
    for R in caps:
        ids = []
        for P in R['P']:
            key = tuple(np.round(P * 1e7).astype(np.int64))
            ids.append(q.get(key, -1))
        K = len(ids)
        fwd = sum(h.get((ids[i], ids[(i + 1) % K]), 0) for i in range(K))
        bwd = sum(h.get((ids[(i + 1) % K], ids[i]), 0) for i in range(K))
        order = np.arange(K)
        if fwd < bwd or (fwd == bwd and (np.cross(R['P'] - R['c'], np.roll(R['P'], -1, 0) - R['c']).sum(0) @ R['a']) > 0):
            order = order[::-1]                                       # the layer's faces run ids[i] -> ids[i + 1] along the ring from here on
        Pr = R['P'][order]
        x = Pr - R['c']
        rad = x - np.outer(x @ R['a'], R['a'])
        rn = np.linalg.norm(rad, axis=1)
        Q, fit = _plug_fit(Pr, R['a'], -rad / np.maximum(rn, 1e-12)[:, None], rn, body)
        if Q is None:                                                 # no plug stays inside the body: this ring keeps its ring cap
            capped.append((R, fit))
            continue
        for i in order:                                               # the ring's own vertices (added where the layer has garment over the ring)
            if ids[i] < 0:
                ids[i] = q[tuple(np.round(R['P'][i] * 1e7).astype(np.int64))] = new(R['P'][i])
        loc = [ids[i] for i in order]
        Fl, X, _ = _plug_faces(Pr, Q)
        loc += [new(p) for p in Q] + [new(p) for p in X]
        F += [tuple(loc[v] for v in t3) for t3 in Fl.tolist()]
        notes.append({'ring_vertices': K, 'radius_mm': round(R['r'] * 1000, 1), 'plug_faces': len(Fl), 'depth_mm': PLUG_DEPTH_MM,
                      'depth_mm_min': round(float(fit['depth'].min()) * 1000, 1),
                      'inset_mm': round(float(fit['inset'].mean()) * 1000, 1), 'inset_mm_max': round(float(fit['inset'].max()) * 1000, 1),
                      'tucked': fit['tucked'], **({'fit_rounds': fit['rounds'], 'max_outside_mm': round(fit['max_d'] * 1000, 3)} if 'rounds' in fit else {})})
    m, Uo = lay, U1
    if F:
        F = np.array(F, np.int64)
        part = int(np.bincount(lay.part[lay.part >= 0]).argmax()) if (lay.part >= 0).any() else 0
        m = Mesh(np.array(V), np.concatenate([lay.F, F]), np.r_[lay.role, [gd.SKIN] * len(F)], np.r_[lay.part, [part] * len(F)],
                 np.r_[lay.prov, ['plug'] * len(F)])
        Uo = np.array(U) if U is not None else None
    if capped:
        m, Uo, cn = add_caps(m, Uo, [R for R, _ in capped], gd)
        notes += [nk | {'plug_faces': 0, 'fallback': 'cap', 'reason': why} for nk, (_, why) in zip(cn, capped)]
    return m, Uo, notes


def under_limb(lay, body, gd, slot, axis=None):
    """The UNDER-LIMB of a 'garment' piece (user 2026-12-11: the bare game limb the app draws under a `bare_under` slot is thicker than many
    generated garments and showed through them at Amount 0): the game body's own faces of `slot` with their ring caps, exactly the bare layer
    of that slot (same vertices, same faces, no new vertex), with every vertex that lies UNDER the piece's garment (`lay` at Amount 0: its
    garment faces without lips, end caps and backing faces) moved towards the limb's bone line (`axis`, `stitch_axis`; without it against the
    body's normal) until it is UNDER_CLEAR_MM inside the garment. Under garment = the line from the vertex outwards meets the garment (it is
    inside: moved only when nearer than the clearance) or, when it does not, the line inwards meets it before the bone line (the limb pokes
    through). The ring's vertices (the joint the limb welds to) and the caps' centres never move; a move is at most UNDER_MAX_RADIUS of the
    vertex's distance from the bone line. Faces with all three corners under garment are checked on a grid (UNDER_SAMPLES) and their corners
    moved on until the samples are inside too, at most UNDER_ROUNDS rounds; a face that crosses the garment's rim (a corner outside it) is
    left as the per-vertex rule makes it. Returns (Mesh, notes); the mesh is skin, prov 'game' / 'cap', and has no morph target."""
    from shell_slots import Mesh
    ob = out_body(body, gd)
    g = gd.game_faces(ob, slot)
    rings = rings_of(ob, slot, gd)
    if RING_CAPS:
        g, _, _ = add_caps(g, None, rings, gd)
    V0 = np.array(g.V, np.float64)
    nV = len(V0)
    used = np.zeros(nV, bool)
    used[g.F.ravel()] = True
    body_f = g.prov != 'cap'
    fixed = np.ones(nV, bool)                                         # only vertices of the body's own faces move ...
    fixed[g.F[body_f].ravel()] = False
    rq = {tuple(x) for R in rings for x in np.round(R['P'] * 1e7).astype(np.int64)}
    fixed |= np.array([tuple(x) in rq for x in np.round(V0 * 1e7).astype(np.int64)], bool)   # ... and never the ring's
    gm = (lay.role != gd.SKIN) & ~np.isin(lay.prov, ['lip', 'endcap', 'backing'])
    TA, TB, TC = (lay.V[lay.F[gm][:, i]] for i in range(3))
    notes = {'faces': int(len(g.F)), 'body_faces': int(body_f.sum()), 'vertices': int(used.sum()), 'ring_vertices': int((fixed & used).sum()),
             'garment_faces': int(gm.sum()), 'clear_mm': UNDER_CLEAR_MM}
    idx = np.flatnonzero(used & ~fixed)
    if not len(TA) or not len(idx):
        return Mesh(V0, g.F, g.role, g.part, g.prov), notes | {'under': 0, 'moved': 0, 'max_move_mm': 0., 'rounds': 0, 'left': 0}
    if axis is not None and len(axis) >= 2:
        import limb_morphs
        out = V0 - limb_morphs.chain_closest(V0, axis)
        rad = np.linalg.norm(out, axis=1)
        D = out / np.maximum(rad, 1e-12)[:, None]
    else:
        D = np.zeros_like(V0)
        D[used] = np.asarray(body.measure(V0[used])['n'], np.float64)
        rad = np.full(nV, 0.05)
    clear = UNDER_CLEAR_MM / 1000

    def deficit(X, Dx, room):
        """Per point: (how far it must go in to lie `clear` inside the garment, it is under garment)."""
        t_out = gd.ray_first_hit(X, Dx, TA, TB, TC)
        inside = np.isfinite(t_out)
        need = np.where(inside, np.maximum(clear - t_out, 0.), 0.)
        o = np.flatnonzero(~inside)
        poke = np.zeros(len(X), bool)
        if len(o):
            t_in = gd.ray_first_hit(X[o], -Dx[o], TA, TB, TC)
            hit = t_in < room[o]
            poke[o[hit]] = True
            need[o[hit]] = t_in[hit] + clear
        return need, inside | poke
    G = _bary_grid(UNDER_SAMPLES)
    G = G[(G > 1e-9).all(1)]                                          # (the inner samples: the corners are the vertices themselves)
    Fb = g.F[body_f]
    move = np.zeros(nV)
    under = np.zeros(nV, bool)
    cap = UNDER_MAX_RADIUS * rad
    left = rounds = 0
    for rounds in range(1, UNDER_ROUNDS + 2):
        V = V0 - D * move[:, None]
        step = np.zeros(nV)
        step[idx], u = deficit(V[idx], D[idx], rad[idx] - move[idx])
        under[idx] |= u
        ff = Fb[(under[Fb] & ~fixed[Fb]).all(1)]                      # the faces wholly under garment: their samples too
        left = 0
        if len(ff):
            S = np.einsum('sk,fkc->fsc', G, V[ff]).reshape(-1, 3)
            Ds = np.einsum('sk,fkc->fsc', G, D[ff]).reshape(-1, 3)
            Ds /= np.maximum(np.linalg.norm(Ds, axis=1), 1e-12)[:, None]
            room = np.einsum('sk,fk->fs', G, (rad - move)[ff]).ravel()
            need = deficit(S, Ds, room)[0].reshape(len(ff), -1).max(1)
            left = int((need > 1e-6).sum())
            np.maximum.at(step, ff.ravel(), np.repeat(need, 3))
        step[fixed] = 0.
        step = np.minimum(step, cap - move)
        if step.max() <= 1e-6 or rounds > UNDER_ROUNDS:
            break
        move += step
    V = V0 - D * move[:, None]
    return Mesh(V, g.F, g.role, g.part, g.prov), notes | {
        'under': int(under.sum()), 'moved': int((move > 1e-9).sum()), 'max_move_mm': round(float(move.max()) * 1000, 1),
        'mean_move_mm': round(float(move[move > 1e-9].mean()) * 1000, 1) if (move > 1e-9).any() else 0.,
        'at_limit': int((move >= cap - 1e-9).sum()), 'rounds': int(min(rounds, UNDER_ROUNDS)), 'left': left,
        'rim_faces': int((under[Fb].any(1) & ~(under[Fb] & ~fixed[Fb]).all(1)).sum()),   # faces across the garment's rim (or at the ring): as the vertex rule leaves them
        'axis': 'bone' if axis is not None and len(axis) >= 2 else 'normal'}


def follow_apply(X, base, follow):
    """In place on X (positions of a morph target, `base` = the Amount 0 positions; or with base None, X = displacements): every vertex of
    `follow` (the lips' rows and lid centres: (vertex, source vertices, weights)) takes the weighted displacement of its sources, so a lip keeps
    its shape along every slider."""
    for v, src, w in follow or ():
        if base is None:
            X[v] = np.asarray(w) @ X[src]
        else:
            X[v] = base[v] + np.asarray(w) @ (X[src] - base[src])
    return X


def build_layer(m, slot, body, gd, garment=None, skin_only=False, reach_mm=None, hold=None, bridge=None, stitch='weld', axis=None):
    """The layer (`garment`: see select_layer; `skin_only`: a slot without garment is still a layer, the bare hand of a mirrored outfit), with BODY_BAND: at every seam its own skin reaches all round, with no garment over the body strip next to it, the layer's
    skin is cut at the body's NEXT row of vertices instead of the seam and the strip between is the game body's own faces (prov 'seamband'),
    so both sides of the seam have the body's exact shape. A seam whose generated skin does not join the next row all round falls back.
    `stitch` (a limb piece's stitch method, STITCH_METHODS; 'weld' = everything above, unchanged) and `axis` (the limb's bone line for the lips,
    `stitch_axis`): 'strip' and 'garment' have no body band; the record then carries `stitch` = {method, constants, counts} and, with lips,
    `_follow` (see add_end_caps; the caller takes it out before the record is written)."""
    import copy
    ob = out_body(body, gd)
    rings0 = rings_of(ob, slot, gd)
    if stitch != 'weld':
        lay, U1, rec = _build_layer(m, slot, body, gd, rings0, [], garment, skin_only, reach_mm, hold, bridge, stitch, axis)
    else:
        lay, U1, rec = _build_layer(m, slot, body, gd, rings0, [], garment, skin_only, reach_mm, hold, bridge)
    if not BODY_BAND or lay is None or not rings0 or stitch in ('strip', 'garment'):
        return lay, U1, rec
    use = {k: 1.0 for k, nk in enumerate(rec['seams']['rings'])       # no garment rule (user 2026-11-24); a ring only the skin bridge joined has no strip
           if _full(nk.get('joined_before_bridge', nk.get('ring_edges_joined', '0/0')))}
    tried = []
    for _ in range(5):
        if not use:
            break
        tried.append({int(k): w for k, w in use.items()})
        lay2, U2, rec2 = _build_layer(m, slot, body, gd, rings0, use, garment, skin_only, reach_mm, hold, bridge, **({'stitch': stitch, 'axis': axis} if stitch != 'weld' else {}))
        if lay2 is None:
            break
        bad = [k for k in use if not rec2['band'][k]['inner_complete']]
        if not bad:
            rec2['band_tries'] = tried
            return lay2, U2, rec2
        for k in bad:                                                 # a full-row strip that cannot be joined is tried narrower, then dropped
            if use[k] >= 1 and BAND_NARROW:
                use[k] = BAND_NARROW
            else:
                del use[k]
    rec['band_tries'] = tried
    return lay, U1, rec


BAND_NARROW = 0.4            # a seam whose full body strip cannot be joined (the generated skin does not reach all round the body's next row: a
                             # mail hem above the knee) is tried with a strip this fraction of the first row wide (its faces split there)


def _band_body(ob, slot, rings0, use):
    """The output body with the strip of each used ring k marked part -2 (k -> width: 1 = the body's faces touching the ring on the slot side,
    less = those faces split at that fraction of the way from the ring to the next row, the outer part the strip). New vertices sit on the
    ring-to-inner edges, shared by both faces of the edge (the strip's edges inside are split alike, so no T-junction). Returns the body, with
    `part_orig` (each face's part before the marking)."""
    import copy
    V, F, part, orig = [*ob.V], [], [], []
    newv = {}
    strip_of = np.full(len(ob.F), -1)
    for k in use:
        strip_of[_strip(ob, slot, rings0[k]) & (strip_of < 0)] = k
    ring_sets = {k: set(np.asarray(rings0[k]['ids']).tolist()) for k in use}

    def x(r, i, fr):
        key = (r, i)
        if key not in newv:
            newv[key] = len(V)
            V.append(ob.V[r] + fr * (ob.V[i] - ob.V[r]))
        return newv[key]

    def add(t, pp, pf):
        F.append(tuple(t))
        part.append(pp)
        orig.append(pf)
    for fi, f in enumerate(ob.F):
        k = int(strip_of[fi])
        pf = int(ob.part[fi])
        f = [int(v) for v in f]
        if k < 0:
            add(f, pf, pf)
            continue
        fr = use[k]
        onr = [v in ring_sets[k] for v in f]
        if fr >= 1 or all(onr) or not any(onr):
            add(f, -2, pf)
            continue
        if sum(onr) == 2:                                             # (r1, r2, i): the ring edge's strip quad, the rest a triangle
            j = onr.index(False)
            i, r1, r2 = f[j], f[(j + 1) % 3], f[(j + 2) % 3]
            x1, x2 = x(r1, i, fr), x(r2, i, fr)
            add((r1, r2, x2), -2, pf)
            add((r1, x2, x1), -2, pf)
            add((x1, x2, i), pf, pf)
        else:                                                         # (r, i1, i2): the strip a triangle at the ring vertex, the rest a quad
            j = onr.index(True)
            r, i1, i2 = f[j], f[(j + 1) % 3], f[(j + 2) % 3]
            x1, x2 = x(r, i1, fr), x(r, i2, fr)
            add((r, x1, x2), -2, pf)
            add((x1, i1, i2), pf, pf)
            add((x1, i2, x2), pf, pf)
    V, F, part, orig = np.array(V), np.array(F, np.int64), np.array(part, np.int64), np.array(orig, np.int64)
    keep = np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1) > 1e-12   # the constructor's own test, so it
    F, part, orig = F[keep], part[keep], orig[keep]                   # drops nothing and the face order (and part_orig) stays
    fb = copy.copy(ob)
    for a in [a for a in fb.__dict__ if a == '_pn' or a.startswith('_gpu')]:   # caches of the output body: the GPU triangle buffer above
        del fb.__dict__[a]                                            # all (shared by the shallow copy, the band body released it on its
                                                                      # first query and the output body's next query hit a dead buffer:
                                                                      # every worker fell back to the CPU)
    type(ob).__init__(fb, V, F, part, ob.part_names)
    for a in ('H', 'o', '_race'):
        if hasattr(ob, a):
            setattr(fb, a, getattr(ob, a))
    assert len(fb.F) == len(F), 'band body: faces dropped'
    fb.part_orig = orig
    return fb


def _build_layer(m, slot, body, gd, rings0, use, garment=None, skin_only=False, reach_mm=None, hold=None, bridge=None, stitch='weld', axis=None):
    import copy
    from shell_slots import Mesh
    ob = out_body(body, gd)
    if stitch == 'garment':                                           # garment only: the layer has no seam (nothing joined, pinned, banded or capped)
        rings0 = []
    if use:
        fb = _band_body(ob, slot, rings0, use)                        # the strips are out of the slot for the cut
        band = fb.part == -2
        rings = rings_of(fb, slot, gd)
    else:
        band, fb, rings = None, ob, rings0
    if stitch == 'garment':
        lay, seam, selnotes = select_garment(m, slot, body, gd, garment)
    elif stitch == 'strip':
        lay, seam, selnotes = select_layer(m, slot, rings, body, gd, field_body=fb, garment=garment, cut_mm=STRIP_BACK_MM)
    else:
        lay, seam, selnotes = select_layer(m, slot, rings, body, gd, field_body=fb, garment=garment, reach_mm=reach_mm)
    if not len(lay.F) or not (skin_only or (lay.role != gd.SKIN).any()):
        return None, None, {'skipped': 'no garment in this slot'}
    held = None                                                       # `hold` (positions; ELBOW_SEAM): vertices nothing may move at Amount 0
    if hold is not None and len(hold) and len(lay.V):
        from scipy.spatial import cKDTree
        held = cKDTree(np.asarray(hold, np.float64)).query(lay.V)[0] < 1e-9
    if stitch == 'garment':
        snotes = {'stitch': 'garment', 'rings': []}
    elif stitch == 'strip':
        lay, snotes = strip_to_rings(lay, seam, rings, gd, body)
        strip_rings = snotes['rings']
    else:
        lay, snotes = snap_to_rings(lay, seam, rings, gd, body, hold=held)
    lay = gd.compact(lay)
    if held is not None:
        from scipy.spatial import cKDTree
        held = cKDTree(np.asarray(hold, np.float64)).query(lay.V)[0] < 1e-9
    allr = list(rings) + ([R for R in rings0] if use else [])
    rq = {tuple(x) for R in allr for x in np.round(R['P'] * 1e7).astype(np.int64)}
    on_ring = np.array([tuple(x) in rq for x in np.round(lay.V * 1e7).astype(np.int64)], bool)
    for R in rings:                                                   # and vertices put ON a ring edge (LINE_SNAP_MM)
        A, B = R['P'], np.roll(R['P'], -1, 0)
        AB = B - A
        t_ = np.clip(((lay.V[:, None] - A[None]) * AB[None]).sum(2) / np.maximum((AB ** 2).sum(1), 1e-18)[None], 0, 1)
        on_ring |= np.linalg.norm(A[None] + t_[..., None] * AB[None] - lay.V[:, None], axis=2).min(1) < 1e-7
    ring_v = np.flatnonzero(on_ring)
    lq = {tuple(x) for x in np.round(lay.V * 1e7).astype(np.int64)}
    orig = {tuple(x) for R in rings0 for x in np.round(R['P'] * 1e7).astype(np.int64)}    # the seam rings' own vertices (by position)
    ring_orig_present = len(orig & lq)
    for R, nk in zip(rings, snotes['rings']):
        nk['ring_edges_joined'] = _joined(lay, R)
    blend_notes = seam_blend(lay, body, ring_v, gd)
    U1, anotes = _memo('amount', amount_morph, lay, (ring_v, slot, [R['P'] for R in rings]), lay, body, ring_v, gd, rings, slot)
    anotes['seam_blend'] = blend_notes
    if WALL_CLEAR:                                                    # both ends of the slider: no inner wall through an outer one
        side = wall_sides(lay, body, gd)
        fixed = np.zeros(len(lay.V), bool)
        fixed[ring_v] = True
        fixed0 = fixed | held if held is not None else fixed          # (the Amount-100 move of a held vertex is set afterwards, ElbowSeam)
        anotes['walls'] = {'a0': wall_clearance(lay, lay.V, side, fixed0), 'a100': wall_clearance(lay, U1, side, fixed)}
    band_notes = {}
    if use:
        for k in use:                                                 # the rings the strip of ring k leaves on its slot side
            sk = band & np.isin(fb.F, rings0[k]['ids']).any(1)
            sv = set(fb.F[sk].ravel().tolist())
            own = set(np.asarray(rings0[k]['ids']).tolist())
            inner = [j for j, R in enumerate(rings) if set(np.asarray(R['ids']).tolist()) <= sv and not set(np.asarray(R['ids']).tolist()) <= own]
            band_notes[k] = {'faces': int(sk.sum()), 'width': use[k], 'inner_rings': inner,
                             'inner_joined': [snotes['rings'][j]['ring_edges_joined'] for j in inner],
                             'inner_complete': bool(inner) and all(_full(snotes['rings'][j]['ring_edges_joined']) for j in inner)}
        q = {tuple(x): i for i, x in enumerate(np.round(lay.V * 1e7).astype(np.int64))}
        Vn, Un, Fb = [*lay.V], [*U1], []
        for f in fb.F[band]:
            ids = []
            for v in f:
                key = tuple(np.round(fb.V[v] * 1e7).astype(np.int64))
                if key not in q:
                    q[key] = len(Vn)
                    Vn.append(fb.V[v].copy())
                    Un.append(fb.V[v].copy())
                ids.append(q[key])
            Fb.append(ids)
        lay = Mesh(np.array(Vn), np.r_[lay.F, np.array(Fb, np.int64)], np.r_[lay.role, [gd.SKIN] * len(Fb)], np.r_[lay.part, fb.part_orig[band]],
                   np.r_[lay.prov, ['seamband'] * len(Fb)])
        U1 = np.array(Un)
        h = _halfedges(lay)                                           # after welding: every inner ring edge has exactly two faces, one each way,
        for k in use:                                                 # and every outer (seam) edge exactly one, the strip's
            inner_ok = all(u is not None and u == (1, 1) for j in band_notes[k]['inner_rings'] for u in _ring_edge_use(lay, rings[j], h))
            outer_ok = all(u is not None and sum(u) == 1 for u in _ring_edge_use(lay, rings0[k], h))
            band_notes[k]['welded'] = bool(inner_ok and outer_ok)
            band_notes[k]['inner_complete'] = band_notes[k]['inner_complete'] and inner_ok and outer_ok
    h = _halfedges(lay)
    outer = [{'ring': k, 'ring_edges_joined': _joined(lay, R, h), 'band': k in use} for k, R in enumerate(rings0)]
    snotes['inner_rings'] = snotes['rings'] if use else []
    snotes['rings'] = outer
    bnotes = None
    if SKIN_BRIDGE and bridge is not None and rings0:                 # the shoe joins of an outfit: the game body's skin to a ring left unjoined
        lay, U1, bnotes = skin_bridge(lay, U1, ob, slot, rings0, [nk['ring_edges_joined'] for nk in outer], bridge, gd,
                                      under=(m.V, m.F[m.role != gd.SKIN]))
        if bnotes.get('faces'):
            h = _halfedges(lay)
            for k, (R, nk) in enumerate(zip(rings0, outer)):
                if k in bnotes['rings']:
                    nk['joined_before_bridge'] = nk['ring_edges_joined']
                    nk['ring_edges_joined'] = bnotes['rings'][k]['joined'] = _joined(lay, R, h)
                    if bnotes['rings'][k]['status'] == 'open' and _full(nk['ring_edges_joined']):
                        bnotes['rings'][k]['status'] = 'bridged'
    cnotes, enotes = [], {}
    full = [_full(nk['ring_edges_joined']) for nk in outer]
    necks = neck_rings(ob, rings0, gd) if NECK_CAP else []            # only seams joined all round get a closed cap (a partly covered one is
    caps = [R for R, f_ in zip(rings0, full) if f_ and any(R is C for C in necks)]   # closed whole by the end caps)
    if RING_CAPS:
        caps += [R for R, f_ in zip(rings0, full) if f_ and not any(R is C for C in caps)]
    if caps:
        lay, U1, cnotes = add_plugs(lay, U1, caps, gd, body) if stitch == 'socket' else add_caps(lay, U1, caps, gd)
    if END_CAPS:
        seam_keys = set()                                             # the real seam edges: consecutive ring vertices, by position
        for R in rings0:
            Pk = [tuple(x) for x in np.round(R['P'] * 1e7).astype(np.int64)]
            seam_keys |= {frozenset((Pk[i], Pk[(i + 1) % len(Pk)])) for i in range(len(Pk))}
        lay, U1, enotes = add_end_caps(lay, U1, seam_keys, gd, necks=neck_spots(ob, rings0, gd),
                                       **({'lip': {'body': body, 'axis': axis}} if stitch in ('socket', 'garment') else {}))
    follow = enotes.pop('_follow', None)                              # the lips' rows: they take their rim's move along every slider
    pinned = None
    if _patch_guards():                                               # the slider guard's pins: seam vertices (rings, the seam band, ring caps) with no move
        pinned = np.zeros(len(lay.V), bool)                           # (garment kept hidden is not pinned: the averaging may move it along)
        pinned[ring_v] = True
        pinned[np.unique(lay.F[np.isin(lay.prov, ['seamband', 'cap', 'skinfill', 'plug'])])] = True
        pinned &= np.linalg.norm(U1 - lay.V, axis=1) <= 1e-9
    pre = average_fold_guard(lay, U1, AVERAGE_FOLD_ROUNDS, SLIDER_AVERAGE_DEG) if _average_guards() else None
    gnotes = slider_fold_guard(lay, U1, pinned=pinned)                               # last: nothing may turn over anywhere along the slider
    if pre is not None:
        gnotes['average'] = pre
    if follow:                                                        # (the guards may have changed a rim's move: the lip follows it again)
        follow_apply(U1, lay.V, follow)
    if WALL_CLEAR:                                                    # (the guard can pull Amount 100 back towards Amount 0: re-counted)
        side = wall_sides(lay, body, gd)
        gnotes['wall_crossings_left'] = [int(len(wall_crossings(X, lay.F, side)[0])) for X in (lay.V, U1)]
    srec = {}
    if stitch != 'weld':                                              # notes.stitch of the slot JSON (absent on a welded layer)
        count = lambda name: int((lay.prov == name).sum())            # noqa: E731
        srec = {'stitch': {'method': stitch, 'constants': stitch_constants(stitch),
                           'counts': {'strip_faces': count('strip'), 'lip_faces': count('lip'), 'plug_faces': count('plug'), 'lips': int(enotes.get('lips', 0)),
                                      'cut_vertices': int(selnotes.get('vertices_added', 0) + selnotes.get('cut_slid', 0)) if stitch == 'strip' else 0,
                                      'skin_faces': int(((lay.role == gd.SKIN) & ~np.isin(lay.prov, ['lip', 'endcap'])).sum()),
                                      'ring_vertices_pinned': int(len(ring_v))}},
                **({'_follow': {'rows': follow, 'static': np.unique(lay.F[lay.prov == 'plug'])}} if follow or count('plug') else {})}
        why = {}                                                      # what the method did NOT do here, and why (the app shows it)
        skin = srec['stitch']['counts']['skin_faces']
        no_skin = 'the piece has no generated skin here (its garment crosses the ring)'
        if stitch == 'strip' and not count('strip'):
            why['strip'] = 'the slot has no ring' if not rings else no_skin if not skin else \
                'the skin border does not go round the ring' if any(nk.get('left') for nk in strip_rings) else \
                'no skin border between the ring and the cut (the garment crosses the ring)'
        if stitch == 'socket' and not count('plug'):
            fb = [nk['reason'] for nk in cnotes if nk.get('fallback')]
            why['plug'] = f'ring cap kept: {fb[0]}' if fb else 'the slot has no ring' if not rings0 else no_skin if not skin else \
                'the skin joins no ring all round (the garment crosses the ring)'
        if stitch == 'garment' and not selnotes.get('skin_faces_left_out'):
            why['skin'] = 'the piece has no generated skin to leave out (its garment crosses the ring): the same piece as socket'
        if stitch in ('socket', 'garment') and not enotes.get('lips'):
            skipped = sorted(set(enotes.get('lips_skipped', [])))
            why['lip'] = ('no rim for a lip: ' + ', '.join(skipped)) if skipped else 'the garment has no open rim'
        if why:
            srec['stitch']['why'] = why
            if len(why) == {'strip': 1, 'socket': 2, 'garment': 2}[stitch]:   # nothing of the method applies: the piece is the welded one
                srec['stitch']['no_op'] = '; '.join(why.values())
    return lay, U1, {**srec, 'select': selnotes, 'seams': snotes, 'amount': anotes, 'neck_caps': cnotes, 'end_caps': enotes, 'faces': int(len(lay.F)), **({'skin_bridge': bnotes} if bnotes else {}),
                     'band': band_notes, 'slider_fold_guard': gnotes, 'ring_vertices': int(len(ring_v)),
                     'ring_vertices_expected': int(sum(len(R['P']) for R in rings0)),
                     'ring_original_merged': max(len(orig) - ring_orig_present, 0),               # seam-ring vertices that are no longer a vertex of the layer
                     'ring_line_vertices': max(int(len(ring_v)) - ring_orig_present, 0)}          # other vertices ON a ring line / inner ring (inserted by the snap)


def write_layer(race, slot_key, set_name, lay, U1, rec, gd, split=None, extra=None):
    """<OUT_DIR>/<slot>.glb (+ morph 'fill'), <slot>.json (the notes) and scenes/<slot>__a0.npz / __a100.npz (the arrays the check tools read:
    gV positions, gF faces, gC role colours, gRole / gProv the role and provenance NAME of every face). `split` (the shoulder weight per vertex,
    SHOULDER_SPLIT_RACES): the GLB has the two targets 'fill' = (1 - w) D and 'fill_shoulders' = w D, and both npz files carry gW = w (the
    __a100 positions stay base + D: Amount 100 with Shoulders 100). `extra` ({morph name: positions at weight 1}; limb_morphs.py: an armour
    glove's 'glove_size', an armour boot's 'boot_top', a knee-cop torso's 'knee_cop'): more morph targets after those; none = the bytes are what they were."""
    from shell_slots import face_colours, glb_bytes
    d = Path(OUT_DIR)
    (d / 'scenes').mkdir(parents=True, exist_ok=True)
    stem = slot_key
    more = {'extra': extra} if extra else {}
    (d / f'{stem}.glb').write_bytes(glb_bytes(lay, U1, **more) if split is None or U1 is None else glb_bytes(lay, U1, split=(SHOULDER_MORPH, split), **more))
    extra = {} if split is None else {'gW': np.asarray(split, np.float32)}
    for tag, X in (('a0', lay.V), ('a100', U1 if U1 is not None else lay.V)):
        np.savez_compressed(d / 'scenes' / f'{stem}__{tag}.npz', gV=X.astype(np.float32), gF=lay.F.astype(np.int32),
                            gC=face_colours(lay, 'role').astype(np.float32), gRole=lay.role.astype('<U10'), gProv=lay.prov.astype('<U8'), **extra)
    rec.update({'race': race, 'slot': slot_key, 'set': set_name, 'glb': f'{stem}.glb', 'faces': int(len(lay.F)), 'code_mtime': gd.CODE_MTIME})
    (d / f'{stem}.json').write_text(json.dumps(rec, default=float, indent=1), encoding='utf-8')


ISLAND_CM2 = 300.0           # a stray patch of a section smaller than this (mislabelled faces; elf_female has 213 cm2 shin patches on the thighs that
                             # made a second "knee" ring) joins the section around it; real sections are all > 900 cm2


def tidy_parts(body, gd):
    """Stray islands of a section (human_male: 2 neck faces under the jaw, elf_female: single torso faces, orc_male: shin patches) make extra
    little rings no stitch can close: each island under ISLAND_CM2 takes the part of the section around it. In place on the (cached) game body,
    once per process, the same for every layer and bare piece of the race. Real separate pieces (a halfling hand) are far bigger."""
    if getattr(body, '_tidied', False):
        return getattr(body, '_tidy_notes', {})
    from scipy import sparse
    from scipy.sparse import csgraph
    E = np.concatenate([body.F[:, [0, 1]], body.F[:, [1, 2]], body.F[:, [2, 0]]])
    fi = np.tile(np.arange(len(body.F)), 3)
    k = np.sort(E, 1)
    o = np.lexsort((k[:, 1], k[:, 0]))
    ks, fs = k[o], fi[o]
    same = np.r_[False, (ks[1:] == ks[:-1]).all(1)]
    pa, pb = fs[np.flatnonzero(same) - 1], fs[same]
    area = np.linalg.norm(np.cross(body.V[body.F[:, 1]] - body.V[body.F[:, 0]], body.V[body.F[:, 2]] - body.V[body.F[:, 0]]), axis=1) / 2
    moved = 0
    for _ in range(4):
        S = slots(body, gd, tidy=False)
        sid = np.full(len(body.F), -1)
        for i, key in enumerate(('head', 'torso', 'lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l')):
            if key in S:
                sid[np.isin(body.part, S[key])] = i
        m = sid[pa] == sid[pb]
        n, lab = csgraph.connected_components(sparse.coo_matrix((np.ones(m.sum()), (pa[m], pb[m])), shape=(len(body.F),) * 2), directed=False)
        ca = np.bincount(lab, area, n)
        small = np.flatnonzero(ca < ISLAND_CM2 / 1e4)
        changed = 0
        for c in small:
            f = np.flatnonzero(lab == c)
            nb = np.r_[pb[np.isin(pa, f)], pa[np.isin(pb, f)]]
            nb = nb[sid[nb] != sid[f[0]]]
            if not len(nb):
                continue                                              # a separate piece of the mesh, not a stray patch
            body.part[f] = np.bincount(body.part[nb]).argmax()
            changed += len(f)
        moved += changed
        if not changed:
            break
    body._tidied = True
    body._tidy_notes = {'faces_relabelled': int(moved), 'limbs_replaned': replane_limbs(body, gd)}
    return body._tidy_notes


_LAYER_BODY = {}


def get_body(race, gd):
    """The game body of a race for the layers: a COPY with its own part labels (tidy_parts / replane_limbs relabel it; the cached canonical body
    that alignment and load_shell use stays untouched), tagged with its race (replane_limbs reads the race's rig)."""
    import copy
    if race not in _LAYER_BODY:
        body = copy.copy(gd.game_body(race))
        body.part = body.part.copy()
        body._race = race
        _LAYER_BODY[race] = body
    return _LAYER_BODY[race]


def out_body(body, gd):
    """The game mesh layers are MADE from: the real game body (body.orig when the measuring body was subdivided: same surface, ~3.4x fewer
    triangles), each face labelled with the part of the measuring body at its centre (so tidy_parts / replane_limbs carry over). Seams, bare
    layers and body strips come from this; distances are still measured on `body`."""
    import copy
    o = getattr(body, 'orig', None)
    if o is None:
        return body
    stamp = hash(body.part.tobytes())
    if getattr(body, '_out_stamp', None) != stamp:
        g = copy.copy(o)
        _, tri, _ = body.closest(o.V[o.F].mean(1))
        g.part = body.part[tri].copy()
        g._race = getattr(body, '_race', None)
        body._out, body._out_stamp = g, stamp
    return body._out


def replane_limbs(body, gd):
    """A knee / elbow border that strays more than LIMB_REPLANE_MM from flat (a mislabelled base: elf_female's shin label runs up the outside
    of the thigh) is re-drawn: the faces of the two limb parts go to the upper or lower part by the side of the plane through the joint (rig:
    head of the lower bone), normal halfway between the upper and the lower bone. In place, on the cached body."""
    race = getattr(body, '_race', None)
    if race is None:
        return []
    rp = gd.bf.BASE_CACHE / f'{race}_rig.npz'
    if not rp.is_file():
        return []
    z = gd.load_npz(rp, {'bone_names': 'US', 'bone_head': 'f', 'bone_tail': 'f'})
    bn = [str(x) for x in z['bone_names']]
    unit = lambda x: x / max(np.linalg.norm(x), 1e-12)               # noqa: E731
    done = []
    cent = body.V[body.F].mean(1)
    for side in 'lr':
        for up, lo, slot_key in (('thigh_stretch', 'leg_stretch', 'lower_leg'), ('arm_stretch', 'forearm_stretch', 'lower_arm')):
            S = slots(body, gd, tidy=False)
            key = f'{slot_key}.{side}'
            un, ln = f'{up}.{side}', f'{lo}.{side}'
            if key not in S or un not in body.part_names or ln not in body.part_names or un not in bn or ln not in bn:
                continue
            rings = rings_of(body, S[key], gd)
            dev = max((float(np.abs((R['P'] - R['c']) @ R['a']).max()) for R in rings), default=0.)
            if dev < LIMB_REPLANE_MM / 1000:
                continue
            joint = z['bone_head'][bn.index(ln)]
            n = unit(unit(joint - z['bone_head'][bn.index(un)]) + unit(z['bone_tail'][bn.index(ln)] - joint))
            ui, li = body.part_names.index(un), body.part_names.index(ln)
            sel = np.isin(body.part, [ui, li])
            body.part[sel] = np.where((cent[sel] - joint) @ n > 0, li, ui)
            done.append({'limb': key, 'border_deviation_mm': round(dev * 1000), 'faces': int(sel.sum())})
            body._replanes = getattr(body, '_replanes', []) + [(joint, n, ui, li)]
    return done


def slots(body, gd, tidy=True):
    if tidy:
        tidy_parts(body, gd)
    P = lambda *n: gd.parts(body, *n)  # noqa: E731
    S = {'head': P('head.x')}
    for s in 'lr':
        S[f'lower_arm.{s}'] = gd.lower_arm(body, s)
        S[f'lower_leg.{s}'] = gd.lower_leg(body, s)
    low = sum((S[f'lower_arm.{s}'] + S[f'lower_leg.{s}'] for s in 'lr'), [])
    S['torso'] = [p for p in gd.all_parts(body) if p not in S['head'] + low]
    S['outfit'] = [p for p in gd.all_parts(body) if p not in S['head']]
    # the shoe joins of an outfit (user 2026-11-28): the foot alone below the ankle, and the outfit above each join. Only where the body has
    # the parts (the gnome has no legs: no shoe slots, her outfit stays one layer)
    legs = sum((S[f'lower_leg.{s}'] for s in 'lr'), [])
    for s in 'lr':
        S[f'foot.{s}'] = P(f'foot.{s}')
    feet = S['foot.l'] + S['foot.r']
    S[ABOVE['knee']] = [p for p in S['outfit'] if p not in legs] if legs else []
    S[ABOVE['ankle']] = [p for p in S['outfit'] if p not in feet] if feet else []
    # the game hands (user 2026-12-03, the outfit hand joins): the bare `hand.r/.l` layers are the Game hands at the wrist join (the bare
    # lower_arm.r/.l at the elbow join), like the bare feet are Barefoot at the ankle join
    for s in 'lr':
        S[f'hand.{s}'] = P(f'hand.{s}')
    # the bare shins (user 2026-12-14, toggleable bare shins under donor knee-join shoes: shin only, no foot, contract 5)
    for s in 'lr':
        S[f'shin.{s}'] = P(f'leg_stretch.{s}')
    return {k: v for k, v in S.items() if v}


ABOVE = {'knee': 'outfit_above_knee', 'ankle': 'outfit_above_ankle'}   # join -> the slot of the outfit above it
BELOW = {'knee': 'lower_leg', 'ankle': 'foot'}                         # join -> the limb slot below it (+ '.r' / '.l'): the shoe
JOINS = ('knee', 'ankle')


LEG_CENTRE = True            # body armour: a generated leg standing off the game leg (the alignment saw too little bare skin on it: magic plate
LEG_CENTRE_MIN_MM = 30.0     # mail 15 human_male right leg 49-83 mm forward, the left within 12 mm) is moved onto it, when its SHIN sections (the
LEG_CENTRE_MAX_MM = 150.0    # generated bare skin: reliable) are off by more than this; sections 0.2-0.8 of the thigh and 0.2-0.6 of the shin give
LEG_OUTLIER_MM = 40.0        # the offset (a section this far from their median - a skirt or tasset - is not used), interpolated along the leg,
LEG_SECTIONS = ((0, .2), (0, .4), (0, .6), (0, .8), (1, .2), (1, .4), (1, .6))   # tapering to nothing at the hip joint
LEG_AGREE_MM = 30.0          # the shin's skin sections must agree within this to trigger (dwarf plate 15: 15 and 63 mm apart, no real offset)
LEG_VOTE = 0.5               # a vertex is on the leg (and moves with it) when at least this share of its faces are leg faces


def centre_legs(m, body, gd):
    """Move each generated leg of a body-armour module across the game leg by the offset of their cross-section centres (see LEG_CENTRE_MIN_MM).
    The trigger is the generated BARE SKIN of the shin (asymmetric armour on a leg that is in place does not trigger it); the offset profile comes
    from all the leg's faces. Each vertex moves by the share of its faces that are on
    that leg (a vertex also on the pelvis or the other leg moves partly, the pelvis not at all), tapering to nothing at the hip joint (a vertex
    is on the leg when LEG_VOTE of its faces are: a fixed rule, not the label of whichever face was written last). Faces the correction turns
    over (where the generated leg's offset changes steeply below the hip) are counted in the notes. In place."""
    pn = body.part_names
    root = [i for i, n in enumerate(pn) if n.startswith(('root', 'spine'))]
    notes = {}

    def vs(ids):
        return set(body.F[np.isin(body.part, ids)].ravel().tolist())
    nV = len(m.V)
    inc = np.maximum(np.bincount(m.F.ravel(), minlength=nV), 1)
    D = np.zeros_like(m.V)
    skin_f = m.role == gd.SKIN
    for side in ('r', 'l'):
        names = [f'thigh_stretch.{side}', f'leg_stretch.{side}', f'foot.{side}']
        if not all(n in pn for n in names) or not root:
            continue
        th, lg, ft = (pn.index(n) for n in names)
        if min(int(np.isin(body.part, ids).sum()) for ids in ([th], [lg], [ft], root)) < 4:   # a leg-less body (the gnome: parts named, no faces)
            notes[side] = 'no game leg'
            continue
        J0, J1, J2 = gd._joint(body, vs([th]), vs(root)), gd._joint(body, vs([th]), vs([lg])), gd._joint(body, vs([lg]), vs([ft]))
        segs = [(J0, J1), (J1, J2)]
        legp = [pn.index(n) for n in (f'thigh_stretch.{side}', f'leg_stretch.{side}', f'knee_cop.{side}') if n in pn]
        mf, gf = np.isin(m.part, legp), np.isin(body.part, [th, lg])
        sf = np.isin(m.part, [lg]) & skin_f                           # the generated bare shin
        us, offs, skin_offs = [], [], []
        for k, fr in LEG_SECTIONS:
            A, B = segs[k]
            Lk = np.linalg.norm(B - A)
            a = (B - A) / max(Lk, 1e-9)
            gc = gd._section_centre(body.V, body.F[gf], A, a, fr * Lk)
            if gc is None:
                continue
            mc = gd._section_centre(m.V, m.F[mf], A, a, fr * Lk)
            if mc is None:
                continue
            o = gc - mc
            us.append(k + fr)
            offs.append(o - (o @ a) * a)
            sc = gd._section_centre(m.V, m.F[sf], A, a, fr * Lk) if k == 1 else None
            if sc is not None:                                        # the trigger's own measure: the generated bare shin alone
                o = gc - sc
                skin_offs.append(o - (o @ a) * a)
        if len(us) < 4:
            notes[side] = 'too few sections'
            continue
        us, offs = np.array(us), np.array(offs)
        keep = np.linalg.norm(offs - np.median(offs, axis=0), axis=1) < LEG_OUTLIER_MM / 1000
        so = np.array(skin_offs).reshape(-1, 3)                       # the trigger: skin sections, without those far from their own median
        so = so[np.linalg.norm(so - np.median(so, axis=0), axis=1) < LEG_OUTLIER_MM / 1000] if len(so) else so
        agree = len(so) >= 2 and float(np.linalg.norm(so[:, None] - so[None], axis=2).max()) < LEG_AGREE_MM / 1000
        mag = float(np.median(np.linalg.norm(so, axis=1))) if agree else 0.   # (sections that disagree - a stubby dwarf shin - say nothing)
        notes[side] = {'shin_skin_offset_mm': round(mag * 1000, 1), 'skin_sections': int(len(so)), 'sections': int(len(us)),
                       'outliers': int((~keep).sum()),
                       'offsets_mm': {f'{"thigh" if u < 1 else "shin"}{u % 1:.1f}': [round(float(x) * 1000) for x in o] for u, o in zip(us, offs)}}
        if mag < LEG_CENTRE_MIN_MM / 1000 or keep.sum() < 3:
            continue
        us, offs = us[keep], offs[keep]
        on_leg = np.isin(m.part, legp + [ft])
        share = np.bincount(m.F[on_leg].ravel(), minlength=nV) / inc
        sel = np.flatnonzero(share >= LEG_VOTE - 1e-9)                # (a fixed rule, not the label of whichever face was written last)
        P = m.V[sel]
        a0 = (J1 - J0) / np.linalg.norm(J1 - J0)
        a1 = (J2 - J1) / np.linalg.norm(J2 - J1)
        t0 = (P - J0) @ a0 / np.linalg.norm(J1 - J0)
        t1 = (P - J1) @ a1 / np.linalg.norm(J2 - J1)
        u = np.where(t0 <= 1, np.clip(t0, 0, 1), 1 + np.clip(t1, 0, 1))
        o = np.stack([np.interp(u, us, offs[:, c]) for c in range(3)], 1)
        x = np.clip(u / us.min(), 0, 1)
        o *= (x * x * (3 - 2 * x))[:, None]                           # nothing at the hip joint, in full from the first section down
        n_ = np.linalg.norm(o, axis=1, keepdims=True)
        o = np.where(n_ > LEG_CENTRE_MAX_MM / 1000, o * (LEG_CENTRE_MAX_MM / 1000) / np.maximum(n_, 1e-12), o)
        D[sel] += o
        notes[side]['moved_vertices'] = int(len(sel))
        notes[side]['max_move_mm'] = round(float(np.linalg.norm(o, axis=1).max()) * 1000, 1)
    if np.abs(D).max() > 0:
        F = m.F
        n0 = np.cross(m.V[F[:, 1]] - m.V[F[:, 0]], m.V[F[:, 2]] - m.V[F[:, 0]])
        live = np.linalg.norm(n0, axis=1) > 1e-12

        def turned(Dx):
            X = m.V + Dx
            n1 = np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])
            return live & ((n0 * n1).sum(1) <= 0)
        notes['faces_turning_over'] = int(turned(D).sum())            # (reported: halving their moves only spread them, a cascade of halvings
                                                                      # left the knee 85 mm behind the leg; smoothing the field turned more)
    m.V = m.V + D
    return notes


# ----------------------------------------------------------------------------------------------- outfit shoes (user 2026-11-28)
# An outfit is generated with footwear on the anatomical RIGHT foot only (the left foot is a bare white anchor). The shoes are layers of their
# own, cut with the armour slot code above (build_layer: whole faces, seam vertices moved onto the game body's ring, end caps where garment
# runs past the ring), at one of two joins: the knee (the armour boot seam) or the ankle (the game body's leg_stretch | foot border).
# Not the wearable's ankle_foot_piece / split_pair (tools/tripo_pipeline/wearcut.py): the user found that it did not work well.

JOIN_WHOLE = 0.5             # a garment PIECE (connected faces of one colour role) lies below a join when at least this share of its area does: the
                             # armour rule (geodiv.kept_garment), per colour piece because an outfit is ONE connected surface from collar to shoe
FOOT_SHOD = 0.25             # the right foot is shod when at least this share of its surface is garment; below it the outfit is barefoot (a hem
                             # or a few mislabelled faces on the foot are not footwear; survey of the Aligned outfits 2026-11-28)
FOOT_FUSED = 0.5             # a piece that is NOT mostly below the join but holds this share of the foot's garment is the footwear itself, in one
                             # colour with what is above it (a tall boot at the ankle join, footed leggings): divided at the join by body part
FOOT_SEED = 0.05             # footwear starts at the pieces below the join that hold at least this share of the foot's garment, and grows over
                             # the pieces below the join that touch it (hose into a shoe at the knee join). Anything else below the join is NOT
                             # footwear: a skirt panel or a leg wrap round the shin stays with the outfit (survey of the Aligned outfits
                             # 2026-11-28: a barefoot outfit's skirt was half "shoe" at the knee join, 3800 cm2, its left half dropped)
TRIM_SHIN = 0.25             # a small piece of another colour wholly on the right lower leg (a sock top, a cuff: less than this share of the shin's
                             # surface) that touches the shoe and no other garment of the outfit goes with the shoe
SHOE_SLICES = 10             # the shin is measured in this many slices from the ankle to the knee
SHAFT_SHARE = 0.5            # a slice is boot shaft when the shoe's colour covers at least this share of it
SHAFT_MIN = 0.25             # a shaft shorter than this share of the shin is a shoe (ankle join), a longer one a boot (knee join)
THIGH_BAND = 0.25            # 'above the knee' is measured over this share of the shin's length up the thigh


def _role_pieces(m, gd):
    """(piece index per face, -1 for skin; garment face pairs sharing an edge): a piece = connected garment faces of ONE role."""
    garm = m.role != gd.SKIN
    pairs = gd.face_adjacency(m.F, garm)
    same = pairs[m.role[pairs[:, 0]] == m.role[pairs[:, 1]]]
    return gd.components(len(m.F), same, garm), pairs


def join_garment(m, body, gd, join):
    """Which garment of an outfit module is footwear at `join` ('knee' | 'ankle'). Per face: 0 = stays with the outfit above the join, 1 = the
    RIGHT shoe, 2 = the left twin of the right shoe (dropped: the left shoe is the mirrored right one), -1 = skin. Whole colour pieces, as
    the armour slots keep whole garment pieces. Nothing is footwear unless the right foot is shod (FOOT_SHOD):

      * footwear STARTS at the garment on the foot: a piece with at least JOIN_WHOLE of its area below the join on the right that holds
        FOOT_SEED of the foot's garment is the shoe, whole (its shaft may run past the join: it overlaps the outfit layer there and is
        end-capped, like a tall armour boot over the thigh);
      * it GROWS over the other pieces mostly below the join that touch it (hose into the shoe at the knee join);
      * anything else stays with the outfit, whole: trousers, leggings or a hem over the ankle run past the join and are end-capped; a skirt
        panel or a leg wrap round the shin that does not touch the footwear is not footwear, at either join;
      * EXCEPT the piece that holds FOOT_FUSED of the foot's garment without being mostly below the join: the footwear in one colour with what
        is above it. Only that piece is divided, by the body part of each face (whole faces, no slicing);
      * a small piece wholly on the right lower leg that touches only the shoe (TRIM_SHIN) goes with the shoe;
      * on the LEFT, a piece mostly below the join in a colour of the right shoe is its generated twin (left hose at the knee join, a left
        shoe the generator drew although that foot was to stay bare): dropped. Other garment on the left leg stays with the outfit.
    Returns (side per face, notes)."""
    pn = body.part_names
    ids = lambda *names: [pn.index(n) for n in names if n in pn]      # noqa: E731
    low = {'knee': ('leg_stretch', 'foot'), 'ankle': ('foot',)}[join]
    in_r = np.isin(m.part, ids(*[f'{n}.r' for n in low]))
    in_l = np.isin(m.part, ids(*[f'{n}.l' for n in low]))
    on_foot = np.isin(m.part, ids('foot.r'))
    on_shin = np.isin(m.part, ids('leg_stretch.r'))
    on_leg = np.isin(m.part, ids('leg_stretch.r', 'foot.r', 'knee_cop.r'))
    area = m.tri_area()
    garm = m.role != gd.SKIN
    lab, pairs = _role_pieces(m, gd)
    n = int(lab.max()) + 1 if garm.any() else 0
    side = np.where(garm, 0, -1)
    notes = {'join': join, 'pieces': n, 'shod': False, 'right': 0, 'left_dropped': 0, 'divided': 0, 'trim': 0}
    if not n:
        return side, notes

    def per_piece(mask):
        return np.bincount(lab[garm & mask], area[garm & mask], n)
    tot = np.maximum(per_piece(np.ones(len(m.F), bool)), 1e-18)
    foot_garm = float(area[on_foot & garm].sum())
    shod = bool(on_foot.any()) and foot_garm >= FOOT_SHOD * float(area[on_foot].sum())
    below = per_piece(in_r) >= JOIN_WHOLE * tot                        # could be footwear: mostly below the join on the right
    left = ~below & (per_piece(in_l) >= JOIN_WHOLE * tot)
    on_foot_share = per_piece(on_foot) / max(foot_garm, 1e-18)
    fused = ~below & ~left & shod & (on_foot_share >= FOOT_FUSED)
    right = below & shod & ((on_foot_share >= FOOT_SEED) | (per_piece(on_foot) >= JOIN_WHOLE * tot))   # footwear seeds (+ small disconnected straps wholly on foot.r)
    pl = np.maximum(lab, 0)
    side[garm & right[pl]] = 1
    side[garm & in_r & fused[pl]] = 1
    fused_l = garm & in_l & fused[pl]                                  # the left half of a fused piece (trousers + boots in one colour) goes too
    side[fused_l] = 2
    a, b = np.r_[pairs[:, 0], pairs[:, 1]], np.r_[pairs[:, 1], pairs[:, 0]]
    other = lab[a] != lab[b]
    a, b = a[other], b[other]                                         # garment faces of different pieces sharing an edge, both ways
    while shod:                                                       # grow over the pieces below the join that touch the footwear
        touch = np.zeros(n, bool)
        np.logical_or.at(touch, lab[a], side[b] == 1)
        new = below & touch & ~right
        if not new.any():
            break
        right |= new
        side[garm & new[pl]] = 1
    # the left twins: mostly below the join on the left, in a colour the right shoe has
    shoe_roles = np.unique(m.role[side == 1])
    piece_role = np.full(n, '', m.role.dtype)
    piece_role[lab[garm]] = m.role[garm]                              # (one role per piece)
    left &= np.isin(piece_role, shoe_roles)
    side[garm & left[pl]] = 2
    # trim: small pieces of another colour wholly on the right lower leg whose only garment neighbour is the shoe
    shin_area = max(float(area[on_shin].sum()), 1e-18)
    small = (per_piece(on_leg) >= 0.999 * tot) & (per_piece(on_shin) < TRIM_SHIN * shin_area) & ~right & ~left & ~fused
    trim = np.zeros(n, bool)
    for _ in range(4):
        shoe_nb, other_nb = np.zeros(n, bool), np.zeros(n, bool)
        np.logical_or.at(shoe_nb, lab[a], side[b] == 1)
        np.logical_or.at(other_nb, lab[a], side[b] != 1)
        new = small & shoe_nb & ~other_nb & ~trim
        if not new.any():
            break
        trim |= new
        side[garm & trim[pl]] = 1
    notes.update({'shod': shod, 'right': int(right.sum()), 'below_not_footwear': int((below & ~right & ~trim).sum()), 'left_dropped': int(left.sum()), 'divided': int(fused.sum()), 'trim': int(trim.sum()),
                  'shoe_cm2': round(float(area[side == 1].sum()) * 1e4, 1), 'left_dropped_cm2': round(float(area[side == 2].sum()) * 1e4, 1)})
    if fused_l.any():
        notes['left_fused_dropped'] = int(fused_l.sum())
    return side, notes


LEFT_HEM_MIN_DROP_MM = 15.0     # left hem must hang at least this much lower than right hem to trigger plane-slice
LEFT_HEM_NEAR_SHOE_MM = 60.0    # only trigger when the left overhang reaches within this distance above the right shoe top
LEFT_HEM_MAX_ABOVE_SHOE_MM = 80.0   # never slice higher than this above the right shoe top (protects knee-high diagonal coats/tunics)
LEFT_HEM_SNAP_MM = 4.0          # cut_at_plane vertex snap for the left hem plane


def left_hem_cut(m, side, arm_code, body, gd, join):
    """Plane-slice asymmetric left-leg trouser/garment overhang (user 2026-12-17): because the left foot is a bare anchor in concept
    generation, trousers on the left leg often hang lower than on the right leg (covering a bare ankle gap above sandals, or stabbing
    down through the mirrored left boot via long low-poly triangles). For each kept garment role on the left lower leg that also sits
    on the right leg and hangs at least LEFT_HEM_MIN_DROP_MM lower on the left while reaching near the right shoe top, slice those left
    leg faces cleanly on the horizontal plane Z = z_cut (matching the right leg's hem Z for that role) with `cut_at_plane`, setting
    the sub-faces below the plane to `side = 2`. Symmetric skirts/robes hanging equally on both legs stay untouched. Never mutates `m`
    in place when nothing is cut. Returns (m_out, side_out, arm_code_out, cuts_dict)."""
    pn = body.part_names
    ids = lambda *names: [pn.index(n) for n in names if n in pn]      # noqa: E731
    shoe_r = (side == 1)
    if not shoe_r.any():
        return m, side, arm_code, {}
    in_r_leg = np.isin(m.part, ids('leg_stretch.r', 'foot.r'))
    in_l_leg = np.isin(m.part, ids('leg_stretch.l', 'foot.l'))
    garm = m.role != gd.SKIN
    cand_l = garm & in_l_leg & (side == 0)
    if not cand_l.any():
        return m, side, arm_code, {}
    shoe_z_top = float(np.percentile(m.V[np.unique(m.F[shoe_r]), 2], 98))
    # Only measure the right hem height from pieces extending above the right lower leg (actual trousers/skirts),
    # never from small disconnected scraps left on foot.r / lower leg_stretch.r (african_ceremonial_23 human_male)
    lab0, _ = _role_pieces(m, gd)
    n0 = int(lab0.max()) + 1 if garm.any() else 0
    area0 = m.tri_area()
    tot0 = np.maximum(np.bincount(lab0[garm], area0[garm], n0), 1e-18)
    upper_piece = (np.bincount(lab0[garm & in_r_leg], area0[garm & in_r_leg], n0) / tot0) < JOIN_WHOLE
    r_upper_mask = garm & in_r_leg & (side == 0) & upper_piece[np.maximum(lab0, 0)]
    cuts = {}
    out_m = m
    out_side = side
    out_arm = arm_code
    for role in sorted(str(r) for r in np.unique(m.role[cand_l])):
        garm = out_m.role != gd.SKIN
        in_l_leg = np.isin(out_m.part, ids('leg_stretch.l', 'foot.l'))
        on_l_side = np.isin(out_m.part, ids('thigh_stretch.l', 'leg_stretch.l', 'foot.l'))
        th_r = np.isin(out_m.part, ids('thigh_stretch.r'))
        rm = garm & (out_m.role == role)
        l_low = rm & in_l_leg & (out_side == 0)
        if not l_low.any():
            continue
        z_l_min = float(out_m.V[np.unique(out_m.F[l_low]), 2].min())
        if z_l_min > shoe_z_top + LEFT_HEM_NEAR_SHOE_MM / 1000.0:
            continue
        r_low = rm & r_upper_mask
        if r_low.any():
            z_r_min = float(np.percentile(out_m.V[np.unique(out_m.F[r_low]), 2], 2))
        elif (rm & th_r).any():
            z_r_min = shoe_z_top
        else:
            continue
        z_cut = min(z_r_min, shoe_z_top + LEFT_HEM_MAX_ABOVE_SHOE_MM / 1000.0)
        if z_cut - z_l_min < LEFT_HEM_MIN_DROP_MM / 1000.0:
            continue
        sel = rm & on_l_side & (out_side == 0) & (out_m.V[out_m.F, 2].min(1) < z_cut - 1e-4)
        if not sel.any():
            continue
        if out_side is side:
            out_side = side.copy()
        if out_arm is arm_code and arm_code is not None:
            out_arm = arm_code.copy()
        out_m, parent, sv, cn = cut_at_plane(
            out_m, sel,
            np.array([0.0, 0.0, z_cut], float),
            np.array([0.0, 0.0, -1.0], float),
            LEFT_HEM_SNAP_MM / 1000.0, ELBOW_CUT_SNAP_FRAC, ELBOW_CUT_SNAP_MAX_MM / 1000.0,
        )
        out_side = out_side[parent]
        r_upper_mask = r_upper_mask[parent]
        sel = sel[parent]
        if out_arm is not None:
            out_arm = out_arm[parent]
        below = sel & (sv[out_m.F].sum(1) > 0)
        out_side[below] = 2
        if join == 'ankle' and 'leg_stretch.l' in pn:
            # `outfit_above_ankle` owns the shin down to the ankle ring: turn the trimmed left-shin overhang into skin
            # so `select_layer` bridges cleanly down to the left ankle ring instead of leaving an open gap above a sandal
            shin_below = below & (out_m.part == pn.index('leg_stretch.l'))
            if shin_below.any():
                out_m.role = out_m.role.copy()
                out_m.role[shin_below] = gd.SKIN
                out_side[shin_below] = -1
        cuts[role] = {'z_cut': round(z_cut, 4), 'z_l_min': round(z_l_min, 4), 'z_r_min': round(z_r_min, 4),
                      'dropped': int(below.sum()), 'faces_split': int(cn['faces_split'])}
    return out_m, out_side, out_arm, cuts


def shoe_evidence(m, body, gd):
    """What the labelled module shows on the RIGHT lower leg (areas of its faces, by the body part each face carries and its colour role; the
    labels are the ones the build reads: the approved LOD with the user's label edits). None when the body has no right lower leg (the gnome).
      foot_garment   share of the foot's surface that is garment
      foot_roles     {role: share of the foot's garment}
      shin           SHOE_SLICES slices from the ankle up to the knee: {'skin': share, 'roles': {role: share}} (None for an empty slice)
      thigh          the same for the band just above the knee (THIGH_BAND of the shin's length)
      shoe_height    95th-percentile height of the knee-join footwear (`join_garment(..., 'knee')`, all connected footwear pieces: shoe,
                     boot shaft, knee-high socks/puttees/cuffs, never trousers above the knee) along the ankle-to-knee axis (0 = ankle, 1 = knee)"""
    pn = body.part_names
    names = ('thigh_stretch.r', 'leg_stretch.r', 'foot.r')
    if not all(n in pn for n in names):
        return None
    th, lg, ft = (pn.index(n) for n in names)
    if min(int((body.part == i).sum()) for i in (th, lg, ft)) < 4:
        return None

    def vs(i):
        return set(body.F[body.part == i].ravel().tolist())
    knee, ankle = gd._joint(body, vs(th), vs(lg)), gd._joint(body, vs(lg), vs(ft))
    L = float(np.linalg.norm(knee - ankle))
    if L < 1e-6:
        return None
    area = m.tri_area()
    axis = (knee - ankle) / L
    t = (m.V[m.F].mean(1) - ankle) @ axis / L                          # 0 at the ankle, 1 at the knee
    garm = m.role != gd.SKIN

    def shares(sel):
        tot = float(area[sel].sum())
        if tot <= 0:
            return None
        roles = {str(r): round(float(area[sel & (m.role == r)].sum()) / tot, 3) for r in np.unique(m.role[sel & garm])}
        return {'skin': round(float(area[sel & ~garm].sum()) / tot, 3), 'roles': dict(sorted(roles.items(), key=lambda kv: (-kv[1], kv[0])))}
    foot = m.part == ft
    fa = float(area[foot].sum())
    fg = float(area[foot & garm].sum())
    shin = m.part == lg
    edges = np.linspace(0., 1., SHOE_SLICES + 1)
    tc = np.clip(t, 0., 1. - 1e-9)                                     # a shin face past either joint counts in the end slice
    side, jnotes = join_garment(m, body, gd, 'knee')
    shoe_f = side == 1
    if shoe_f.any():
        tv = (m.V[np.unique(m.F[shoe_f])] - ankle) @ axis / L
        shoe_height = round(float(np.percentile(tv, 95)), 3)
        shoe_max_height = round(float(tv.max()), 3)
        shoe_height_mm = round(shoe_height * L * 1000, 1)
        footwear_roles = sorted(str(r) for r in np.unique(m.role[shoe_f]))
    else:
        shoe_height = shoe_max_height = shoe_height_mm = 0.0
        footwear_roles = []
    return {'foot_garment': round(fg / fa, 3) if fa > 0 else 0.,
            'foot_roles': {str(r): round(float(area[foot & (m.role == r)].sum()) / max(fg, 1e-18), 3) for r in np.unique(m.role[foot & garm])},
            'shin': [shares(shin & (tc >= edges[i]) & (tc < edges[i + 1])) for i in range(SHOE_SLICES)],
            'thigh': shares((m.part == th) & (t < 1. + THIGH_BAND)),
            'shin_mm': round(L * 1000, 1),
            'shoe_height': shoe_height,
            'shoe_max_height': shoe_max_height,
            'shoe_height_mm': shoe_height_mm,
            'shoe_fused': bool(jnotes.get('divided')),
            'footwear_roles': footwear_roles}


def pick_shoes(ev):
    """The default shoe choice of an outfit unit from `shoe_evidence` (the user can change it in the Aligned tab): {'join': 'knee' | 'ankle',
    'barefoot': bool, 'reason': text (the UI's tooltip), 'shaft': share of the shin the footwear reaches from the ankle up}.
      * barefoot when the right foot carries (almost) no garment (FOOT_SHOD); the join is then the ankle;
      * when `shoe_height` is measured (from `join_garment(..., 'knee')`, covering the shoe plus any connected boot shaft / knee socks /
        puttees below the knee, never trousers running above it): knee when footwear reaches at least SHAFT_MIN of the shin above the ankle
        (unless it is fused with matching garment continuing above the knee, i.e. footed leggings / one-piece -> ankle), else ankle;
      * fallback without `shoe_height` (older evidence dicts / synthetic slice tests): slice-by-slice check of the foot's main colour.
    None when there is no evidence (no right lower leg)."""
    if not ev:
        return None
    pct = lambda x: f'{round(100 * x)} %'                             # noqa: E731
    if ev['foot_garment'] < FOOT_SHOD:
        return {'join': 'ankle', 'barefoot': True, 'shaft': 0.,
                'reason': f"barefoot: only {pct(ev['foot_garment'])} of the right foot is garment (less than {pct(FOOT_SHOD)})"}
    shoe = max(ev['foot_roles'], key=lambda r: (ev['foot_roles'][r], r))
    if ev.get('shoe_height') is not None:
        h = float(ev['shoe_height'])
        out = {'barefoot': False, 'shaft': round(max(0., h), 2), 'shoe_role': shoe, 'shoe_height': round(h, 3)}
        mm = ev.get('shoe_height_mm')
        mm_txt = f' ({round(mm)} mm above the ankle)' if mm is not None else ''
        if ev.get('shoe_fused'):
            thigh = ev.get('thigh')
            if thigh and thigh['roles'].get(shoe, 0.) >= SHAFT_SHARE:
                return out | {'join': 'ankle', 'reason': f"the shoe's colour ({shoe}) runs on above the knee (leggings or a one-piece, no boot top): cut at the ankle"}
        if h >= SHAFT_MIN:
            roles_txt = '/'.join(ev.get('footwear_roles') or [shoe])
            return out | {'join': 'knee', 'reason': f"tall footwear ({roles_txt}): reaches {pct(h)} of the way up the shin{mm_txt} (knee join needs {pct(SHAFT_MIN)})"}
        return out | {'join': 'ankle', 'reason': f"low shoe ({shoe}): ends {pct(max(0., h))} of the way up the shin{mm_txt} (knee join needs {pct(SHAFT_MIN)})"}
    n = 0
    for sl in ev['shin']:
        if not sl or sl['roles'].get(shoe, 0.) < SHAFT_SHARE:
            break
        n += 1
    shaft = n / max(len(ev['shin']), 1)
    out = {'barefoot': False, 'shaft': round(shaft, 2), 'shoe_role': shoe}

    def what(sl):                                                     # what a slice mostly is: 'skin' or its main colour
        if not sl:
            return 'nothing'
        top = max(sl['roles'], key=lambda r: (sl['roles'][r], r)) if sl['roles'] else None
        return 'skin' if top is None or sl['skin'] >= sl['roles'][top] else top
    if shaft < SHAFT_MIN:
        return out | {'join': 'ankle', 'reason': f"a shoe: its colour ({shoe}) ends {pct(shaft)} of the way up the shin (a boot needs {pct(SHAFT_MIN)})"}
    if n >= len(ev['shin']):
        thigh = ev.get('thigh')
        if thigh and thigh['roles'].get(shoe, 0.) >= SHAFT_SHARE:
            return out | {'join': 'ankle', 'reason': f"the shoe's colour ({shoe}) runs on above the knee (leggings or a one-piece, no boot top): cut at the ankle"}
        return out | {'join': 'knee', 'reason': f"a boot up to the knee: its colour ({shoe}) covers the whole shin, {what(thigh)} above the knee"}
    return out | {'join': 'knee', 'reason': f"a boot: its colour ({shoe}) rises {pct(shaft)} of the way up the shin, {what(ev['shin'][n])} above its top"}


# ----------------------------------------------------------------------------------------------- outfit hand joins (user 2026-12-03)
# The outfit's arm ends are layers of their own, like its shoes: every outfit layer (outfit / outfit_above_knee / outfit_above_ankle) of an
# unmirrored outfit unit ends at the game body's ELBOW rings (arm_stretch | forearm_stretch), and the generated arm ends (after the arm fit,
# geodiv.fit_outfit_arms) are two more optional slots per side, cut with the same layer code (whole faces, seam vertices moved onto the game
# body's rings, end caps where garment runs past a ring):
#   forearm_gen.r / .l   the generated forearm, between the elbow ring and the WRIST ring (forearm_stretch | hand)
#   hand_gen.r / .l      the generated hand, below the wrist ring
# The app composes one of (README "Outfit hand joins"):
#   Game hands, wrist   outfit + forearm_gen.r/.l + the bare hand.r/.l        (the default)
#   Game hands, elbow   outfit + the bare lower_arm.r/.l (the game forearm + hand)
#   own hands           outfit + forearm_gen.r/.l + hand_gen.r/.l             (the outfit's own fitted arm ends; the join does not matter)
# so every combination with the two shoe joins needs no other outfit layer. Each side is cut from its own side (an outfit's hands are bare
# skin on both sides: these four are never mirrored). Which garment goes with an arm end (`arm_garment`): whole colour pieces, as at the shoe joins; a
# piece with at least JOIN_WHOLE of its area on one side's forearm + hand goes with that side's pieces: with forearm_gen, or with hand_gen only when
# it is almost all on the hand (HAND_WHOLE; a cuff across the wrist stays with the forearm, decided for both sides together); any other piece
# (a bodice, a skirt) stays with the outfit; a SLEEVE (a piece mostly on one arm that crosses the elbow) is divided by the body part of each face
# (SLEEVE_SPLIT), and so is the sleeve of a robe / coat that is one piece with the body (BODY_SLEEVE_SPLIT): their forearm and hand faces go to
# forearm_gen, so that every outfit layer really ends at the elbow rings. A MIRRORED unit (Left / Right) keeps its own hand join (`hand_layers`,
# `join_hands`; README "Mirrored outfits"): the arm ends are not cut there and its outfit layers keep their hands as before.
# The arm ends of the OTHER side (user 2026-12-10, MIRRORED_ARM_ENDS): four more optional slots, each the reflection of the other side's arm end
# (the shoes' mirror step: gd.mirror_mesh across the game body's plane, then the same cut on the game rings), so the app can show both arms from
# the right or both from the left without a rebuild (its "Arm ends from" control): forearm_gen_fromr.l / hand_gen_fromr.l (the left ones made
# from the right arm) and forearm_gen_froml.r / hand_gen_froml.r (the right ones made from the left arm).
HAND_JOINS = True                # False: the outfit layers keep their arms and hands as before (no arm-end slots)
FOREARM_GEN = ('forearm_gen.r', 'forearm_gen.l')
HAND_GEN = ('hand_gen.r', 'hand_gen.l')
ARM_END_SLOTS = FOREARM_GEN + HAND_GEN
MIRRORED_ARM_ENDS = True         # False: no mirrored arm-end slots (the build is then what it was before 2026-12-10 plus the two rules below)
ARM_END_MIRRORED = {'forearm_gen_fromr.l': 'forearm_gen.r', 'hand_gen_fromr.l': 'hand_gen.r',      # mirrored slot -> the arm end it is the reflection of
                    'forearm_gen_froml.r': 'forearm_gen.l', 'hand_gen_froml.r': 'hand_gen.l'}
HAND_ELBOW_SKIN = 0.75           # the automatic join is the elbow when both generated forearms are at least this share bare skin (short sleeves:
                                 # the game forearm replaces a bare one whole), else the wrist
FOREARM_SLICES = 5               # the forearm is measured in this many slices from the elbow to the wrist
SLEEVE_SPLIT = True              # a sleeve (a colour piece mostly on one arm that crosses the elbow) is divided at the elbow by the body part
                                 # of each face instead of going whole to either side of JOIN_WHOLE (user report 2026-12-05: noble_outfit_01 orc_female, the
                                 # same full sleeve at 46 % / 50.3 % forearm + hand sent the right one whole to the outfit and the left one whole to forearm_gen)
SLEEVE_SPLIT_MIN = 0.10          # a sleeve has at least this share of its area on the upper arm AND on the forearm + hand
HAND_WHOLE = 0.8                 # an arm-end piece goes with hand_gen only when at least this share of its area is on the hand (a ring, a hand wrap);
                                 # anything that crosses the wrist line stays with the forearm (user report 2026-12-10: african_tribal_outfit_05 human_male,
                                 # the same cuff across both wrists, 47 % on the right hand / 53 % on the left: at the old limit of half the arm-end
                                 # share the left one went to hand_gen.l, which Game hands at the wrist hides, so the left cuff was missing)
ARM_PAIR_NEAR = 0.08             # x the body height: two arm-end pieces of one colour, one per side, are a left / right pair when each is the other's
                                 # nearest across the game body's plane and their centres are within this; a pair takes the MEAN hand share of the two,
                                 # so a symmetric design never ends up forearm_gen on one side and hand_gen on the other
BODY_SLEEVE_SPLIT = True         # a piece that is neither an arm-end piece nor a sleeve but covers a forearm (a robe / coat whose sleeves are one piece
                                 # with the body) is divided per face too: its forearm + hand faces of a side go to that side's forearm_gen (same report:
                                 # the robe's sleeves stayed in the outfit layers down to the wrist, so at the Elbow join the game forearm ran inside
                                 # them and poked through, and the outfit layers did not end at the elbow rings)
BODY_SLEEVE_MIN = 0.10           # ... when its area on that side's forearm + hand is at least this share of the module's whole forearm surface there
                                 # (a few stray faces labelled forearm - a skirt by a hanging hand - stay with the outfit, as before)
ELBOW_CUT = True                 # a divided sleeve (SLEEVE_SPLIT / BODY_SLEEVE_SPLIT) is cut on the PLANE of the game body's elbow ring (`elbow_cut`: the
                                 # faces that cross it are split there, in the module, before any layer is cut), so the outfit's sleeve and forearm_gen end
                                 # on the same straight border with the same vertices. False: divided per face by body part (a zigzag border), as before
ELBOW_CUT_SNAP_MM = 3.0          # a vertex of a divided sleeve this close to the plane is put on it instead of an edge being split next to it (no slivers)
ELBOW_CUT_SNAP_FRAC = 0.25       # ... and so is a vertex whose edge crosses the plane within this share of the edge's length from it (2026-12-10: on a
ELBOW_CUT_SNAP_MAX_MM = 10.0     # low-poly sleeve the 3 mm left crossings a few mm from a vertex: strips of sliver triangles along the cut and an uneven
                                 # border); it slides along that edge to the crossing, at most this far from the plane, and not if a face would turn over
ELBOW_SEAM = True                # ... and that border has ONE Amount move in every layer (`ElbowSeam`): the full `outfit` layer's own move of each border
                                 # vertex is imposed on the same vertex of outfit_above_knee / _ankle and forearm_gen (every layer has its own fill:
                                 # without this the border opened along the slider, up to 55 mm at Amount 100), and nothing may move the border at
                                 # Amount 0 (the ring snap's follow rows did, by up to 8.5 mm: `hold`). Not pinned: a sleeve inside the arm is still pushed out
ELBOW_SEAM_BLEND_MM = 60.0       # the correction of a border vertex fades out over this distance along the layer's garment
ELBOW_MIRROR_SNAP_MM = 40.0      # a MIRRORED forearm (forearm_gen_fromr.l / _froml.r) meets the OTHER arm's upper sleeve: each of its border vertices is
                                 # put on the nearest point of that sleeve's border line (both lie on the same elbow plane), by at most this far, and
                                 # takes the move of that point (interpolated along the border edge), so it stays on the line along the slider


def arm_parts(body, gd):
    """{'r': (forearm part ids, hand part ids), 'l': ...} of a body that has both arms with an upper arm, a forearm and a hand (faces of each), else {}."""
    out = {}
    for s in 'rl':
        ids = [gd.parts(body, f'{n}.{s}') for n in ('arm_stretch', 'forearm_stretch', 'hand')]
        if not all(ids):
            return {}
        out[s] = (ids[1], ids[2])
    return out


def _mirror_pairs(cen, role, right, left, x0, near):
    """[(p, q)]: piece p of `right` and piece q of `left` (index arrays into the pieces) of the same role whose centres `cen` are each other's
    nearest across the plane x = x0 and at most `near` apart there."""
    out = []
    if not len(right) or not len(left):
        return out
    R = cen[right] * [-1, 1, 1] + [2 * x0, 0, 0]
    D = np.linalg.norm(R[:, None] - cen[left][None], axis=2)
    D[role[right][:, None] != role[left][None]] = np.inf
    for i, p in enumerate(right):
        j = int(np.argmin(D[i]))
        if D[i, j] <= near and int(np.argmin(D[:, j])) == i:
            out.append((int(p), int(left[j])))
    return out


def arm_garment(m, body, gd, x0=None, detail=None):
    """Which garment of an outfit module goes with the generated arm ends: per face 0 = the outfit, 1 / 2 = forearm_gen.r / .l, 3 / 4 = hand_gen.r /
    .l, -1 = skin. By colour piece (`_role_pieces`) and the body part each face carries:
      * an ARM-END piece = at least JOIN_WHOLE of its area on one side's forearm + hand: it goes with that side's arm end, whole. With hand_gen only
        when at least HAND_WHOLE of the piece is on the hand, else with forearm_gen (a cuff across the wrist stays with the forearm). With `x0` (the
        game body's mirror plane) a piece and its twin on the other side (`_mirror_pairs`, ARM_PAIR_NEAR) are decided together from the MEAN of
        their two hand shares, so the two sides of a symmetric design never differ;
      * a SLEEVE (SLEEVE_SPLIT: at least JOIN_WHOLE on one side's arm = upper arm + forearm + hand, and at least SLEEVE_SPLIT_MIN on the upper arm
        and on the forearm + hand) is divided per face: forearm AND hand faces -> forearm_gen, the rest -> the outfit, so it is cut on the elbow
        ring whichever side of JOIN_WHOLE its share falls;
      * any other piece that covers a forearm (BODY_SLEEVE_SPLIT: its area on a side's forearm + hand is at least BODY_SLEEVE_MIN of the module's
        forearm surface there; a robe whose sleeves are one piece with the body) is divided the same way on that side;
      * everything else stays with the outfit, whole.
    Returns (code per face, notes). `detail` (a dict, optional) gets 'divided' = {'r', 'l': per face, the face belongs to a piece divided on that
    side (a sleeve or a body sleeve)}: what `elbow_cut` then cuts on the elbow planes."""
    A = arm_parts(body, gd)
    garm = m.role != gd.SKIN
    code = np.where(garm, 0, -1)
    notes = {'pieces': 0, 'forearm_gen.r': 0, 'forearm_gen.l': 0, 'hand_gen.r': 0, 'hand_gen.l': 0, 'sleeves_split': {'r': 0, 'l': 0},
             'body_sleeves_split': {'r': 0, 'l': 0}, 'hand_pairs': 0, 'arm_pieces': []}
    if detail is not None:
        detail['divided'] = {s: np.zeros(len(m.F), bool) for s in 'rl'}
    if not A or not garm.any():
        return code, notes
    lab, _pairs = _role_pieces(m, gd)
    n = int(lab.max()) + 1
    notes['pieces'] = n
    area = m.tri_area()
    tot = np.maximum(np.bincount(lab[garm], area[garm], n), 1e-18)
    pl = np.maximum(lab, 0)
    piece_role = np.full(n, '', m.role.dtype)
    piece_role[lab[garm]] = m.role[garm]                              # (one role per piece)

    def share(mask):
        return np.bincount(lab[garm & mask], area[garm & mask], n) / tot
    S = {}
    for s in 'rl':
        fore, hand = A[s]
        low_f = np.isin(m.part, fore + hand)
        low, on_hand = share(low_f), share(np.isin(m.part, hand))
        go = low >= JOIN_WHOLE
        sleeve = np.zeros(n, bool)
        if SLEEVE_SPLIT:
            on_up = share(np.isin(m.part, gd.parts(body, f'arm_stretch.{s}')))
            sleeve = (on_up + low >= JOIN_WHOLE) & (on_up >= SLEEVE_SPLIT_MIN) & (low >= SLEEVE_SPLIT_MIN)
            go &= ~sleeve
        S[s] = {'low_f': low_f, 'low': low, 'hand': on_hand.copy(), 'go': go, 'sleeve': sleeve, 'fore_area': float(area[np.isin(m.part, fore)].sum())}
    # the hand share of a left / right pair is the mean of the two (one decision for both sides)
    paired = np.zeros(n, bool)
    if x0 is not None:
        cen = np.stack([np.bincount(lab[garm], area[garm] * c, n) for c in m.V[m.F].mean(1)[garm].T], 1) / tot[:, None]
        for p, q in _mirror_pairs(cen, piece_role, np.flatnonzero(S['r']['go']), np.flatnonzero(S['l']['go']), float(x0), ARM_PAIR_NEAR * float(body.H)):
            S['r']['hand'][p] = S['l']['hand'][q] = (S['r']['hand'][p] + S['l']['hand'][q]) / 2
            paired[[p, q]] = True
            notes['hand_pairs'] += 1
    whole = S['r']['go'] | S['l']['go'] | S['r']['sleeve'] | S['l']['sleeve']
    for k, s in enumerate('rl'):
        d = S[s]
        code[garm & (code == 0) & d['sleeve'][pl] & d['low_f']] = 1 + k       # a sleeve below the elbow, its faces past the wrist too
        notes['sleeves_split'][s] = int(d['sleeve'].sum())
        to_hand = d['go'] & (d['hand'] >= HAND_WHOLE)
        code[garm & (code == 0) & d['go'][pl] & ~to_hand[pl]] = 1 + k
        code[garm & (code == 0) & to_hand[pl]] = 3 + k
        notes[FOREARM_GEN[k]] = int((d['go'] & ~to_hand).sum())
        notes[HAND_GEN[k]] = int(to_hand.sum())
        for p in np.flatnonzero(d['go']):
            notes['arm_pieces'].append({'side': s, 'role': str(piece_role[p]), 'cm2': round(float(tot[p]) * 1e4, 1), 'hand_share': round(float(d['hand'][p]), 3),
                                        'paired': bool(paired[p]), 'to': HAND_GEN[k] if to_hand[p] else FOREARM_GEN[k]})
        cover = np.zeros(n, bool)
        if BODY_SLEEVE_SPLIT:
            cover = ~whole & (d['low'] * tot >= BODY_SLEEVE_MIN * max(d['fore_area'], 1e-18))
            code[garm & (code == 0) & cover[pl] & d['low_f']] = 1 + k
            notes['body_sleeves_split'][s] = int(cover.sum())
        if detail is not None:
            detail['divided'][s] = garm & (d['sleeve'] | cover)[pl]
    notes['garment_cm2'] = {key: round(float(area[code == c].sum()) * 1e4, 1) for c, key in ((1, FOREARM_GEN[0]), (2, FOREARM_GEN[1]), (3, HAND_GEN[0]), (4, HAND_GEN[1]))}
    return code, notes


def elbow_planes(body, gd):
    """{'r': (centre, unit normal towards the hand), 'l': ...}: the plane of the game body's elbow ring (the arm_stretch | forearm_stretch border:
    the plane fitted to its vertices; the forearm's own axis through the joint when the ring is not a flat loop across the arm)."""
    def vs(ids):
        return set(body.F[np.isin(body.part, ids)].ravel().tolist())
    out = {}
    for s, (fore, hand) in arm_parts(body, gd).items():
        up = gd.parts(body, f'arm_stretch.{s}')
        c = gd._joint(body, vs(up), vs(fore))
        axis = gd._joint(body, vs(fore), vs(hand)) - c
        axis /= max(float(np.linalg.norm(axis)), 1e-12)
        n = axis
        ring = sorted(vs(up) & vs(fore))
        if len(ring) >= 3:
            c = body.V[ring].mean(0)
            fit = np.linalg.svd(body.V[ring] - c)[2][-1]
            if abs(float(fit @ axis)) > 0.5:
                n = fit * np.sign(fit @ axis)
        out[s] = (c, n)
    return out


def cut_at_plane(m, sel, c, n, snap, frac=0., max_snap=0.):
    """Split the faces `sel` of `m` on the plane through `c` with normal `n`, the way select_layer splits skin at a seam: a vertex of theirs within
    `snap` of the plane is put on it (and, with `frac`, a vertex whose edge crosses within that share of the edge from it, at most `max_snap` from
    the plane: it slides along the edge to the crossing), an edge of theirs that still crosses gets a new vertex there, and EVERY face on a split edge (a neighbour of
    another colour, skin) is split at the same vertex, so the mesh stays welded. Whole faces otherwise. Returns (Mesh, parent face per face, signed
    distance per vertex with exactly 0 on the plane, notes); a child face has its parent's role / part / prov."""
    from shell_slots import Mesh
    V, F = m.V.copy(), m.F
    sv = (V - c) @ n
    near = np.zeros(len(V), bool)
    near[np.unique(F[sel])] = True
    near &= np.abs(sv) < snap
    V[near] -= sv[near, None] * n[None]
    sv[near] = 0.
    slid = 0
    if frac > 0 and sel.any():                                        # the relative snap (ELBOW_CUT_SNAP_FRAC): nearest crossings first
        E = np.unique(np.sort(np.concatenate([F[sel][:, [0, 1]], F[sel][:, [1, 2]], F[sel][:, [2, 0]]]), axis=1), axis=0)
        E = E[sv[E[:, 0]] * sv[E[:, 1]] < 0]
        t = sv[E[:, 0]] / (sv[E[:, 0]] - sv[E[:, 1]])                # the crossing, from the edge's first end
        ln = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
        cand = [(tv * ll, int(v), int(o)) for (a, b), tt, ll in zip(E.tolist(), t.tolist(), ln.tolist()) for v, o, tv in ((a, b, tt), (b, a, 1 - tt))
                if tv < frac and abs(float(sv[v])) <= max_snap]         # (the shortest slide first: a vertex takes its most direct edge)
        if cand:
            order = np.argsort(F.ravel(), kind='stable')
            start = np.searchsorted(F.ravel()[order], np.arange(len(V) + 1))
            for _, v, o in sorted(cand):
                if sv[v] == 0 or sv[o] == 0 or sv[v] * sv[o] > 0:
                    continue
                X = V[v] + sv[v] / (sv[v] - sv[o]) * (V[o] - V[v])
                T = F[order[start[v]:start[v + 1]] // 3]
                n0 = np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])
                W = np.where((T == v)[..., None], X[None, None], V[T])
                n1 = np.cross(W[:, 1] - W[:, 0], W[:, 2] - W[:, 0])
                if ((n0 * n1).sum(1) <= 0.1 * (n0 * n0).sum(1)).any():    # a face at the vertex would turn over or lose nearly all its area
                    continue
                V[v] = X
                sv[v] = 0.
                slid += 1
    cross = {}
    new = []
    for f in np.flatnonzero(sel):
        for i in range(3):
            a, b = int(F[f, i]), int(F[f, (i + 1) % 3])
            if sv[a] * sv[b] < 0 and (min(a, b), max(a, b)) not in cross:
                t = sv[a] / (sv[a] - sv[b])
                cross[(min(a, b), max(a, b))] = len(V) + len(new)
                new.append(V[a] + t * (V[b] - V[a]))
    if not cross:
        out = Mesh(V, F, m.role, m.part, m.prov)
        out.__dict__.update({k: v for k, v in m.__dict__.items() if k not in out.__dict__})
        return out, np.arange(len(F)), sv, {'snapped': int(near.sum()), 'slid': slid, 'edges_split': 0, 'faces_split': 0}
    F2, parent = [], []
    split = 0
    for f, (a, b, c_) in enumerate(F.tolist()):
        t3 = [a, b, c_]
        X = [cross.get((min(t3[i], t3[(i + 1) % 3]), max(t3[i], t3[(i + 1) % 3]))) for i in range(3)]
        k = sum(x is not None for x in X)
        if not k:
            tris = [t3]
        else:
            split += 1
            if k == 1:
                i = next(i for i in range(3) if X[i] is not None)
                p, q, r = t3[i], t3[(i + 1) % 3], t3[(i + 2) % 3]
                tris = [(p, X[i], r), (X[i], q, r)]
            elif k == 2:
                i = next(i for i in range(3) if X[i] is None)         # the whole edge is (p, q); r is the corner between the two split edges
                p, q, r = t3[i], t3[(i + 1) % 3], t3[(i + 2) % 3]
                xq, xp = X[(i + 1) % 3], X[(i + 2) % 3]               # on (q, r) and on (r, p)
                tris = [(xq, r, xp), (p, q, xq), (p, xq, xp)]
            else:
                tris = [(a, X[0], X[2]), (X[0], b, X[1]), (X[2], X[1], c_), (X[0], X[1], X[2])]
        F2 += tris
        parent += [f] * len(tris)
    parent = np.array(parent, np.int64)
    out = Mesh(np.r_[V, np.array(new)], np.array(F2, np.int64), m.role[parent], m.part[parent], m.prov[parent])
    out.__dict__.update({k: v for k, v in m.__dict__.items() if k not in out.__dict__})   # (the loader's extras; per-face ones are not read after this)
    return out, parent, np.r_[sv, np.zeros(len(new))], {'snapped': int(near.sum()), 'slid': slid, 'edges_split': len(cross), 'faces_split': split}


def elbow_cut(m, code, divided, body, gd):
    """Divide the sleeves on the elbow PLANES (ELBOW_CUT; user 2026-12-10): per side, the garment faces of the divided pieces (`divided`, from
    `arm_garment`) that lie on that arm (body part: upper arm, forearm or hand of the side) are cut on the plane of the game body's elbow ring
    (`elbow_planes`, `cut_at_plane`) and go by the side of the plane they are on: beyond it -> forearm_gen.<s>, before it -> the outfit. So both
    end on one straight border with the same vertices, instead of the zigzag of the per-face body part labels (which also put the border where
    the labels happened to change, not at the ring). Returns (Mesh, code per face, borders, notes); borders = {s: {'V': vertex indices of the
    border, 'E': its edges as pairs of positions in V}}."""
    planes = elbow_planes(body, gd)
    garm = m.role != gd.SKIN
    borders, notes = {}, {}
    code = code.copy()
    divided = {s: np.asarray(divided[s], bool) for s in 'rl'}
    for k, s in enumerate('rl'):
        if s not in planes:
            continue
        c, n = planes[s]
        fore, hand = arm_parts(body, gd)[s]
        sel = divided[s] & garm & np.isin(m.part, gd.parts(body, f'arm_stretch.{s}') + fore + hand) & np.isin(code, (0, 1 + k))
        if not sel.any():
            continue
        m, parent, sv, cn = cut_at_plane(m, sel, c, n, ELBOW_CUT_SNAP_MM / 1000, ELBOW_CUT_SNAP_FRAC, ELBOW_CUT_SNAP_MAX_MM / 1000)
        code, sel, garm = code[parent], sel[parent], garm[parent]
        divided = {x: divided[x][parent] for x in 'rl'}
        beyond = sel & (sv[m.F].sum(1) > 0)
        code[sel] = np.where(beyond[sel], 1 + k, 0)

        def keys(mask):
            e = np.sort(np.concatenate([m.F[mask][:, [0, 1]], m.F[mask][:, [1, 2]], m.F[mask][:, [2, 0]]]), axis=1)
            return {(int(a), int(b)) for a, b in e}
        shared = sorted(keys(beyond) & keys(sel & ~beyond))
        bv = sorted({v for e in shared for v in e})
        at = {v: i for i, v in enumerate(bv)}
        borders[s] = {'V': np.array(bv, np.int64), 'E': np.array([(at[a], at[b]) for a, b in shared], np.int64).reshape(-1, 2)}
        notes[s] = cn | {'border_vertices': len(bv), 'border_edges': len(shared), 'forearm_cm2': round(float(m.tri_area()[beyond].sum()) * 1e4, 1),
                         'off_plane_mm': round(float(np.abs(sv[bv]).max()) * 1000, 3) if bv else 0.}
    for s in borders:
        borders[s]['P'] = m.V[borders[s].pop('V')].copy()
    return m, code, borders, notes


class ElbowSeam:
    """One Amount move for the border of the divided sleeves in every layer (ELBOW_SEAM; user 2026-12-10). `borders` = elbow_cut's ({s: {'P':
    the border vertices' positions in the module, 'E': border edges}}), `x0` the game body's mirror plane.
      * `hold(key)`: the positions the layer code must leave where they are at Amount 0 (build_layer `hold`);
      * `apply(key, lay, U1)`, right after a layer is built: the full `outfit` layer RECORDS its own move of every border vertex; the outfit
        layers above the shoe joins and forearm_gen.<s> then TAKE that move on the same vertices (found by position), the difference fading
        out over ELBOW_SEAM_BLEND_MM along the layer's garment. A mirrored forearm (ARM_END_MIRRORED) has the other arm's border vertices,
        reflected: each is put on the nearest point of the border line of the arm it is worn on (at most ELBOW_MIRROR_SNAP_MM; both borders
        lie on that arm's elbow plane when the game body is symmetric) and takes the move interpolated along that border edge, so it stays on
        the line at every Amount. The fold guard runs again; where it would change a border vertex the border keeps the shared move."""

    def __init__(self, borders, x0):
        self.borders, self.x0, self.D = borders, float(x0), {}

    def _plan(self, key):
        """(mode, [(side whose border the layer has, side it is worn on)])"""
        if key == 'outfit':
            return 'record', [(s, s) for s in self.borders]
        if key in ABOVE.values():
            return 'follow', [(s, s) for s in self.borders]
        if key in FOREARM_GEN:
            return 'follow', [(key[-1], key[-1])] if key[-1] in self.borders else []
        if key in ARM_END_MIRRORED and key.startswith('forearm_gen'):
            src = ARM_END_MIRRORED[key][-1]
            return 'mirror', [(src, key[-1])] if src in self.borders and key[-1] in self.borders else []
        return None, []

    def _P(self, src, worn):
        P = self.borders[src]['P']
        return P if src == worn else P * [-1, 1, 1] + [2 * self.x0, 0, 0]

    def hold(self, key):
        sides = self._plan(key)[1]
        return np.concatenate([self._P(a, b) for a, b in sides]) if sides else None

    def apply(self, key, lay, U1, gd):
        from scipy import sparse
        from scipy.sparse import csgraph
        from scipy.spatial import cKDTree
        mode, sides = self._plan(key)
        if not sides or U1 is None or not len(lay.V):
            return None
        tree = cKDTree(lay.V)
        notes = {'mode': mode, 'sides': {}}
        idx_all, dV_all, dD_all = [], [], []
        for src, worn in sides:
            P = self._P(src, worn)
            dist, idx = tree.query(P)
            found = dist < 1e-6
            nt = {'border_vertices': int(len(P)), 'found': int(found.sum())}
            notes['sides'][worn] = nt
            if mode == 'record':
                D = np.full((len(P), 3), np.nan)
                D[found] = U1[idx[found]] - lay.V[idx[found]]
                self.D[worn] = D
                nt['move_mm_max'] = round(float(np.linalg.norm(D[found], axis=1).max()) * 1000, 2) if found.any() else None
                nt['border'] = np.round(P[found], 6).tolist()         # (where the border is in this layer at Amount 0: for the check tools)
                continue
            ref = self.D.get(worn)
            if ref is None or not found.any():
                continue
            own = U1[idx] - lay.V[idx]
            if mode == 'follow':
                ok = found & np.isfinite(ref).all(1)
                dV, want = np.zeros((len(P), 3)), ref
            else:                                                     # mirror: onto the border line of the arm it is worn on
                Q, E = self.borders[worn]['P'], self.borders[worn]['E']
                E = E[np.isfinite(ref[E]).all(axis=(1, 2))] if len(E) else E
                if not len(E):
                    continue
                A, B = Q[E[:, 0]], Q[E[:, 1]]
                t = np.clip(((P[:, None] - A[None]) * (B - A)[None]).sum(2) / np.maximum(((B - A) ** 2).sum(1), 1e-18)[None], 0, 1)
                near = A[None] + t[..., None] * (B - A)[None]
                e = np.argmin(np.linalg.norm(near - P[:, None], axis=2), axis=1)
                te = t[np.arange(len(P)), e]
                dV = near[np.arange(len(P)), e] - P
                gap = np.linalg.norm(dV, axis=1)
                dV *= np.minimum(1., ELBOW_MIRROR_SNAP_MM / 1000 / np.maximum(gap, 1e-12))[:, None]
                want = (1 - te)[:, None] * ref[E[e, 0]] + te[:, None] * ref[E[e, 1]]
                ok = found
                nt.update({'to_line_mm_max': round(float(gap[ok].max()) * 1000, 2), 'to_line_mm_mean': round(float(gap[ok].mean()) * 1000, 2),
                           'left_mm_max': round(float(np.maximum(gap[ok] - ELBOW_MIRROR_SNAP_MM / 1000, 0).max()) * 1000, 2)})
            nt['correction_mm_max'] = round(float(np.linalg.norm((want - own)[ok], axis=1).max()) * 1000, 2) if ok.any() else None
            idx_all.append(idx[ok])
            dV_all.append(dV[ok])
            dD_all.append((want - own)[ok])
        if mode == 'record' or not idx_all or not sum(map(len, idx_all)):
            return notes
        idx, first = np.unique(np.concatenate(idx_all), return_index=True)
        dV, dD = np.concatenate(dV_all)[first], np.concatenate(dD_all)[first]
        nV = len(lay.V)
        # the correction fades out along the layer's garment; skin that does not move (rings, seam bands, caps) is never touched
        still = np.linalg.norm(U1 - lay.V, axis=1) <= 1e-9
        skin_v = np.zeros(nV, bool)
        skin_v[np.unique(lay.F[lay.role == gd.SKIN])] = True
        gar_v = np.zeros(nV, bool)
        gar_v[np.unique(lay.F[lay.role != gd.SKIN])] = True
        free = gar_v & ~(skin_v & still)
        free[idx] = True
        E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
        E = E[free[E].all(1)]
        wt = np.linalg.norm(lay.V[E[:, 0]] - lay.V[E[:, 1]], axis=1) + 1e-12
        G = sparse.coo_matrix((np.r_[wt, wt], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(nV, nV)).tocsr()
        R = ELBOW_SEAM_BLEND_MM / 1000
        d, _pred, source = csgraph.dijkstra(G, directed=False, indices=idx, min_only=True, return_predecessors=True, limit=R)
        hit = np.isfinite(d) & (source >= 0)
        x = np.clip(1 - d[hit] / R, 0, 1)
        w = (x * x * (3 - 2 * x))[:, None]
        at = np.full(nV, -1)
        at[idx] = np.arange(len(idx))
        j = at[source[hit]]
        lay.V[hit] += w * dV[j]
        U1[hit] += w * (dV[j] + dD[j])
        border = lay.V[idx].copy(), U1[idx].copy()
        guard = slider_fold_guard(lay, U1)                            # nothing may turn over along the slider; the border keeps the shared move
        changed = float(np.linalg.norm(U1[idx] - border[1], axis=1).max())
        U1[idx] = border[1]
        notes['border'] = np.round(lay.V[idx], 6).tolist()
        notes.update({'vertices_moved': int(hit.sum()), 'fold_guard': {k: guard[k] for k in ('faces_turning_over', 'left') if k in guard},
                      'guard_changed_border_mm': round(changed * 1000, 3)})
        return notes


def hand_evidence(m, body, gd):
    """What the module shows on each generated forearm (by the body part each face carries; the labels the build reads): per side the share of
    the forearm that is bare skin, FOREARM_SLICES slices from the elbow to the wrist ({skin, roles} as `shoe_evidence`), and the share of the
    hand that is garment. None when the body has no arms with hands."""
    A = arm_parts(body, gd)
    if not A:
        return None
    area = m.tri_area()
    garm = m.role != gd.SKIN
    out = {}

    def vs(ids):
        return set(body.F[np.isin(body.part, ids)].ravel().tolist())
    for s in 'rl':
        fore, hand = A[s]
        up = gd.parts(body, f'arm_stretch.{s}')
        elbow, wrist = gd._joint(body, vs(up), vs(fore)), gd._joint(body, vs(fore), vs(hand))
        L = float(np.linalg.norm(wrist - elbow))
        f = np.isin(m.part, fore)
        hf = np.isin(m.part, hand)
        fa, ha = float(area[f].sum()), float(area[hf].sum())
        t = np.clip((m.V[m.F].mean(1) - elbow) @ ((wrist - elbow) / max(L, 1e-9)) / max(L, 1e-9), 0., 1. - 1e-9)
        edges = np.linspace(0., 1., FOREARM_SLICES + 1)

        def shares(sel):
            tot = float(area[sel].sum())
            if tot <= 0:
                return None
            roles = {str(r): round(float(area[sel & (m.role == r)].sum()) / tot, 3) for r in np.unique(m.role[sel & garm])}
            return {'skin': round(float(area[sel & ~garm].sum()) / tot, 3), 'roles': dict(sorted(roles.items(), key=lambda kv: (-kv[1], kv[0])))}
        out[s] = {'forearm_skin': round(float(area[f & ~garm].sum()) / fa, 3) if fa > 0 else None,
                  'hand_garment': round(float(area[hf & garm].sum()) / ha, 3) if ha > 0 else None,
                  'forearm': [shares(f & (t >= edges[i]) & (t < edges[i + 1])) for i in range(FOREARM_SLICES)],
                  'forearm_mm': round(L * 1000, 1)}
    return out


def pick_hands(ev):
    """The default hand join of an outfit unit from `hand_evidence` (the user can change it in the Aligned tab): {'join': 'wrist' | 'elbow',
    'reason': text (the UI's tooltip)}. The elbow when BOTH generated forearms are at least HAND_ELBOW_SKIN bare skin (short sleeves: the game
    forearm then replaces a bare one whole); otherwise the wrist, so sleeves, cuffs and bands on the forearm stay with the outfit. None without
    evidence."""
    if not ev:
        return None
    pct = lambda x: f'{round(100 * x)} %'                             # noqa: E731
    skin = {s: ev[s]['forearm_skin'] for s in 'rl'}
    if any(v is None for v in skin.values()):
        return {'join': 'wrist', 'reason': 'a generated forearm has no labelled faces: joined at the wrist'}
    text = f"right {pct(skin['r'])}, left {pct(skin['l'])}"
    if min(skin.values()) >= HAND_ELBOW_SKIN:
        return {'join': 'elbow', 'reason': f'the forearms are bare skin ({text}; elbow from {pct(HAND_ELBOW_SKIN)}): the game forearms replace them from the elbow'}
    return {'join': 'wrist', 'reason': f'garment on the forearms (bare skin {text}; the elbow needs {pct(HAND_ELBOW_SKIN)} on both): joined at the wrist'}


def rig_heads(race, gd):
    """{bone name: head position} of the race's rig cache (the shoulder joints of the arm fit), or None without it."""
    rp = gd.bf.BASE_CACHE / f'{race}_rig.npz'
    if not rp.is_file():
        return None
    z = gd.load_npz(rp, {'bone_names': 'US', 'bone_head': 'f'})
    return {str(n): np.asarray(h, np.float64) for n, h in zip(z['bone_names'], z['bone_head'])}


YAW_FIX = True                # body armour and outfits (user 2026-12-06; README "Yaw fix"): a generated module the alignment turned about the vertical
YAW_FIX_MODULES = ('body_armor', 'outfit')   # axis (stage 1's similarity ICP, driven by a few bare patches) is turned back until it is as left-right
YAW_FIX_MIN_DEG = 2.0         # symmetric about the game body's sagittal plane as it can be; only a turn of at least this many degrees ...
YAW_FIX_MIN_GAIN = 0.15       # ... that lowers the mean mirror distance by at least this share of it ...
YAW_FIX_MAX_DEG = 15.0        # ... and at most this far (the search range) is applied
YAW_FIX_MIN_GARMENT = 0.05    # the estimate reads the GARMENT faces (role other than skin): the bare base parts of the module are aligned on the game body and
                              # already symmetric, so on the whole mesh they hide the garment's yaw (padded_06 gnome torso: whole mesh -3 degrees / 7 % gain,
                              # garment -8 / 34 %). With less garment than this share of the area the whole mesh is read
YAW_FIX_SAMPLES = 4000        # area-weighted surface samples of the module (fixed seed: the estimate is a pure function of the mesh)
YAW_FIX_UPPER = 0.30          # only the samples above this share of the module's height (the upper 70 %: the legs and feet are not the torso's yaw)
YAW_FIX_COARSE_DEG = 1.0      # the search: this step over +-YAW_FIX_MAX_DEG, then 0.1 degree over +-1 step; the plane's x offset (estimate only, never
YAW_FIX_REFINE_DEG = 0.1      # applied) over +-YAW_FIX_DX_MAX_M in YAW_FIX_DX_STEP_M steps
YAW_FIX_DX_MAX_M = 0.012
YAW_FIX_DX_STEP_M = 0.004


def _yaw_samples(m, skin):
    """(points, area centroid, upper mask, 'garment' | 'all') of the module's surface: YAW_FIX_SAMPLES area-weighted points on the triangles of the
    garment (role other than `skin`; every triangle when the garment is under YAW_FIX_MIN_GARMENT of the area), seed 0."""
    A = m.tri_area()
    if len(A) == 0 or not float(A.sum()) > 0:
        return None
    what = 'all'
    garment = A * (m.role != skin)
    if float(garment.sum()) >= YAW_FIX_MIN_GARMENT * float(A.sum()):
        A, what = garment, 'garment'
    rng = np.random.default_rng(0)
    fi = rng.choice(len(A), YAW_FIX_SAMPLES, p=A / A.sum())
    u, v = rng.random(YAW_FIX_SAMPLES), rng.random(YAW_FIX_SAMPLES)
    flip = u + v > 1
    u, v = np.where(flip, 1 - u, u), np.where(flip, 1 - v, v)
    a, b, c = (m.V[m.F[fi, k]] for k in range(3))
    P = a + u[:, None] * (b - a) + v[:, None] * (c - a)
    z = P[:, 2]
    upper = z > z.min() + YAW_FIX_UPPER * (z.max() - z.min())
    return P, P.mean(0), upper, what


def _yaw_rot(deg):
    cs, sn = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    return np.array([[cs, -sn, 0.], [sn, cs, 0.], [0., 0., 1.]])


def yaw_estimate(m, x0, skin):
    """The turn about the vertical axis (degrees, applied as V @ Rz.T about the vertical line through (x0, the module's mean y)) that makes the
    module's garment most left-right symmetric about the plane x = x0 (+ a free small offset, used for the estimate only): the mean distance from
    the reflected upper-70 % samples to the samples (`skin` = the role of bare base faces, not read). Returns {theta_deg, score_before_mm (no turn),
    score_after_mm (at theta_deg), dx_mm, samples, read, _pivot} or None for a mesh with no area."""
    from scipy.spatial import cKDTree
    got = _yaw_samples(m, skin)
    if got is None:
        return None
    P, cen, upper, what = got
    pivot = np.array([x0, cen[1], 0.])                                # (the mean y of the samples read)
    Q = P - pivot
    cache = {}

    def score(theta, dx):
        key = (round(theta, 4), round(dx, 6))
        if key not in cache:
            X = (Q @ _yaw_rot(theta).T)[upper]
            R = X * np.array([-1., 1., 1.])
            R[:, 0] += 2 * dx
            cache[key] = float(cKDTree(X).query(R)[0].mean())
        return cache[key]

    def better(best, cand):                                           # lower score; a tie goes to the smaller turn
        return cand if (cand[0], abs(cand[1])) < (best[0], abs(best[1])) else best

    n = int(round(YAW_FIX_DX_MAX_M / YAW_FIX_DX_STEP_M))
    dxs = [k * YAW_FIX_DX_STEP_M for k in range(-n, n + 1)]
    dx0 = min(dxs, key=lambda d: (score(0., d), abs(d)))              # the plane's offset without a turn (also the "before" score)
    s_before = score(0., dx0)
    cn = int(round(YAW_FIX_MAX_DEG / YAW_FIX_COARSE_DEG))
    best = (s_before, 0., dx0)
    for k in range(-cn, cn + 1):                                      # the turn, with the plane's offset refitted among its neighbours
        t = k * YAW_FIX_COARSE_DEG
        for d in (dx0 - YAW_FIX_DX_STEP_M, dx0, dx0 + YAW_FIX_DX_STEP_M):
            best = better(best, (score(t, d), t, d))
    _, t0, d0 = best
    rn = int(round(YAW_FIX_COARSE_DEG / YAW_FIX_REFINE_DEG))
    sub = YAW_FIX_DX_STEP_M / 4
    for k in range(-rn, rn + 1):
        t = t0 + k * YAW_FIX_REFINE_DEG
        if abs(t) > YAW_FIX_MAX_DEG + 1e-9:
            continue
        for d in (d0 - 2 * sub, d0 - sub, d0, d0 + sub, d0 + 2 * sub):
            best = better(best, (score(t, d), t, d))
    s_after, theta, dx = best
    return {'theta_deg': round(float(theta), 2), 'score_before_mm': round(s_before * 1000, 2), 'score_after_mm': round(s_after * 1000, 2),
            'dx_mm': round(float(dx) * 1000, 2), 'samples': int(upper.sum()), 'read': what, '_pivot': pivot}


def yaw_fix(m, body, race, gd, module):
    """Undo the yaw the alignment left on a body armour / outfit module (README "Yaw fix"); `m.V` (the whole module) is rotated in place about the
    vertical line through the game body's sagittal plane and the garment's mean y, only when the estimate (`yaw_estimate`) is at least YAW_FIX_MIN_DEG and lowers the
    symmetry score by YAW_FIX_MIN_GAIN. Returns the record {applied, theta_deg, score_before_mm, score_after_mm, reason, ...}; with `applied` false
    the mesh is untouched."""
    if not YAW_FIX or module not in YAW_FIX_MODULES:
        return {'applied': False, 'theta_deg': 0.0, 'score_before_mm': None, 'score_after_mm': None,
                'reason': 'off' if not YAW_FIX else f'not for {module} modules'}
    x0 = float(gd.fl.mirror_plane(race, body)[0])
    est = yaw_estimate(m, x0, gd.SKIN)
    if est is None:
        return {'applied': False, 'theta_deg': 0.0, 'score_before_mm': None, 'score_after_mm': None, 'reason': 'no surface'}
    pivot = est.pop('_pivot')
    theta, s0, s1 = est['theta_deg'], est['score_before_mm'], est['score_after_mm']
    gain = (s0 - s1) / s0 if s0 > 0 else 0.
    rec = {'applied': False, **est, 'gain': round(gain, 3), 'plane_x': round(x0, 5)}
    if abs(theta) < YAW_FIX_MIN_DEG:
        rec['reason'] = f'turn {theta} degrees is under {YAW_FIX_MIN_DEG}'
    elif gain < YAW_FIX_MIN_GAIN:
        rec['reason'] = f'symmetry gain {gain:.0%} is under {YAW_FIX_MIN_GAIN:.0%}'
    else:
        m.V = (m.V - pivot) @ _yaw_rot(theta).T + pivot
        rec.update(applied=True, reason=f'turned {theta} degrees about the vertical axis; symmetry {s0} -> {s1} mm')
    return rec


def prep(mod, body, race, gd, lod, module=None):
    """The aligned generated module at reduction level `lod` (white-anchor alignment as before) with its skin labels cleaned; no rim snapping onto the game body.
    With `module` 'body_armor' / 'outfit' (and YAW_FIX) the module is first turned back about the vertical axis if the alignment left it yawed
    (`yaw_fix`, record in info['yaw_fix']): before the position-based part and skin relabels below, so everything downstream sees the corrected mesh."""
    rig = gd.ab.Rig.from_npz(gd.bf.BASE_CACHE / f'{race}_rig.npz')
    m, info = gd.load_shell(mod, gd.bf.get_body(race), rig, lv=lod)
    slots(body, gd)                                                   # makes sure the body's own part fixes are done
    if module in YAW_FIX_MODULES:
        info['yaw_fix'] = yaw_fix(m, body, race, gd, module)
    for joint, n, ui, li in getattr(body, '_replanes', []):          # the module carries the base's part labels: same joint-plane fix
        sel = np.isin(m.part, [ui, li])
        m.part[sel] = np.where((m.V[m.F[sel]].mean(1) - joint) @ n > 0, li, ui)
        info.setdefault('limb_parts_replaned', 0)
        info['limb_parts_replaned'] += int(sel.sum())
    info['small_skin_relabelled'] = gd.relabel_small_skin(m)
    info['off_body_skin_relabelled'] = gd.relabel_off_body_skin(m, body)
    return m, info


def _module_slots(module):
    """The REQUIRED slots of a module kind (those the race's body has: `k in slots()`)."""
    return {'outfit': ['outfit', ABOVE['knee'], ABOVE['ankle']], 'body_armor': ['torso'],
            'right_gauntlet_boot': ['lower_arm.r', 'lower_arm.l', 'lower_leg.r', 'lower_leg.l']}.get(module, [])


HANDFIT = ('lower_arm_handfit.r', 'lower_arm_handfit.l')          # the hand-fitted gloves (geodiv.fit_glove_hand): an optional pair beside lower_arm.r/.l.
                                                                  # Deliberately not in `slots()` (every key there is a bare layer and a game-body slot)
FOOTFIT = ('lower_leg_footfit.r', 'lower_leg_footfit.l')          # the foot-fitted boots (geodiv.fit_boot_foot): an optional pair beside lower_leg.r/.l, only on a body with legs.
                                                                  # Not in `slots()` either


def _optional_slots(module):
    """Slots a module kind builds only when it has the garment for them: an outfit's shoes at both joins (a barefoot outfit has none); a gauntlet
    module's hand-fitted gloves (`HANDFIT`, only when the hand fit worked) and foot-fitted boots (`FOOTFIT`, only when the foot fit worked and the
    race has legs: `module_layers` drops that pair from its `optional` list on a body without them); an outfit's generated arm ends
    (`ARM_END_SLOTS`, each on its own: a long sleeve can leave a forearm with nothing of its own; only on a body with arms and hands, and not for
    a mirrored unit) and their reflections for the other side (`ARM_END_MIRRORED`, user 2026-12-10; the same conditions)."""
    if module == 'right_gauntlet_boot':
        return list(HANDFIT) + list(FOOTFIT)
    return [f'{BELOW[j]}.{s}' for j in JOINS for s in 'rl'] + list(ARM_END_SLOTS) + list(ARM_END_MIRRORED) if module == 'outfit' else []


def _boundary_edges(F):
    """Edges used by exactly one face (the open seams at the rings, plus anything left open)."""
    E = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    return int((np.unique(E, axis=0, return_counts=True)[1] == 1).sum())


# The INSIDE CURVE of a layer (user 2026-12-02, the app's automatic Amount and its worst-fit-first review order): how much of the layer's
# GARMENT surface (role != skin) lies inside the game body at each Amount t = 0, 0.05, ..., 1, with the positions exactly as the viewer shows
# them (base + t * the 'fill' delta). Measured on area-weighted surface samples (a fixed seed: the same mesh gives the same curve) with the
# game body's signed distance (bf.Body.measure, the body the layer was fitted to). A share is recorded for several depths, so the app's
# threshold depth (tools/preview/v2/auto_amount.py) can be retuned without a rebuild; the app's auto rule is applied there, not here.
INSIDE_STEPS = 21                                  # t = 0, 0.05, ..., 1.0
INSIDE_DEPTHS_MM = (0, 2, 5, 10, 15, 20, 30)       # a sample counts as inside at depth D when it is more than D mm inside the body
INSIDE_DEPTH_MM = 5                                # the depth of `curve` / `p90_mm` (the others are in `curves`)
INSIDE_SAMPLES = 1500                              # garment surface samples per layer


def inside_curve(lay, U1, body, gd, samples=INSIDE_SAMPLES, steps=INSIDE_STEPS, seed=0, weight=None):
    """{depth_mm, curve, curves, p90_mm, garment_cm2, samples} of one layer (or None without garment faces):
      curve     the share (0..1) of the garment surface more than INSIDE_DEPTH_MM inside the body at each of the `steps` Amounts
      curves    {str(depth): shares} for every INSIDE_DEPTHS_MM
      p90_mm    per Amount, the 90th percentile of how deep the garment that is inside (more than 0 mm) lies, in mm (0 when none is)
    U1 None (no morph) measures the base positions at every step. `weight` (per vertex, 0..1; the shoulder split, SHOULDER_SPLIT_RACES) weights
    the garment surface by it: samples are drawn by area x the face's mean weight and each counts with its own interpolated weight over that
    mean, so the shares are of the WEIGHTED garment (garment_cm2 = the weighted area; None when it is under 1 cm2). Without `weight` the code
    path (and its random draws) is exactly the unweighted one."""
    prov = getattr(lay, 'prov', None)
    garm = np.flatnonzero((lay.role != gd.SKIN) & ((np.asarray(prov) != 'lip') if prov is not None else True))    # (a lip's wall is inside the garment: not surface to clear the body)
    if not len(garm):
        return None
    V0 = np.asarray(lay.V, np.float64)
    V1 = V0 if U1 is None else np.asarray(U1, np.float64)
    T = lay.F[garm]
    area = np.linalg.norm(np.cross(V0[T[:, 1]] - V0[T[:, 0]], V0[T[:, 2]] - V0[T[:, 0]]), axis=1) / 2
    if weight is not None:
        Wv = np.clip(np.asarray(weight, np.float64), 0., 1.)
        wf = Wv[T].mean(1)
        area = area * wf
        if float(area.sum()) < 1e-4:                                  # under 1 cm2 of weighted garment: nothing to measure
            return None
    total = float(area.sum())
    if total <= 0:
        return None
    rng = np.random.default_rng(seed)
    pick = rng.choice(len(T), size=samples, p=area / total)
    r1, r2 = np.sqrt(rng.random(samples)), rng.random(samples)
    w = np.stack([1 - r1, r1 * (1 - r2), r1 * r2], 1)                  # uniform barycentric points
    S0 = np.einsum('kj,kjd->kd', w, V0[T[pick]])
    S1 = np.einsum('kj,kjd->kd', w, V1[T[pick]])
    ts = np.linspace(0., 1., steps)
    P = (S0[None] + ts[:, None, None] * (S1 - S0)[None]).reshape(-1, 3)
    d = body.measure(P)['d'].reshape(steps, samples) * 1000.0          # signed mm, negative inside
    depth = -d
    if weight is None:
        curves = {str(D): [round(float(x), 4) for x in (depth > D).mean(1)] for D in INSIDE_DEPTHS_MM}
    else:
        sw = (w * Wv[T[pick]]).sum(1) / np.maximum(wf[pick], 1e-12)  # importance weight: the sample's own weight over its face's mean
        sw = sw / max(float(sw.sum()), 1e-12)
        curves = {str(D): [round(float(x), 4) for x in ((depth > D) * sw[None]).sum(1)] for D in INSIDE_DEPTHS_MM}
    p90 = [round(float(np.percentile(row[row > 0], 90)), 1) if (row > 0).any() else 0.0 for row in depth]
    return {'depth_mm': INSIDE_DEPTH_MM, 'curve': curves[str(INSIDE_DEPTH_MM)], 'curves': curves, 'p90_mm': p90,
            'garment_cm2': round(total * 1e4, 1), 'samples': int(samples)}


# THE SHOULDER SPLIT (user 2026-12-03: "on the gnome the new expansion method expands the shoulders a lot more than I'd like ... a separate slider
# for the shoulders and neck region"). For the races in SHOULDER_SPLIT_RACES the final Amount displacement D of the slots in SHOULDER_SPLIT_SLOTS
# (base -> Amount 100, after every guard and the back-face pass: exactly what 'fill' held before) is written as TWO morph targets:
#   fill            = (1 - w) D     the app's Amount slider
#   fill_shoulders  = w D           the app's Shoulders slider (amount group 'shoulders')
# so Amount a, Shoulders b shows base + a (1 - w) D + b w D, and a = b is the single-target result (positions exactly; the normal deltas are split
# the same way per face, so the shading is the same too). w(v) in [0, 1] is the SHOULDER + NECK REGION weight, defined on the game body and
# carried to the layer through each vertex's closest body point (`shoulder_body_weights`, `shoulder_weights`):
#   torso parts (spine / root / neck / shoulder)  a smoothstep in height: 0 at the armpit - F/2, 1 at the armpit + F/2 and above (up to the head)
#                                                 (armpit = the lowest point of the border between an arm_stretch part and the torso)
#   arm_stretch.l / .r (the upper arm)            1 up to the shoulder joint (the rig's arm_stretch head), falling to 0 at F along the bone
#   head / neck parts                             1;   forearm, hand, legs, feet: 0
# with F = SHOULDER_FALLOFF_H x the body height (6.5 cm on the gnome, about half her upper arm), the per-face values averaged onto the body's
# vertices and smoothed there (SHOULDER_BODY_SMOOTH), interpolated at each layer vertex's closest body point and smoothed again over the layer's
# welded vertex graph (SHOULDER_LAYER_SMOOTH), so w has no seam on the garment. Fold safety (`shoulder_fold_guard`): Amount != Shoulders can
# turn a face over where w changes across it; every face is checked on a SHOULDER_FOLD_GRID x SHOULDER_FOLD_GRID grid of (a, b), and a face that
# turns (but not on the diagonal a = b: those the slider guard already owns) has its corners' w set to their mean, repeated; a face with one w
# moves along D only and cannot turn. Other races and slots: one target 'fill', byte for byte as before.
SHOULDER_SPLIT_RACES = ('gnome_female',)
SHOULDER_SPLIT_SLOTS = ('outfit', 'outfit_above_knee', 'outfit_above_ankle', 'torso')
SHOULDER_MORPH = 'fill_shoulders'
SHOULDER_FALLOFF_H = 0.05    # the region's soft edge, x the body height (gnome_female 1.30 m: 65 mm)
SHOULDER_BODY_SMOOTH = 4     # rounds of neighbour averaging of the weight on the game body's vertex graph
SHOULDER_LAYER_SMOOTH = 10   # ... and on the layer's welded vertex graph
SHOULDER_FOLD_GRID = 5       # (a, b) in {0, .25, .5, .75, 1}^2 for the fold check
SHOULDER_FOLD_ROUNDS = 40
_TORSO_STEMS = ('root', 'spine', 'neck', 'shoulder')


def _smoothstep(x):
    x = np.clip(x, 0., 1.)
    return x * x * (3 - 2 * x)


def _vertex_neighbour_mean(F, vals, n, rounds, keep=0.5):
    """`rounds` rounds of v <- keep v + (1 - keep) mean(neighbours) on the vertex graph of faces F (n vertices; a vertex with no edge keeps its value)."""
    if rounds <= 0 or not len(F):
        return vals
    from scipy import sparse
    E = np.unique(np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    A = sparse.coo_matrix((np.ones(2 * len(E)), (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    deg = np.asarray(A.sum(1)).ravel()
    has = deg > 0
    x = np.asarray(vals, np.float64).copy()
    for _ in range(rounds):
        m = A @ x
        x = np.where(has, keep * x + (1 - keep) * m / np.maximum(deg, 1), x)
    return x


def shoulder_body_weights(body, gd):
    """(w per vertex of the measuring game body `body`, notes): the shoulder + neck region weight on the body (see SHOULDER_SPLIT_RACES).
    Cached on the body (per part labelling)."""
    stamp = hash(body.part.tobytes())
    cached = getattr(body, '_shoulder_w', None)
    if cached is not None and cached[0] == stamp:
        return cached[1], cached[2]
    pn = body.part_names
    V, F, part = body.V, body.F, body.part
    H = float(body.H)
    fall = SHOULDER_FALLOFF_H * H
    stem = [n.split('.')[0] for n in pn]
    arm_ids = [i for i, n in enumerate(pn) if n.startswith('arm_stretch.')]
    one_ids = [i for i, s in enumerate(stem) if s in ('head', 'neck')]
    torso_ids = [i for i, s in enumerate(stem) if s.startswith(_TORSO_STEMS) and i not in one_ids]
    vparts = {}
    for i in set(arm_ids) | set(torso_ids):
        vparts[i] = set(np.unique(F[part == i]).tolist())
    border = [v for a in arm_ids for t in torso_ids for v in (vparts.get(a, set()) & vparts.get(t, set()))]
    rig = {}
    rp = gd.bf.BASE_CACHE / f"{getattr(body, '_race', '')}_rig.npz"
    if rp.is_file():
        z = gd.load_npz(rp, {'bone_names': 'US', 'bone_head': 'f', 'bone_tail': 'f'})
        bn = [str(x) for x in z['bone_names']]
        for i in arm_ids:
            if pn[i] in bn:
                k = bn.index(pn[i])
                rig[i] = (np.asarray(z['bone_head'][k], np.float64), np.asarray(z['bone_tail'][k], np.float64))
    if border:
        armpit = float(V[border, 2].min())
        armpit_from = 'arm|torso border'
    elif rig:
        armpit = float(np.mean([h[2] for h, _ in rig.values()])) - fall
        armpit_from = 'rig arm_stretch head - falloff'
    else:
        armpit = float(V[:, 2].min() + 0.6 * H)
        armpit_from = 'fallback 0.6 x height'
    C = V[F].mean(1)
    wf = np.zeros(len(F))
    for i in torso_ids:
        f = part == i
        wf[f] = _smoothstep((C[f, 2] - (armpit - fall / 2)) / fall)
    for i in one_ids:
        wf[part == i] = 1.
    arm_from = {}
    for i in arm_ids:
        f = part == i
        if not f.any():
            continue
        if i in rig:
            h0, t0 = rig[i]
            arm_from[pn[i]] = 'rig'
        else:                                                         # no rig: the border's centre and the part's centroid
            bv = sorted(vparts[i] & set().union(*[vparts.get(t, set()) for t in torso_ids]))
            h0 = V[bv].mean(0) if bv else C[f].mean(0)
            t0 = C[f].mean(0)
            arm_from[pn[i]] = 'geometry'
        ax = (t0 - h0) / max(np.linalg.norm(t0 - h0), 1e-9)
        s = (C[f] - h0) @ ax
        wf[f] = 1. - _smoothstep(s / fall)
    acc = np.zeros(len(V))
    cnt = np.zeros(len(V))
    for k in range(3):
        np.add.at(acc, F[:, k], wf)
        np.add.at(cnt, F[:, k], 1)
    wv = np.where(cnt > 0, acc / np.maximum(cnt, 1), 0.)
    wv = np.clip(_vertex_neighbour_mean(F, wv, len(V), SHOULDER_BODY_SMOOTH), 0., 1.)
    notes = {'armpit_z_mm': round(armpit * 1000, 1), 'armpit_from': armpit_from, 'falloff_mm': round(fall * 1000, 1), 'arm_axis_from': arm_from,
             'torso_parts': [pn[i] for i in torso_ids], 'arm_parts': [pn[i] for i in arm_ids], 'full_parts': [pn[i] for i in one_ids]}
    body._shoulder_w = (stamp, wv, notes)
    return wv, notes


def shoulder_weights(lay, body, gd):
    """(w per vertex of the layer, notes): the body's region weight at each vertex's closest body point, smoothed over the layer's welded vertex graph."""
    wv, notes = shoulder_body_weights(body, gd)
    _, tri, bary = body.closest(lay.V)
    w = (bary * wv[body.F[tri]]).sum(1)
    _, inv = np.unique(np.round(np.asarray(lay.V, np.float64), 6), axis=0, return_inverse=True)   # weld at 1 micrometre (seams, caps)
    inv = inv.ravel()
    G = inv[lay.F]
    nw = int(inv.max()) + 1
    acc = np.zeros(nw)
    cnt = np.zeros(nw)
    np.add.at(acc, inv, w)
    np.add.at(cnt, inv, 1)
    ww = _vertex_neighbour_mean(G, acc / np.maximum(cnt, 1), nw, SHOULDER_LAYER_SMOOTH)
    return np.clip(ww[inv], 0., 1.), dict(notes)


def _split_turned(V, F, D, w, grid=SHOULDER_FOLD_GRID):
    """Faces of (V, F) that turn over (area along the original normal at most 0.1 % of the start) at some (a, b) of the grid with a != b,
    positions V + (a (1 - w) + b w) D, and do not on the diagonal a = b."""
    e1, e2 = V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]
    n0 = np.cross(e1, e2)
    a0 = (n0 * n0).sum(1)
    live = a0 > 1e-16
    g = np.linspace(0., 1., grid)
    worst = np.full(len(F), np.inf)
    diag = np.full(len(F), np.inf)
    for a in g:
        for b in g:
            s = a * (1 - w) + b * w
            X = V + s[:, None] * D
            val = (n0 * np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])).sum(1)
            if a == b:
                diag = np.minimum(diag, val)
            else:
                worst = np.minimum(worst, val)
    return live & (worst <= 1e-3 * a0) & ~(diag <= 1e-3 * a0), live & (diag <= 1e-3 * a0)


def shoulder_fold_guard(lay, D, w, rounds=SHOULDER_FOLD_ROUNDS):
    """In place on w: faces that turn over for some Amount != Shoulders (`_split_turned`) get their corners' w set to the mean over those faces,
    repeated up to `rounds`. Returns {faces_turning (first), extremes {'a1_b0', 'a0_b1'} (before), left, left_extremes, on_diagonal, rounds}."""
    V, F = np.asarray(lay.V, np.float64), lay.F

    def extremes():
        out = {}
        for tag, (a, b) in (('a1_b0', (1., 0.)), ('a0_b1', (0., 1.))):
            out[tag] = int(_split_turned_at(V, F, D, w, a, b).sum())
        return out
    before = extremes()
    bad, diag = _split_turned(V, F, D, w)
    first, it = int(bad.sum()), 0
    for it in range(rounds):
        if not bad.any():
            break
        fb = np.flatnonzero(bad)
        mean = w[F[fb]].mean(1)
        acc = np.zeros(len(w))
        cnt = np.zeros(len(w))
        for k in range(3):
            np.add.at(acc, F[fb, k], mean)
            np.add.at(cnt, F[fb, k], 1)
        v = cnt > 0
        w[v] = acc[v] / cnt[v]
        bad, _ = _split_turned(V, F, D, w)
    return {'faces_turning': first, 'extremes_before': before, 'left': int(bad.sum()), 'left_extremes': extremes(),
            'on_diagonal': int(diag.sum()), 'rounds': it}


def _split_turned_at(V, F, D, w, a, b):
    """Faces turned over at exactly (a, b) that are not turned at a = b = a or b (the single-slider positions): the fold count of one combination."""
    e1, e2 = V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]
    n0 = np.cross(e1, e2)
    a0 = (n0 * n0).sum(1)
    live = a0 > 1e-16

    def val(s):
        X = V + s[:, None] * D
        return (n0 * np.cross(X[F[:, 1]] - X[F[:, 0]], X[F[:, 2]] - X[F[:, 0]])).sum(1)
    turned = val(a * (1 - w) + b * w) <= 1e-3 * a0
    plain = (val(np.full(len(w), a)) <= 1e-3 * a0) | (val(np.full(len(w), b)) <= 1e-3 * a0)
    return live & turned & ~plain


def shoulder_split(lay, U1, body, gd):
    """(w per vertex, notes) of a finished layer (before the back-face pass): the region weight (`shoulder_weights`), fold-guarded for any mix of
    the two sliders (`shoulder_fold_guard`), and its stats (the slot notes `shoulders`, build.json metrics.shoulders[slot])."""
    t0 = time.monotonic()
    w, notes = shoulder_weights(lay, body, gd)
    D = np.asarray(U1, np.float64) - np.asarray(lay.V, np.float64)
    notes['folds'] = shoulder_fold_guard(lay, D, w)
    garm = lay.role != gd.SKIN
    T = lay.F[garm]
    area = np.linalg.norm(np.cross(lay.V[T[:, 1]] - lay.V[T[:, 0]], lay.V[T[:, 2]] - lay.V[T[:, 0]]), axis=1) / 2
    E = np.unique(np.sort(np.concatenate([lay.F[:, [0, 1]], lay.F[:, [1, 2]], lay.F[:, [2, 0]]]), axis=1), axis=0)
    L = np.linalg.norm(lay.V[E[:, 0]] - lay.V[E[:, 1]], axis=1)
    grad = np.abs(w[E[:, 0]] - w[E[:, 1]]) / np.maximum(L, 1e-3)      # per metre (edges under 1 mm count as 1 mm)
    moved = np.linalg.norm(D, axis=1)
    notes.update({'target': SHOULDER_MORPH, 'w_min': round(float(w.min()), 4), 'w_max': round(float(w.max()), 4),
                  'w_mean': round(float(w.mean()), 4),
                  'garment_share': round(float((area * w[T].mean(1)).sum() / max(area.sum(), 1e-12)), 4) if len(T) else 0.0,
                  'vertices_full': int((w > 0.99).sum()), 'vertices_none': int((w < 0.01).sum()), 'vertices': int(len(w)),
                  'max_step_per_cm': round(float(grad.max()) / 100, 4) if len(grad) else 0.0,
                  'move_mm': {'region_max': round(float((moved * w).max()) * 1000, 1), 'rest_max': round(float((moved * (1 - w)).max()) * 1000, 1)},
                  'seconds': round(time.monotonic() - t0, 2)})
    return w, notes


UNDER_SUFFIX = '_under'     # the under-limb of a 'garment' piece: the slot file <slot>_under.glb / .json (`under_limb`)
_PACK_MEMO = [None]         # a stitch pack's memo ({key: result}; None outside a pack: every call is made): the Amount fill and the inside curve
                            # of a layer are the same for two methods that leave the same mesh (a piece with no generated skin: strip = socket
                            # = garment up to the lips), and are most of a piece's build time


def _memo(name, fn, lay, more, *args):
    """fn(*args), or within a stitch pack its remembered result for exactly this layer (positions, faces, roles, parts, provenance) and `more`
    (the other inputs that differ between calls); a deep copy each time, so no caller shares arrays or notes with another."""
    memo = _PACK_MEMO[0]
    if memo is None:
        return fn(*args)
    import copy
    import hashlib
    h = hashlib.sha1(name.encode())

    def feed(x):
        if isinstance(x, (list, tuple)):
            h.update(b'[%d' % len(x))
            for y in x:
                feed(y)
        elif x is None:
            h.update(b'none')
        else:
            a = np.ascontiguousarray(x)
            h.update(str((a.dtype, a.shape)).encode())
            h.update(a.tobytes())
    feed([lay.V, lay.F, lay.role, lay.part, lay.prov, more])
    key = h.hexdigest()
    if key not in memo:
        memo[key] = fn(*args)
        memo.setdefault('_made', []).append(name)
    else:
        memo.setdefault('_reused', []).append(name)
    return copy.deepcopy(memo[key])


PACK_SEP = '__'             # a stitch PACK's files: <slot>__<method>.glb / .json (and <slot>__garment_under), `module_layers(stitch=(...))`


def _drop_slot_files(*keys):
    """Remove the files of slots that are not part of the build after all (a pair dropped as a whole), with their under-limbs."""
    for k in keys:
        for stem in (k, f'{k}{UNDER_SUFFIX}'):
            for f in (f'{stem}.glb', f'{stem}.json', f'scenes/{stem}__a0.npz', f'scenes/{stem}__a100.npz'):
                (Path(OUT_DIR) / f).unlink(missing_ok=True)


def _slot_metrics(lay, notes):
    gf = notes['slider_fold_guard'].get('wall_crossings_left')
    return {'faces': int(len(lay.F)), 'warnings': list(notes['amount'].get('warnings', [])),
            'wall_crossings_left': [int(x) for x in gf] if gf is not None else None,
            'boundary_edges': _boundary_edges(lay.F[lay.prov != 'backing']), 'ring_vertices': notes['ring_vertices'],   # (the backing faces' own edges not counted)
            'ring_vertices_expected': notes['ring_vertices_expected'],
            'ring_original_merged': notes['ring_original_merged'], 'ring_line_vertices': notes['ring_line_vertices'],
            'inside': notes.get('inside'), 'backfaces': notes.get('backfaces'),
            **({'stitch': notes['stitch']} if notes.get('stitch') else {}),
            **({'under': notes['under']} if notes.get('under') else {}),
            **({'inside_shoulders': notes.get('inside_shoulders'), 'shoulders': notes['shoulders']} if notes.get('shoulders') else {}),
            **{k: notes[k] for k in ('glove_size', 'hand_shape', 'boot_top', 'boot_top_fit', 'knee_cop', 'shoe_fit', 'shoe_height', 'toe_point', 'sole_level', 'shoe_pitch') if isinstance(notes.get(k), dict)}}


def bare_layers(race, out_dir):
    """The game body's own faces of every slot of `race` (head, torso, lower_arm.r/l, lower_leg.r/l, and foot.r/l: the Barefoot option of an
    outfit's ankle join) as layers in `out_dir`. Returns a result dict."""
    import geodiv as gd
    global OUT_DIR
    OUT_DIR = Path(out_dir)
    t0 = time.monotonic()
    body = get_body(race, gd)
    S = slots(body, gd)
    res = {'race': race, 'set': 'bare', 'module': 'bare', 'slots': {}, 'skipped': {}, 'expected': [k for k in S if not k.startswith('outfit')], 'load': {}}
    for k, ids in S.items():
        if k.startswith('outfit'):                                    # outfit, outfit_above_knee / _ankle: slots of a module, not of the body
            continue
        ob = out_body(body, gd)
        g = gd.game_faces(ob, ids)
        cn = []
        if RING_CAPS:
            g, _, cn = add_caps(g, None, rings_of(ob, ids, gd), gd)
        elif NECK_CAP and k in ('head', 'torso'):
            g, _, cn = add_caps(g, None, neck_rings(ob, rings_of(ob, ids, gd), gd, head_slot=k == 'head'), gd)
        write_layer(race, k, 'bare', g, None, {'kind': 'bare', 'parts': [body.part_names[i] for i in ids], 'neck_caps': cn}, gd)
        res['slots'][k] = {'faces': int(len(g.F)), 'warnings': [], 'wall_crossings_left': None, 'boundary_edges': _boundary_edges(g.F)}
    res['seconds'] = round(time.monotonic() - t0, 1)
    return res


def mirror_module(m, body, race, gd, choice):
    """The mirrored outfit of the loaded module `m` (the Mirror control of the 3D tab, user 2026-11-29; outfit_mirror.py has the rules):
    `choice` = {'side': 'left' | 'right', 'snap': % of the model's height}. The chosen half plus its reflection across the game body's plane
    (its hands are the chosen half's own: module_layers replaces them, `hand_layers`). Returns (Mesh, notes); `m` itself is not changed (the
    shoes and the hands are still cut from it)."""
    import outfit_mirror
    x0, sign = gd.fl.mirror_plane(race, body)[:2]
    r = outfit_mirror.mirror_arrays(m.pre, m.V, m.F, m.role, m.part, m.prov, list(body.part_names), side=choice['side'], plane_u=m.pre_plane, x0=x0,
                                    left_sign=sign, snap_u=choice['snap'] / 100. * m.pre_height)
    return gd.Mesh(r['V'], r['F'], r['role'], r['part'], r['prov']), r['notes'] | {'snap_pct': choice['snap']}


HANDS = ('hand.r', 'hand.l')     # the hands of a MIRRORED outfit with Left + the Wrist join (user 2026-11-29): pieces of their own at the game body's wrist
                                 # rings, like the shoes at the ankle rings, but welded into the outfit layers (not slots: nothing swaps a hand, so
                                 # Aligned, Mix, ready.json and the export keep reading one outfit layer). An unmirrored outfit keeps its hands as part
                                 # of the outfit, as before. With the Elbow join the pieces are the forearm + hand (`gd.lower_arm`, the gloves' slot)
HAND_REACH_MM = 60.0             # a right hand whose skin does not reach the wrist ring all round (a wristband or a cuff covers the right wrist:
                                 # the skin starts 20 to 35 mm past the ring) is cut again with skin up to this far inside the hand counting as on
                                 # the seam, so its edge is moved onto the ring. Otherwise, with Left, a bare left forearm ended at the ring and
                                 # the hand began past the band that is not there: a gap (scratch build pongo keeper human_male, user 2026-11-29).
                                 # Only used for an outfit layer whose own skin is joined all round that ring (join_hands): under the band itself
                                 # (Right) the hand stays as generated, the stretched skin showed through the band


def hand_slots(body, gd, join='wrist'):
    """{'hand.r': [part index], 'hand.l': [...]} (join 'wrist'; 'elbow': {'lower_arm.r': forearm + hand, 'lower_arm.l': ...}) of a body that has
    both pieces as parts, else {}. Deliberately not in `slots()`: every key there is a bare layer and a slot of the build contract."""
    H = {f'lower_arm.{s}': gd.lower_arm(body, s) for s in 'rl'} if join == 'elbow' else {k: gd.parts(body, k) for k in HANDS}
    return H if all(H.values()) else {}


def hand_layers(m, ml, body, gd, join='wrist'):
    """The two hands of a mirrored outfit (user 2026-11-29: "the left hand is stitched weirdly" - the reflected right hand was grafted onto
    the other arm at a wrist plane of the model, and generated arms are not symmetric): the RIGHT hand of the unmirrored module `m` cut at the
    game body's wrist ring and its ring vertices moved onto the ring, exactly like a shoe at the ankle ring (whole faces, body strip, end caps
    where garment crosses the seam), and the same of `ml` (= gd.mirror_mesh(m): the left hand is the reflection of the right one). A hand is
    usually bare skin: `skin_only`. Returns [{'slot', 'lay', 'U1', 'notes', 'rings'}] (right, left; + 'reach' = the same three of the
    HAND_REACH_MM cut when the plain one does not join the ring all round and that one joins more), or None when the body has no hand parts
    or the module has nothing in the right hand's slot (the caller then keeps the chosen half's own hands). `join` 'elbow': the same with the
    right forearm + hand cut at the elbow ring (the slot is `gd.lower_arm`)."""
    H = hand_slots(body, gd, join)
    if not H:
        return None
    ob = out_body(body, gd)
    out = []
    for key, mm in zip(H, (m, ml)):
        lay, U1, notes = build_layer(mm, H[key], body, gd, None, skin_only=True)
        if lay is None:
            return None
        reach = None
        joined = lambda nt: sum(int(nk['ring_edges_joined'].split('/')[0]) for nk in nt['seams']['rings'])   # noqa: E731
        if notes['seams']['rings'] and not all(_full(nk['ring_edges_joined']) for nk in notes['seams']['rings']):
            lay2, U2, notes2 = build_layer(mm, H[key], body, gd, None, skin_only=True, reach_mm=HAND_REACH_MM)
            if lay2 is not None and joined(notes2) > joined(notes):
                notes2['reach_mm'] = HAND_REACH_MM
                notes2['ring_joined_without_reach'] = [nk['ring_edges_joined'] for nk in notes['seams']['rings']]
                reach = {'lay': lay2, 'U1': U2, 'notes': notes2}
        out.append({'slot': key, 'lay': lay, 'U1': U1, 'notes': notes, 'rings': rings_of(ob, H[key], gd)} | ({'reach': reach} if reach else {}))
    return out


def join_hands(lay, U1, hands, gd):
    """Weld the hand layers (`hand_layers`) into the outfit layer `lay` (built on the slot WITHOUT the hand parts, so it ends at the same wrist
    rings): the hands' vertices on a wrist ring become the outfit's vertices there (the ring's own positions on both sides: nothing moves).
    Where BOTH sides are joined all round the ring, their two ring caps (the closed stumps every layer gets at a full seam) are taken out: the
    skin then runs through the wrist as one surface, every ring edge with exactly two faces. Where one side is not (garment over the wrist: a
    long sleeve), both keep their caps / end caps, as two layers worn together would. The Amount morph is kept (ring vertices never move).
    Returns (Mesh, U1, notes per hand)."""
    from shell_slots import Mesh
    keys = lambda P: [tuple(x) for x in np.round(np.asarray(P) * 1e7).astype(np.int64)]   # noqa: E731  (positions as the layer code compares them)
    q = {}
    for i, k in enumerate(keys(lay.V)):
        q.setdefault(k, i)
    V, U, F, role, part, prov = [lay.V], [U1], [lay.F], [lay.role], [lay.part], [lay.prov]
    owner = [np.zeros(len(lay.F), np.int64)]
    base = len(lay.V)
    notes = []
    lay_keys = keys(lay.V)
    for n, h in enumerate(hands, 1):
        ring = {k for R in h['rings'] for k in keys(R['P'])}
        if 'reach' in h:                                              # the hand's skin starts short of the ring (HAND_REACH_MM): the cut that was
            on = np.array([k in ring for k in lay_keys], bool)        # moved onto it, where this outfit layer's own skin ends on the ring all round
            if int(((lay.prov == 'cap') & (on[lay.F].sum(1) == 2)).sum()) == len(ring):
                h = h | h['reach']
        hl = h['lay']
        remap = base + np.arange(len(hl.V))
        welded = 0
        for i, k in enumerate(keys(hl.V)):
            if k in ring and k in q:
                remap[i] = q[k]
                welded += 1
        V.append(hl.V)
        U.append(h['U1'])
        F.append(remap[hl.F])
        role.append(hl.role)
        part.append(hl.part)
        prov.append(hl.prov)
        owner.append(np.full(len(hl.F), n, np.int64))
        base += len(hl.V)
        notes.append({'slot': h['slot'], 'faces': int(len(hl.F)), 'skin_faces': int((hl.role == gd.SKIN).sum()), 'welded_vertices': welded,
                      'hand_ring_joined': [nk['ring_edges_joined'] for nk in h['notes']['seams']['rings']],
                      'reach_mm': h['notes'].get('reach_mm'), 'ring_joined_without_reach': h['notes'].get('ring_joined_without_reach'),
                      'hand_end_caps': {k: h['notes']['end_caps'].get(k, 0) for k in ('capped', 'cap_edges', 'seams')},
                      'hand_warnings': list(h['notes']['amount'].get('warnings', []))})
    V, U, F = np.concatenate(V), np.concatenate(U), np.concatenate(F)
    role, part, prov, owner = np.concatenate(role), np.concatenate(part), np.concatenate(prov), np.concatenate(owner)
    canon = np.unique(np.round(V * 1e7).astype(np.int64), axis=0, return_inverse=True)[1].ravel()
    drop = np.zeros(len(F), bool)
    for n, h in enumerate(hands, 1):
        nt = notes[n - 1]
        nt.update({'ring_vertices': 0, 'outfit_ring_caps': 0, 'hand_ring_caps': 0, 'caps_removed': 0})
        for R in h['rings']:
            rk = set(keys(R['P']))
            on = np.array([k in rk for k in keys(V)], bool)
            cap = (prov == 'cap') & (on[F].sum(1) == 2)
            a, b = int((cap & (owner == 0)).sum()), int((cap & (owner == n)).sum())
            nt['ring_vertices'] += len(R['P'])
            nt['outfit_ring_caps'] += a
            nt['hand_ring_caps'] += b
            if a == len(R['P']) and b == len(R['P']):                 # both sides joined all round: the stump caps would only be hidden discs
                drop |= cap
                nt['caps_removed'] += a + b
    keep = ~drop
    F, role, part, prov = F[keep], role[keep], part[keep], prov[keep]
    # how the wrist seams came out: per ring edge the faces on it (by position; faces without area join nothing)
    cF = canon[F]
    real = np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1) > 1e-10
    use = {}
    for f in cF[real].tolist():
        for e in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            use[e] = use.get(e, 0) + 1
    pos = {k: int(canon[i]) for i, k in enumerate(keys(V))}
    for nt, h in zip(notes, hands):
        two = total = missing = 0
        for R in h['rings']:
            ids = [pos.get(k) for k in keys(R['P'])]
            for i in range(len(ids)):
                x, y = ids[i], ids[(i + 1) % len(ids)]
                total += 1
                if x is None or y is None:
                    missing += 1
                elif (use.get((x, y), 0), use.get((y, x), 0)) == (1, 1):
                    two += 1
        nt.update({'ring_edges': total, 'ring_edges_two_faces': two, 'ring_edges_missing': missing})
    used, F2 = np.unique(F, return_inverse=True)
    return Mesh(V[used], F2.reshape(-1, 3), role, part, prov), U[used], notes


ARM_ALIGN = ('hand',)                                            # module_layers `arm_align`: the optional variants of the outfit arm fit (user 2026-12-10)


def module_layers(mod, lod, out_dir, mirror=None, arm_align=None, stitch=None):
    """Every layer of one generated module at reduction level `lod` ('0p4' / '0p2' / '0p1'), written to `out_dir`:
    outfit -> outfit, and on a body with legs both shoe joins: outfit_above_knee + lower_leg.r/l, outfit_above_ankle + foot.r/l (the shoes only
    where the right leg has footwear below that join; the left ones mirrored from the right); body_armor -> torso;
    right_gauntlet_boot -> lower_arm.r/l + lower_leg.r/l (the left ones mirrored from the right), and optionally the pair lower_arm_handfit.r/l (the gloves
    cut from a copy of the module whose hand is turned onto the game hand, `gd.fit_glove_hand`; both or neither; result `hand_fit` = its notes) and,
    on a body with legs, the pair lower_leg_footfit.r/l (the boots cut from another copy whose foot is moved onto the game foot, `gd.fit_boot_foot`;
    both or neither; result `foot_fit` = its notes).
    Returns a result dict: slots {slot: metrics}, skipped {slot: reason} (no garment in that slot), expected (the slots this module must make),
    optional (those it makes only with garment for them: an outfit's shoes), shoes (an outfit's default shoe choice, `pick_shoes`, with its
    evidence), load (the loader's notes, with source_lod).
    `mirror` (outfit only; None = everything as before): {'side': 'left' | 'right', 'snap': %}, the unit's Mirror choice (user 2026-11-29).
    The outfit layers (outfit, outfit_above_knee / _ankle) are then built from `mirror_module`'s symmetric mesh; the SHOES are not: they are
    cut from the unmirrored module's right leg and mirrored to the left exactly as without the choice (the user: the shoes always come from
    the right). The HANDS follow the choice's hand join (Left only, user 2026-11-29): 'wrist' (default) the outfit layers end at the game body's
    wrist rings and the right hand + its mirror, cut at those rings, are welded in (`hand_layers`, `join_hands`); 'elbow' the same at the elbow
    rings with the right forearm + hand; 'mirrored' the left half's own hand, nothing cut. Right has no join: the plain half + reflection (its
    hand and forearm are the kept half's already). The result carries `mirror` = {side, snap, hand_join, notes, hands}.
    Every outfit (user 2026-12-03): the generated arms are first fitted onto the game arms (geodiv.fit_outfit_arms, ARM_FIT; result `arm_fit`).
    An UNMIRRORED outfit on a body with whole arms (HAND_JOINS, `arm_parts`) then has its outfit layers end at the game body's elbow rings
    (without the arm-end garment pieces, `arm_garment`) and builds the optional arm ends forearm_gen.r/.l and hand_gen.r/.l (each side its
    own, each slot on its own); result `hands` = {active, join, reason (`pick_hands`), evidence (`hand_evidence`), pieces}. A mirrored unit
    records `hands` = {active: False, reason} and keeps its own hand join.
    Since 2026-12-10 (MIRRORED_ARM_ENDS) the same unit also builds the arm ends of the OTHER side as optional slots: forearm_gen_fromr.l /
    hand_gen_fromr.l (the right arm's, reflected, cut on the left rings) and forearm_gen_froml.r / hand_gen_froml.r (`ARM_END_MIRRORED`;
    `hands.mirrored` = {slot: 'built' | why not}), for the app's "Arm ends from" choice.
    `arm_align` (user 2026-12-10; None = everything as before): 'hand' = the hand-aligned arm fit of an UNMIRRORED outfit, the optional variant
    build (build.py `arm_align`): the arm fit anchors on the visible bare hand instead of the faces labelled hand (geodiv.fit_outfit_arms
    `anchor='hand'`); nothing else differs. The result's `arm_fit` then says `mode: 'hand'`.
    `stitch` (user 2026-12-11; None = STITCH = 'weld', everything as before): the stitch method of the LIMB pieces (STITCH_METHODS; `stitch_of`:
    the gloves / boots of a right_gauntlet_boot module, their hand- / foot-fitted pairs, an outfit's shoes at both joins; the left pieces are
    cut from the mirrored module with the same method). Every other layer is built as before. The result then carries `stitch` = the method, a
    slot's JSON `stitch` (+ `bare_under: true` for 'garment') and `notes.stitch`, and its metrics `stitch` = the counts."""
    import geodiv as gd
    global OUT_DIR
    OUT_DIR = Path(out_dir)
    mod = Path(mod).resolve()
    t0 = time.monotonic()
    s, j, race, module = gd.module_identity(mod)
    if module not in ('outfit', 'body_armor', 'right_gauntlet_boot'):
        raise ValueError(f'unknown module {module!r} ({mod})')
    if mirror and module != 'outfit':
        raise ValueError(f'mirror is for outfit modules only, not {module!r}')
    if arm_align is not None and (arm_align not in ARM_ALIGN or module != 'outfit'):
        raise ValueError(f'arm_align {arm_align!r} is for outfit modules only (one of {ARM_ALIGN})')
    pack = None                                                        # a stitch PACK: only the limb pieces, once per method of the tuple
    _PACK_MEMO[0] = None
    if isinstance(stitch, (tuple, list)):
        pack = tuple(stitch)
        if not pack or len(set(pack)) != len(pack) or any(st not in STITCH_METHODS for st in pack):
            raise ValueError(f'a stitch pack is a list of different methods of {STITCH_METHODS}, got {stitch!r}')
        if module not in STITCH_LIMBS:
            raise ValueError(f'a stitch pack is for modules with limb pieces only ({", ".join(STITCH_LIMBS)}), not {module!r}')
        stitch = 'weld'
    stitch = STITCH if stitch is None else stitch
    if stitch not in STITCH_METHODS:
        raise ValueError(f'stitch must be one of {STITCH_METHODS}, got {stitch!r}')
    if stitch != 'weld' and module not in STITCH_LIMBS:
        raise ValueError(f'stitch {stitch!r} is for modules with limb pieces only ({", ".join(STITCH_LIMBS)}), not {module!r}')
    import outfit_mirror
    body = get_body(race, gd)
    S = slots(body, gd)
    m, info = prep(mod, body, race, gd, lod, module)
    try:
        rel = mod.relative_to(gd.ROOT).as_posix()
    except ValueError:
        rel = mod.as_posix()
    arms = arm_parts(body, gd) if module == 'outfit' and HAND_JOINS and not mirror else {}
    res = {'race': race, 'set': s, 'job': j, 'module': module, 'module_path': rel, 'lod': lod, 'slots': {}, 'skipped': {},
           'expected': [k for k in _module_slots(module) if k in S],
           'optional': [k for k in _optional_slots(module) if k in S or k in HANDFIT or (k in FOOTFIT and 'lower_leg.r' in S and 'lower_leg.l' in S)
                        or (k in ARM_END_SLOTS and arms) or (k in ARM_END_MIRRORED and arms and MIRRORED_ARM_ENDS)],
           'load': info}
    if module == 'outfit' and SKIN_BRIDGE:                             # (user 2026-12-10) {slot: the game skin reaches every knee / ankle ring of it}: always
        res['skinfill'] = {}                                           # there for an outfit built with the skin bridge, build.json metrics.skinfill
    if info.get('yaw_fix'):                                            # body armour / outfit (user 2026-12-06): the yaw fix's record, build.json metrics.yaw_fix
        res['yaw_fix'] = info['yaw_fix']
    if stitch != 'weld':                                               # the limb pieces' stitch method (user 2026-12-11): absent on every welded build
        res['stitch'] = stitch
    if pack:
        limbs = [k for k in list(res['expected']) + list(res['optional']) if stitch_of(module, k, 'strip') != 'weld']
        res['stitch_pack'] = {'methods': list(pack), 'sep': PACK_SEP, 'limbs': limbs, 'slots': {st: {} for st in pack}, 'skipped': {st: {} for st in pack},
                              'skinfill': {st: {} for st in pack}, 'seconds': {st: 0. for st in pack}}
        res['expected'], res['optional'] = [], []                     # (no slot of the normal build is made: `slots` stays empty)
        _PACK_MEMO[0] = {}

    def one(slot_key, mm, extra, garment=None, hands=None, geom=None, parts=None, skin_only=False, knee=None, seam=None):
        """Build the layer `slot_key` (see `_one`). In a stitch pack: nothing for a slot that is not a limb piece; a limb piece once per method
        of the pack, as <slot>__<method>, each on its own (a method that fails is recorded in stitch_pack.skipped, the others are still made);
        True then, whatever was built (the pairs are settled at the end, per method)."""
        if not pack:
            return _one(slot_key, mm, extra, garment, hands, geom, parts, skin_only, knee, seam)
        if stitch_of(module, slot_key, 'strip') == 'weld':
            return False
        pk = res['stitch_pack']
        for st in pack:
            t1 = time.monotonic()
            out_key = f'{slot_key}{PACK_SEP}{st}'
            try:
                _one(slot_key, mm, {**extra, 'pack_slot': slot_key}, garment, hands, geom, parts, skin_only, knee, seam, st=st, out_key=out_key,
                     slots_to=pk['slots'][st], skipped_to=pk['skipped'][st], skinfill_to=pk['skinfill'][st])
            except Exception as error:  # noqa: BLE001  (one method of one piece: the rest of the pack is still made)
                pk['slots'][st].pop(slot_key, None)
                pk['skipped'][st][slot_key] = f'not built: {type(error).__name__}: {error}'[:300]
                _drop_slot_files(out_key)
            pk['seconds'][st] = round(pk['seconds'][st] + time.monotonic() - t1, 1)
        return True

    def _one(slot_key, mm, extra, garment=None, hands=None, geom=None, parts=None, skin_only=False, knee=None, seam=None, st=None, out_key=None,
             slots_to=None, skipped_to=None, skinfill_to=None):
        """Build the layer `slot_key` of `mm` on the game parts of slot `geom` (default: the same key; the hand-fitted gloves use lower_arm's, the
        foot-fitted boots lower_leg's), or on exactly `parts` (an outfit layer without the arm ends, a generated arm end). A stitch pack gives
        the method `st`, the file stem `out_key` and where the metrics / the skip reason / the skin-bridge flag go."""
        t1 = time.monotonic()
        out_key = out_key or slot_key
        slots_to = res['slots'] if slots_to is None else slots_to
        skipped_to = res['skipped'] if skipped_to is None else skipped_to
        geom = geom or slot_key
        slot = parts if parts is not None else S[geom] if not hands else [p for p in S[geom] if p not in hand_parts]   # a mirrored outfit ends at the wrist / elbow rings
        legs = [p for k_ in ('lower_leg.r', 'lower_leg.l') for p in S.get(k_, [])]
        bridge = legs if SKIN_BRIDGE and module == 'outfit' and legs and slot_key.rsplit('.', 1)[0] in SKIN_BRIDGE_SLOTS else None
        st = st or stitch_of(module, slot_key, stitch)                # 'weld' for everything but a limb piece of a build with another method
        if st != 'weld':
            ax = stitch_axis(race, slot_key, gd) if st in ('socket', 'garment') else None
            lay, U1, notes = build_layer(mm, slot, body, gd, garment, skin_only=skin_only, hold=seam.hold(slot_key) if seam else None, bridge=bridge,
                                         stitch=st, axis=ax)
            extra = {**extra, 'stitch': st, **({'bare_under': True} if st == 'garment' else {})}
            if st == 'garment' and lay is not None and len(lay.F):
                # the under-limb (user 2026-12-11): the bare limb of this slot, tucked inside this piece's garment at Amount 0, as the slot file
                # <slot>_under next to the piece (the app draws it under a `bare_under` slot in place of the race's bare limb). Never the
                # reason a piece is not built: without it `under` is None and the app draws the plain bare limb
                under_key = f'{out_key}{UNDER_SUFFIX}'
                try:
                    ug, unotes = under_limb(lay, body, gd, slot, ax)
                    write_layer(race, under_key, s, ug, None, {'kind': 'under', 'of': slot_key, 'module': rel, 'role': 'skin',
                                                               'parts': [body.part_names[i] for i in slot], 'notes': unotes}, gd)
                    extra['under'] = under_key
                    notes['under'] = {'slot': under_key, **unotes}
                except Exception as error:  # noqa: BLE001
                    extra['under'] = None
                    notes['under'] = {'slot': None, 'error': f'{type(error).__name__}: {error}'[:300]}
                    _drop_slot_files(under_key)
        else:
            lay, U1, notes = build_layer(mm, slot, body, gd, garment, skin_only=skin_only, hold=seam.hold(slot_key) if seam else None, bridge=bridge)
        sfollow = notes.pop('_follow', None)                          # the lips' rows and the plugs' vertices, for the other morph targets
        if bridge is not None:                                        # build.json metrics.skinfill (the app: no bare leg drawn under this slot)
            sb = (notes.get('skin_bridge') or {}).get('rings')
            (res['skinfill'] if skinfill_to is None else skinfill_to)[slot_key] = bool(lay is not None and sb is not None and all(r['status'] != 'open' for r in sb.values()))
        if lay is None or not len(lay.F):                             # nothing in the slot (a generated arm end under a long sleeve that went
            skipped_to[slot_key] = notes.get('skipped') or 'no faces'   # with the outfit, 2026-12-03): skipped like any empty slot, never an
            return False                                              # empty GLB (build check: 'glb buffer length 0')
        if seam:                                                      # the border of the divided sleeves: one Amount move in every layer (ELBOW_SEAM)
            notes['elbow_seam'] = seam.apply(slot_key, lay, U1, gd)
        if hands:
            lay, U1, notes['hands'] = join_hands(lay, U1, hands, gd)
            res['mirror']['hands'][slot_key] = notes['hands']
        split = None                                                  # the shoulder split (user 2026-12-03; SHOULDER_SPLIT_RACES): w per vertex
        if race in SHOULDER_SPLIT_RACES and slot_key in SHOULDER_SPLIT_SLOTS and U1 is not None:
            split, notes['shoulders'] = shoulder_split(lay, U1, body, gd)
        if split is None:
            notes['inside'] = _memo('inside', inside_curve, lay, (U1,), lay, U1, body, gd)   # the app's auto Amount / review order (user 2026-12-02)
        else:                                                         # the Amount's curve over the rest (1 - w), the Shoulders' over the region (w);
            notes['inside'] = inside_curve(lay, U1, body, gd, weight=1 - split)            # both along a = b (base + t D), see DESIGN_PHASE3 L
            notes['inside_shoulders'] = inside_curve(lay, U1, body, gd, weight=split)
        # the radial morphs of the armour gloves / boots (user 2026-12-05, limb_morphs.py): {} for every other layer
        import limb_morphs
        morphs = {}
        if limb_morphs.wants(module, slot_key):
            morphs, mnotes = limb_morphs.slot_morphs(module, slot_key, lay, U1, body, gd, race, rings_of(out_body(body, gd), slot, gd))
            notes.update(mnotes)
            if sfollow:                                               # a plug is the same at every weight; a lip keeps its shape (its rim's move)
                for G in morphs.values():
                    G[sfollow['static']] = 0.
                    follow_apply(G, None, sfollow['rows'])
        if knee:                                                      # the Knee size morph of a plate set with knee cops (`knee` = knee_cop_prepare)
            kmorph, mnotes = limb_morphs.knee_cop_morph(lay, U1, gd, rings_of(out_body(body, gd), slot, gd), knee)
            morphs = {**morphs, **kmorph}
            notes.update(mnotes)
        if BACKFACE_FIX:                                              # last (after the inside curve: backing faces are not garment to count there)
            import backfaces
            try:
                lay, U1, notes['backfaces'] = backfaces.fix_backfaces(lay, U1, body)
            except Exception as error:  # noqa: BLE001  (the layer is still published as it was, with a warning)
                notes['backfaces'] = {'error': f'{type(error).__name__}: {error}'[:300]}
                notes['amount'].setdefault('warnings', []).append(f"back faces not fixed: {notes['backfaces']['error']}")
        if split is not None:
            src = getattr(lay, 'vsrc', None)                          # a backing vertex takes the weight of the vertex it backs
            if len(split) != len(lay.V):
                if src is None or len(src) != len(lay.V):
                    raise RuntimeError(f'{slot_key}: the shoulder weights do not match the layer after the back-face pass')
                split = split[src]
            if U1 is not None:                                        # the fold count on the final mesh (backing faces included)
                D = np.asarray(U1, np.float64) - lay.V
                notes['shoulders']['folds']['final_extremes'] = {tag: int(_split_turned_at(lay.V, lay.F, D, split, a, b).sum())
                                                                 for tag, (a, b) in (('a1_b0', (1., 0.)), ('a0_b1', (0., 1.)))}
        if not len(lay.F):                                            # emptied by a later step: same rule
            skipped_to[slot_key] = 'no faces'
            return False
        targets = {}
        for name, G in morphs.items():                                # a backing vertex moves with the vertex it backs
            if len(G) != len(lay.V):
                src = getattr(lay, 'vsrc', None)
                if src is None or len(src) != len(lay.V):
                    raise RuntimeError(f'{slot_key}: the {name} morph does not match the layer after the back-face pass')
                G = G[src]
            targets[name] = np.asarray(lay.V, np.float64) + G
        write_layer(race, out_key, s, lay, U1, {'kind': module, 'module': rel, 'notes': notes, 'load': info, **extra,
                                                 'warnings': notes['amount'].get('warnings', []),
                                                 'seconds': round(time.monotonic() - t0, 1), 'slot_seconds': round(time.monotonic() - t1, 1)}, gd,
                    split=split, **({'extra': targets} if targets else {}))
        slots_to[slot_key] = _slot_metrics(lay, notes)
        if out_key != slot_key:                                       # a pack's piece: where its files are
            slots_to[slot_key] |= {'file': out_key, 'under': extra.get('under'), 'seconds': round(time.monotonic() - t1, 1)}
        return True

    def shoes(join, side):
        """The shoe pair below `join` (optional: no footwear there is not a failure). The right one from the module, the left one from its
        mirror, the same mirror step as the armour boots. A pair is both or neither: a shoe layer that cannot be built (an exception of the
        layer code) drops the pair with a warning, the outfit itself still publishes."""
        keys = [f'{BELOW[join]}.{sd}' for sd in 'rl']
        if not all(k in S for k in keys):
            return
        mask = side == 1
        if not mask.any():
            for k in keys:
                res['skipped'][k] = 'no garment in this slot'
            return
        try:
            built = [one(k, mm, {'mirrored_from_right': k.endswith('.l'), 'join': join}, mask) for k, mm in zip(keys, (m, ml))]
            problem = None if all(built) else 'no garment in this slot'
        except Exception as error:  # noqa: BLE001  (optional layers: reported, never the reason an outfit is not built)
            problem = f'not built: {type(error).__name__}: {error}'[:300]
            res.setdefault('warnings', []).append(f'shoes at the {join} {problem}')
        if problem:
            for k in keys:
                res['slots'].pop(k, None)
                res['skipped'][k] = problem
                for f in (f'{k}.glb', f'{k}.json', f'scenes/{k}__a0.npz', f'scenes/{k}__a100.npz'):
                    (OUT_DIR / f).unlink(missing_ok=True)
                    (OUT_DIR / f.replace(k, k + UNDER_SUFFIX, 1)).unlink(missing_ok=True)    # (a 'garment' piece's under-limb)

    if module == 'outfit':
        if gd.ARM_FIT:
            # the generated arms onto the game arms (user 2026-12-03; geodiv.fit_outfit_arms): before anything is cut, so every outfit layer, the arm
            # ends, the shoes' evidence and a mirrored unit's hands all see the fitted arms
            try:
                res['arm_fit'] = gd.fit_outfit_arms(m, body, rig_heads(race, gd), **({'anchor': arm_align} if arm_align else {}))
            except Exception as error:  # noqa: BLE001  (the outfit is still built, with the arms as aligned)
                res['arm_fit'] = {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}
                res.setdefault('warnings', []).append(f"arms not fitted: {res['arm_fit']['reason']}")
            info['arm_fit'] = res['arm_fit']
        mo = m                                                        # what the outfit layers are cut from
        ml = None                                                     # the module reflected: the left shoe and the left hand come from it
        hands, hand_garment, hand_parts = None, None, set()
        arm_code, body_parts = None, None                             # the hand joins (user 2026-12-03): the arm-end garment, the outfit's parts without the arm ends
        seam = None                                                   # the shared border of the divided sleeves (ElbowSeam)
        if arms:
            detail = {}
            arm_code, info['arm_garment'] = arm_garment(m, body, gd, gd.fl.mirror_plane(race, body)[0], detail)
            if ELBOW_CUT:                                             # the divided sleeves end on the elbow planes (user 2026-12-10); `m` is the cut module from here on
                m, arm_code, borders, info['arm_garment']['elbow_cut'] = elbow_cut(m, arm_code, detail['divided'], body, gd)
                mo = m
                if ELBOW_SEAM and borders:
                    seam = ElbowSeam(borders, gd.fl.mirror_plane(race, body)[0])
            cut = {p for s_ in arms.values() for ids in s_ for p in ids}
            body_parts = {k: [p for p in S[k] if p not in cut] for k in ('outfit', ABOVE['knee'], ABOVE['ankle']) if k in S}
            pick = pick_hands(ev_h := hand_evidence(m, body, gd))
            res['hands'] = {'active': True, **(pick or {'join': 'wrist', 'reason': 'no evidence'}), 'evidence': ev_h}
        elif module == 'outfit' and HAND_JOINS:
            res['hands'] = {'active': False, 'reason': 'a mirrored unit: its Mirror hand join applies' if mirror else 'the game body has no arms with hands'}
        if mirror and pack:                                           # a pack has no outfit layer: nothing of the mirrored mesh is needed (the shoes
            mirror = None                                             # are cut from the unmirrored module whatever the Mirror choice)
        if mirror:
            mo, notes = mirror_module(m, body, race, gd, mirror)
            join = outfit_mirror.hand_join_of(mirror)                 # Left: wrist | elbow | mirrored; Right: None (the plain half + reflection)
            res['mirror'] = {'side': mirror['side'], 'snap': mirror['snap'], 'hand_join': join, 'notes': notes, 'hands': {}}
            info['mirror'] = res['mirror']
            ml = gd.mirror_mesh(m, gd.fl.mirror_plane(race, body)[0], body)
            if join in ('wrist', 'elbow'):
                # the hands (user 2026-11-29): the right hand / forearm + hand, at the game body's wrist / elbow rings; see hand_layers
                try:
                    hands = hand_layers(m, ml, body, gd, join)
                    problem = None if hands else f'the body has no {"hand" if join == "wrist" else "forearm"} parts or the right one of the module is empty'
                except Exception as error:  # noqa: BLE001  (the outfit itself still publishes, with the chosen half's own hands)
                    hands, problem = None, f'{type(error).__name__}: {error}'[:300]
                if hands:
                    hand_parts = set(sum(hand_slots(body, gd, join).values(), []))
                    hand_garment = gd.kept_garment(mo, sorted(hand_parts), None, body)[0]   # garment mostly ON a hand goes with the hand layers
                else:
                    res.setdefault('warnings', []).append(f"mirror: the hands were not cut at the {join} rings ({problem}): the {mirror['side']} half's own hands are kept")
                    res['mirror']['hands_problem'] = problem
        if arms:                                                      # the whole outfit's garment as before, without the arm-end pieces
            one('outfit', m, {}, gd.kept_garment(m, S['outfit'], None, body)[0] & (arm_code == 0), parts=body_parts['outfit'], seam=seam)
        else:
            one('outfit', mo, {}, hands=hands)
        joins = [jn for jn in JOINS if ABOVE[jn] in S]
        if joins:                                                     # separate shoes (user 2026-11-28); a body without legs has none
            ml = ml if ml is not None else gd.mirror_mesh(m, gd.fl.mirror_plane(race, body)[0], body)
            ev = shoe_evidence(m, body, gd)
            pick = pick_shoes(ev)
            res['shoes'] = (pick | {'evidence': ev}) if pick else None
            info['shoes'] = {}
            for join in joins:
                side, info['shoes'][join] = join_garment(m, body, gd, join)
                if mirror:
                    # the outfit above the join comes from the mirrored mesh, with its OWN footwear rule (the chosen side's leg on both
                    # sides: Left = the bare anchor leg, so nothing is footwear there; Right = the shoe on both legs, taken out of the
                    # layer as before). The shoes below stay the unmirrored right leg's (user 2026-11-29)
                    side_o, info['shoes'][f'{join}_mirrored'] = join_garment(mo, body, gd, join)
                    one(ABOVE[join], mo, {'join': join}, (side_o == 0) & ~hand_garment if hands else side_o == 0, hands=hands)
                else:
                    m_ab, side_ab, arm_ab, hem_cuts = left_hem_cut(m, side, arm_code, body, gd, join)
                    if hem_cuts:
                        info['shoes'][f'{join}_left_hem'] = hem_cuts
                    if arms:
                        one(ABOVE[join], m_ab, {'join': join}, (side_ab == 0) & (arm_ab == 0), parts=body_parts[ABOVE[join]], seam=seam)
                    else:
                        one(ABOVE[join], m_ab, {'join': join}, side_ab == 0)
                shoes(join, side)
        if arms:
            # the generated arm ends (user 2026-12-03): each side from its own side, each slot on its own (optional; a long sleeve can leave a
            # forearm with nothing of its own: skipped). A slot the layer code cannot build is dropped with a warning: the app shows the game piece
            for k, sd in enumerate('rl'):
                fore, hand = arms[sd]
                for key, parts, c in ((FOREARM_GEN[k], fore, 1 + k), (HAND_GEN[k], hand, 3 + k)):
                    try:
                        _RELAX_KEEP[0] = RELAX_KEEP_AREA if arm_align and key in HAND_GEN else None   # (the hand-aligned variant's hands only)
                        try:
                            one(key, m, {'arm_end': True}, arm_code == c, parts=list(parts), skin_only=True, seam=seam)
                        finally:
                            _RELAX_KEEP[0] = None
                    except Exception as error:  # noqa: BLE001  (optional layers: reported, never the reason an outfit is not built)
                        problem = f'not built: {type(error).__name__}: {error}'[:300]
                        res['slots'].pop(key, None)
                        res['skipped'][key] = problem
                        res.setdefault('warnings', []).append(f'{key} {problem}')
                        for f in (f'{key}.glb', f'{key}.json', f'scenes/{key}__a0.npz', f'scenes/{key}__a100.npz'):
                            (OUT_DIR / f).unlink(missing_ok=True)
            res['hands']['pieces'] = {key: ('built' if key in res['slots'] else res['skipped'].get(key, 'not built')) for key in ARM_END_SLOTS}
            if MIRRORED_ARM_ENDS:
                # the arm ends of the other side (user 2026-12-10): each the same cut of the REFLECTED module (the shoes' mirror step), so its seams
                # are on the game rings of the side it is worn on. Optional, each on its own, like the arm ends themselves
                ml = ml if ml is not None else gd.mirror_mesh(m, gd.fl.mirror_plane(race, body)[0], body)
                for key, src in ARM_END_MIRRORED.items():
                    k, sd = 'rl'.index(src[-1]), key[-1]              # the side it is made from, the side it is worn on
                    fore = src.startswith('forearm_gen')
                    try:
                        _RELAX_KEEP[0] = RELAX_KEEP_AREA if arm_align and not fore else None          # (the hand-aligned variant's hands only)
                        try:
                            one(key, ml, {'arm_end': True, 'mirror_of': src, 'mirrored_from_right' if src.endswith('.r') else 'mirrored_from_left': True},
                                arm_code == (1 if fore else 3) + k, parts=list(arms[sd][0 if fore else 1]), skin_only=True, seam=seam)
                        finally:
                            _RELAX_KEEP[0] = None
                    except Exception as error:  # noqa: BLE001  (optional layers: reported, never the reason an outfit is not built)
                        problem = f'not built: {type(error).__name__}: {error}'[:300]
                        res['slots'].pop(key, None)
                        res['skipped'][key] = problem
                        res.setdefault('warnings', []).append(f'{key} {problem}')
                        for f in (f'{key}.glb', f'{key}.json', f'scenes/{key}__a0.npz', f'scenes/{key}__a100.npz'):
                            (OUT_DIR / f).unlink(missing_ok=True)
                res['hands']['mirrored'] = {key: ('built' if key in res['slots'] else res['skipped'].get(key, 'not built')) for key in ARM_END_MIRRORED}
    elif module == 'body_armor':
        if LEG_CENTRE:
            info['legs_centred'] = centre_legs(m, body, gd)
        import limb_morphs                                            # (after the leg centring: the positions the layer is cut from)
        one('torso', m, {}, knee=limb_morphs.knee_cop_prepare(m, gd, race))
    elif module == 'right_gauntlet_boot':
        if gd.CENTRE_LIMBS:
            info['centred_on_game_limbs'] = gd.centre_limb_pieces(m, body, 'r')
        x0 = gd.fl.mirror_plane(race, body)[0]
        ml = gd.mirror_mesh(m, x0, body)
        mf = mx = None                                                # the module with its hand turned onto the game hand / its foot moved onto the game foot (None: no such pair)
        if gd.HAND_FIT and all(k in S for k in ('lower_arm.r', 'lower_arm.l')):
            try:
                import copy
                mf = copy.copy(m)                                     # a shallow copy with its own vertices: only `V` changes
                mf.V = m.V.copy()
                hf = gd.fit_glove_hand(mf, body, 'r')
                res['hand_fit'] = hf
                if hf['status'] != 'ok':
                    mf = None
                    res.setdefault('warnings', []).append(f"hand-fitted gloves not built: {hf.get('reason')}")
            except Exception as error:  # noqa: BLE001  (an optional pair: reported, never the reason a gauntlet is not built)
                mf = None
                res['hand_fit'] = {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}
                res.setdefault('warnings', []).append(f"hand-fitted gloves not built: {res['hand_fit']['reason']}")
        if gd.FOOT_FIT and all(k in S for k in ('lower_leg.r', 'lower_leg.l')):    # the gnome has no legs: no pair, no warning
            try:
                import copy
                mx = copy.copy(m)                                     # its own shallow copy (independent of the hand fit's): only `V` changes
                mx.V = m.V.copy()
                ff = gd.fit_boot_foot(mx, body, 'r')
                res['foot_fit'] = ff
                if ff['status'] != 'ok':
                    mx = None
                    res.setdefault('warnings', []).append(f"foot-fitted boots not built: {ff.get('reason')}")
            except Exception as error:  # noqa: BLE001  (an optional pair: reported, never the reason a boot is not built)
                mx = None
                res['foot_fit'] = {'status': 'skipped', 'reason': f'{type(error).__name__}: {error}'[:300]}
                res.setdefault('warnings', []).append(f"foot-fitted boots not built: {res['foot_fit']['reason']}")
        for side, mm in (('r', m), ('l', ml)):
            for limb in ('lower_arm', 'lower_leg'):
                if f'{limb}.{side}' in S:
                    one(f'{limb}.{side}', mm, {'mirrored_from_right': side == 'l'})
        if mf is not None:
            # the hand-fitted pair: the same slots, seams and Amount morph as lower_arm.r/.l, only the module's hand differs. Both or neither.
            try:
                mfl = gd.mirror_mesh(mf, x0, body)
                built = [one(k, mm, {'mirrored_from_right': k.endswith('.l'), 'hand_fit': res['hand_fit']}, geom=k.replace('_handfit', ''))
                         for k, mm in zip(HANDFIT, (mf, mfl))]
                problem = None if all(built) else 'no garment in this slot'
            except Exception as error:  # noqa: BLE001
                problem = f'not built: {type(error).__name__}: {error}'[:300]
            if problem:
                for k in HANDFIT:
                    res['slots'].pop(k, None)
                    res['skipped'][k] = problem
                    for f in (f'{k}.glb', f'{k}.json', f'scenes/{k}__a0.npz', f'scenes/{k}__a100.npz'):
                        (OUT_DIR / f).unlink(missing_ok=True)
                        (OUT_DIR / f.replace(k, k + UNDER_SUFFIX, 1)).unlink(missing_ok=True)    # (a 'garment' piece's under-limb)
                res.setdefault('warnings', []).append(f'hand-fitted gloves {problem}')
                res['hand_fit'] = res['hand_fit'] | {'status': 'skipped', 'reason': problem}
        if mx is not None:
            # the foot-fitted pair: the same slots, seams and Amount morph as lower_leg.r/.l, only the module's boot foot differs. Both or neither.
            try:
                mxl = gd.mirror_mesh(mx, x0, body)
                built = [one(k, mm, {'mirrored_from_right': k.endswith('.l'), 'foot_fit': res['foot_fit']}, geom=k.replace('_footfit', ''))
                         for k, mm in zip(FOOTFIT, (mx, mxl))]
                problem = None if all(built) else 'no garment in this slot'
            except Exception as error:  # noqa: BLE001
                problem = f'not built: {type(error).__name__}: {error}'[:300]
            if problem:
                for k in FOOTFIT:
                    res['slots'].pop(k, None)
                    res['skipped'][k] = problem
                    for f in (f'{k}.glb', f'{k}.json', f'scenes/{k}__a0.npz', f'scenes/{k}__a100.npz'):
                        (OUT_DIR / f).unlink(missing_ok=True)
                        (OUT_DIR / f.replace(k, k + UNDER_SUFFIX, 1)).unlink(missing_ok=True)    # (a 'garment' piece's under-limb)
                res.setdefault('warnings', []).append(f'foot-fitted boots {problem}')
                res['foot_fit'] = res['foot_fit'] | {'status': 'skipped', 'reason': problem}
    if pack:
        # the pairs, per method: a limb piece is made on both sides or not at all (as the normal build drops a pair as a whole)
        pk = res['stitch_pack']
        for st in pack:
            for k in sorted(pk['slots'][st]):
                twin = k[:-1] + ('l' if k.endswith('r') else 'r')
                if twin not in pk['slots'][st] and k in pk['slots'][st]:
                    pk['slots'][st].pop(k)
                    pk['skipped'][st][k] = f"its pair {twin} was not built ({pk['skipped'][st].get(twin, 'not built')})"
                    _drop_slot_files(f'{k}{PACK_SEP}{st}')
        pk['files'] = {st: {k: v['file'] for k, v in pk['slots'][st].items()} for st in pack}
        pk['under'] = {st: {k: v['under'] for k, v in pk['slots'][st].items() if v.get('under')} for st in pack}
        pk['memo'] = {'made': len(_PACK_MEMO[0].get('_made', [])), 'reused': len(_PACK_MEMO[0].get('_reused', []))}
        _PACK_MEMO[0] = None
    res['seconds'] = round(time.monotonic() - t0, 1)
    return res
