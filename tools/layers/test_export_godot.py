"""Unit and integration verification tests for tools/layers/export_godot.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import export_godot as eg  # noqa: E402


class TestExportGodotHelpers(unittest.TestCase):
    def test_collapse_role(self):
        self.assertEqual(eg.collapse_role("primary:gen"), ("primary", "gen"))
        self.assertEqual(eg.collapse_role("skin:game"), ("skin", "game"))
        self.assertEqual(eg.collapse_role("skin:cap"), ("skin", "cap"))
        self.assertEqual(eg.collapse_role("accent:trim"), ("accent", "trim"))
        self.assertEqual(eg.collapse_role("joint:seam"), ("joint", "seam"))
        self.assertEqual(eg.collapse_role("unknown_mat"), ("primary", ""))

    def test_weld_and_boundary(self):
        # Two triangles sharing edge (0,1)-(1,0), flat-shaded as 6 split verts.
        pos = np.array([
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
        ], dtype=np.float64)
        U, inv = eg.weld_positions(pos)
        self.assertEqual(len(U), 4)
        tris = inv.reshape(-1, 3)
        mask = eg.open_boundary_vertex_mask(len(U), tris)
        # All 4 quad corners touch outer perimeter edges.
        self.assertTrue(mask.all())

    def test_pack_top4_skin_unit_sum(self):
        rng = np.random.default_rng(42)
        W = rng.random((25, 12))
        W[0] = 0.0  # degenerate zero-weight fallback
        joints, weights = eg.pack_top4_skin(W)
        self.assertEqual(joints.dtype, np.uint16)
        self.assertEqual(weights.dtype, np.float32)
        self.assertTrue(np.all(weights >= 0.0))
        self.assertLess(np.max(np.abs(weights.sum(axis=1) - 1.0)), 1e-5)
        self.assertEqual(int(joints[0, 0]), 0)
        self.assertAlmostEqual(float(weights[0, 0]), 1.0, places=5)

    def test_missing_linked_addon_is_reported_when_audit_is_requested(self):
        """The outfit_studio README names character_export as a linked add-on, not a repository asset."""
        with mock.patch.dict(sys.modules, {"character_export": None}):
            with self.assertRaisesRegex(RuntimeError, "linked character_export add-on"):
                eg._native_audit_module()

    def test_skirt_splice_roundtrip_on_human_male(self):
        v1 = eg.DEFAULT_V1_ROOT
        if not (v1 / "bases/human_male/base.glb").is_file():
            self.skipTest("20261120-v1 not present")
        try:
            native_audit = eg._native_audit_module()
        except RuntimeError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            res = eg.export_one_base("human_male", v1, out, eg.REPO, copy_anims=True)
            self.assertEqual(res["bones"], 675 + 25)
            self.assertEqual(len(res["bare_slots"]), 12)
            base_a = native_audit.audit(out / "bases/human_male/base.glb", require_twist_weights=False)
            anims_a = native_audit.audit(out / "anims/human_male/human_male.anims.glb", require_twist_weights=False)
            self.assertEqual(base_a["skeleton_sha256"], anims_a["skeleton_sha256"])
            self.assertEqual(anims_a["animations"], 1583)

            # Verify bare torso & bare lower_arm.r share exact skeleton hash AND have exact matching weights at elbow ring!
            torso_a = native_audit.audit(out / "bases/human_male/bare/torso.glb", require_twist_weights=False)
            arm_a = native_audit.audit(out / "bases/human_male/bare/lower_arm.r.glb", require_twist_weights=False)
            head_a = native_audit.audit(out / "bases/human_male/bare/head.glb", require_twist_weights=False)
            self.assertEqual(torso_a["skeleton_sha256"], base_a["skeleton_sha256"])
            self.assertEqual(arm_a["skeleton_sha256"], base_a["skeleton_sha256"])
            self.assertEqual(head_a["skeleton_sha256"], base_a["skeleton_sha256"])

            # Verify head bare slot received head_* morphs and torso received bulk_* morphs.
            bmeta = json.loads((out / "bases/human_male/base.json").read_text(encoding="utf-8"))
            self.assertTrue(any(m.startswith("head_") for m in bmeta["bare_slots"]["head"]["morphs"]))
            self.assertTrue(any(m.startswith("bulk_") for m in bmeta["bare_slots"]["torso"]["morphs"]))
            self.assertEqual(bmeta["skirt_rig"]["bone_count"], 25)

            # Verify elbow cut-ring vertices between bare torso and bare lower_arm.r have identical weights (<1e-4)!
            tdoc, tbin = eg.read_glb(out / "bases/human_male/bare/torso.glb")
            adoc, abin = eg.read_glb(out / "bases/human_male/bare/lower_arm.r.glb")

            def _verts_weights(doc, bin_):
                ps, js, ws = [], [], []
                for p in doc["meshes"][0]["primitives"]:
                    ps.append(eg.read_accessor(doc, bin_, p["attributes"]["POSITION"]))
                    js.append(eg.read_accessor(doc, bin_, p["attributes"]["JOINTS_0"]))
                    ws.append(eg.read_accessor(doc, bin_, p["attributes"]["WEIGHTS_0"]))
                return np.vstack(ps), np.vstack(js), np.vstack(ws)

            tp, tj, tw = _verts_weights(tdoc, tbin)
            ap, aj, aw = _verts_weights(adoc, abin)
            # Find coincident vertices (dist < 0.2mm) between torso and lower_arm.r
            dists = np.linalg.norm(tp[:, None, :] - ap[None, :, :], axis=-1)
            ti, ai = np.where(dists < 2e-4)
            self.assertGreater(len(ti), 6, "Expected shared elbow cut-ring vertices")
            n_j = base_a["bones"]
            for a_i, b_i in zip(ti[:20], ai[:20]):
                va = np.zeros(n_j)
                vb = np.zeros(n_j)
                np.add.at(va, tj[a_i], tw[a_i])
                np.add.at(vb, aj[b_i], aw[b_i])
                self.assertLess(float(np.max(np.abs(va - vb))), 1e-4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
