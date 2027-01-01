"""Shared loading for the label review stage: a LOD's GLB labels, the user's edits, the pipeline's per-face evidence and mesh topology.

Face indices are always GLB draw order (the label edits' index, `lips_reference.read_glb`).
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'tools' / 'preview' / 'v2'))
import lips_reference as lr  # noqa: E402

MODELS = ROOT / 'models'
OUT_ROOT = ROOT / '.codex_jobs' / 'label_review'
VIEW_NAMES = ('front', 'front_three_quarter', 'back', 'back_three_quarter')
VIEW_STAGES = ('completed', 'processing', 'multiview_ready', 'processing_views')
DEFAULT_HEX = {'base': '#E61923', 'primary': '#19D228', 'secondary': '#1E41EB', 'tertiary': '#F5DC14', 'accent': '#E119DC',
               'joint': '#14DCEB', 'quinary': '#14DCEB', 'uncertain': '#808080'}
EXTREMITY_PARTS = ('head', 'hand', 'foot', 'forearm', 'neck')


def all_edit_files(glob: str = '*') -> list[Path]:
    return sorted(MODELS.glob(f'{glob}/*/*/*/reduced/label_edits/lod_*.json'))


def module_of_edits(edits: Path) -> tuple[Path, str]:
    ed = json.loads(Path(edits).read_text(encoding='utf-8'))
    return Path(edits).parent.parent.parent, ed['lod']


def rel_parts(module_dir: Path) -> tuple[str, str, str, str]:
    """(set, job, race, module) of a module dir under models/."""
    p = Path(module_dir).resolve().relative_to(MODELS.resolve()).parts
    return p[0], p[1], p[2], p[3]


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def weld(v, f, h=None):
    h = h or float(np.ptp(v, axis=0).max())
    _, inv = np.unique(np.round(v / (h * 1e-5)).astype(np.int64), axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    vw = np.zeros((inv.max() + 1, 3))
    vw[inv] = v
    return vw, inv[f]


class Lod:
    """One LOD of a module: geometry, original / final labels, evidence (GLB order) and adjacency."""

    def __init__(self, module_dir: Path, lod: str):
        self.module_dir = Path(module_dir)
        self.lod = lod
        red = self.module_dir / 'reduced'
        self.edits_path = red / 'label_edits' / f'lod_{lod}.json'
        self.edits = json.loads(self.edits_path.read_text(encoding='utf-8')) if self.edits_path.is_file() else None
        glb = red / (Path(self.edits['source_glb']).name if self.edits else f'lod_error_{lod}.glb')
        self.glb = glb
        self.v, self.f, orig = lr.read_glb(glb)
        self.n = len(self.f)
        self.orig = orig.astype(object)
        self.final = self.orig.copy()
        # (a file with knife cuts, 3D Paint 2026-12-04, numbers its faces on the cut mesh of mesh_cuts.py: its edits are not valid for the GLB's own faces)
        self.edits_valid = (self.edits is not None and self.edits.get('face_count', self.n) == self.n
                            and not (self.edits.get('cuts') or {}).get('ops'))
        # faces the user painted `remove` (3D Paint 2026-12-05: deleted from the built mesh; never a palette role, never proposed here) keep
        # their own label in `final`, so every script still sees palette roles only; apply.py keeps the user's `remove` (user edits win)
        self.removed = set()
        if self.edits_valid:
            for k, r in self.edits.get('faces', {}).items():
                if r == 'remove':
                    self.removed.add(int(k))
                    continue
                self.final[int(k)] = r
        self.P, self.S, self.L, self.area, self.h = lr.prep(self.v, self.f)
        self.vw, self.fw = weld(self.v, self.f, self.h)
        p = self.v[self.f]
        nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        self.normal = nr / np.maximum(np.linalg.norm(nr, axis=1, keepdims=True), 1e-20)
        self.centroid = p.mean(1)
        e = np.stack([np.linalg.norm(p[:, 1] - p[:, 0], axis=1), np.linalg.norm(p[:, 2] - p[:, 1], axis=1),
                      np.linalg.norm(p[:, 0] - p[:, 2], axis=1)], 1)
        self.max_edge = e.max(1)
        # edge neighbours (manifold pairs) with the shared edge length
        self.nb = [[] for _ in range(self.n)]
        for (a, b), ln in zip(self.P, self.L):
            self.nb[a].append((b, ln)); self.nb[b].append((a, ln))
        # vertex neighbours (welded)
        vf = defaultdict(list)
        for i, t in enumerate(self.fw):
            for x in set(t.tolist()):
                vf[x].append(i)
        self.vnb = [set() for _ in range(self.n)]
        for fs in vf.values():
            for i in fs:
                self.vnb[i].update(fs)
        for i in range(self.n):
            self.vnb[i].discard(i)
        self._evidence(red)

    def _evidence(self, red: Path):
        npz = red / f'lod_error_{self.lod}_colors.npz'
        z = np.load(npz, allow_pickle=False) if npz.is_file() else None
        self.has_evidence = z is not None and 'glb_face_order' in z.files and len(z['glb_face_order']) == self.n
        roles = ['base', 'primary', 'secondary', 'tertiary', 'accent']
        hexes = dict(DEFAULT_HEX)
        if z is not None and 'palette_garment_roles' in z.files:
            roles = ['base'] + [str(r) for r in z['palette_garment_roles']]
            for r, hx in zip(z['palette_garment_roles'], z['palette_garment_hex']):
                hexes[str(r)] = str(hx)
        self.roles = roles
        self.hex = hexes
        n = self.n
        if self.has_evidence:
            o = z['glb_face_order']
            names = [str(s) for s in z['label_source_names']]
            src = z['face_label_source'][o]
            self.source = np.array([names[s] if 0 <= s < len(names) else str(s) for s in src], dtype=object)
            self.confidence = z['face_confidence'][o].astype(float)
            self.share = z['face_role_vote_share'][o].astype(float)
            self.prior = z['face_wear_prior'][o].astype(float)
            if 'face_off_body_distance' in z.files and 'face_off_body_threshold' in z.files:
                od = z['face_off_body_distance'][o].astype(float)
                ot = z['face_off_body_threshold'][o].astype(float)
                sane = np.isfinite(od) & (np.abs(od) < 1e6) & np.isfinite(ot) & (np.abs(ot) < 1e6)
                self.off_excess = np.where(sane, od - ot, 0.0)
            else:
                self.off_excess = np.zeros(n)
            pn = [str(s) for s in z['body_part_names']]
            bp = z['body_part_glb_order']
            self.body_part = np.array([pn[x] if 0 <= x < len(pn) else '' for x in bp], dtype=object)
        else:
            self.source = np.array(['texture'] * n, dtype=object)
            self.confidence = np.ones(n)
            self.share = np.zeros((n, len(roles)))
            self.prior = np.full(n, .5)
            self.off_excess = np.zeros(n)
            self.body_part = np.array([''] * n, dtype=object)

    def labels(self, which: str = 'original') -> np.ndarray:
        return (self.final if which == 'current' else self.orig).copy()

    def rel(self):
        return rel_parts(self.module_dir)


def view_images(set_id: str, job: str, race: str, module: str) -> dict:
    """The job's four design view images (first stage folder that has them)."""
    for stage in VIEW_STAGES:
        d = ROOT / stage / f'{set_id}--{job}' / race / module
        if d.is_dir():
            got = {v: str(d / f'{v}.png') for v in VIEW_NAMES if (d / f'{v}.png').is_file()}
            if got:
                return {'stage': stage, 'dir': str(d), 'views': got}
    return {'stage': None, 'dir': None, 'views': {}}


def out_dir(module_dir: Path, lod: str) -> Path:
    s, j, r, m = rel_parts(module_dir)
    return OUT_ROOT / s / j / r / m / f'lod_{lod}'
