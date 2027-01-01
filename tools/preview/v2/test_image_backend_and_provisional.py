"""Tests for the switchable Gemini-via-Antigravity image backend (settings, view_batch, agy_imagegen_helper)
and the Provisional tab views-generated badge (catalog.py).

Run: python -X utf8 -m pytest tools/preview/v2/test_image_backend_and_provisional.py -q
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _p in (REPO / 'tools', HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import agy_imagegen_helper as agy_h  # noqa: E402
import catalog  # noqa: E402
import settings  # noqa: E402
import view_batch as vb  # noqa: E402


class AgyPostprocessTests(unittest.TestCase):
    def test_flatten_and_postprocess_solid_black_to_native_rgba(self):
        import numpy as np
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # 1. Native 128x128 RGBA base with transparent background and red/white figure
            base_arr = np.zeros((128, 128, 4), dtype=np.uint8)
            base_arr[20:108, 40:88] = [230, 25, 35, 255]
            base_arr[20:40, 50:78] = [237, 237, 237, 255]
            base_p = d / 'base.png'
            Image.fromarray(base_arr, mode='RGBA').save(base_p)

            flat_p = d / 'flat.png'
            size = agy_h.flatten_reference(base_p, flat_p)
            self.assertEqual(size, (128, 128))
            with Image.open(flat_p) as fim:
                self.assertEqual(fim.mode, 'RGB')
                self.assertEqual(fim.getpixel((0, 0)), (0, 0, 0))

            # 2. Simulate Gemini 96x96 RGB JPEG output on pure black with an interior dark dot
            gen_arr = np.zeros((96, 96, 3), dtype=np.uint8)
            gen_arr[16:80, 30:66] = [25, 210, 40]        # green garment
            gen_arr[16:30, 38:58] = [237, 237, 237]      # white head
            gen_arr[45:50, 45:50] = [5, 5, 5]            # enclosed interior dark spot (must stay opaque!)
            gen_p = d / 'gen.jpg'
            Image.fromarray(gen_arr, mode='RGB').save(gen_p, format='JPEG', quality=95)

            out_p = d / 'out.png'
            res = agy_h.postprocess_image(gen_p, out_p, base_path=base_p, bg_mode='black')
            self.assertIsNone(res['png_problem'], res)
            self.assertEqual(res['size'], [128, 128])
            self.assertEqual(res['mode'], 'RGBA')
            with Image.open(out_p) as oim:
                self.assertEqual(oim.size, (128, 128))
                self.assertEqual(oim.mode, 'RGBA')
                self.assertEqual(oim.getpixel((0, 0))[3], 0)          # corner transparent
                self.assertEqual(oim.getpixel((64, 64))[3], 255)      # interior opaque (even dark spot)
                self.assertEqual(oim.getpixel((64, 28))[3], 255)      # white head opaque


class ImageBackendSettingsAndBatchTests(unittest.TestCase):
    def test_settings_default_and_validation(self):
        self.assertEqual(settings.DEFAULTS['image_backend'], 'codex')
        self.assertEqual(settings.validate({'image_backend': 'gemini'}), {'image_backend': 'gemini'})
        self.assertEqual(settings.validate({'image_backend': 'codex'}), {'image_backend': 'codex'})
        self.assertEqual(settings.validate({'image_backend': 'both'}), {'image_backend': 'both'})
        with self.assertRaises(settings.SettingsError):
            settings.validate({'image_backend': 'midjourney'})

    def test_pick_backend_both_balancing_and_failover(self):
        p0 = {'codex': 0.0, 'gemini': 0.0}
        # Alternates on equal running counts
        rc = {'codex': 0, 'gemini': 0}
        b1, nt = vb.pick_backend('both', rc, p0, now=100.0, next_turn=0)
        rc[b1] += 1
        b2, nt = vb.pick_backend('both', rc, p0, now=100.0, next_turn=nt)
        rc[b2] += 1
        b3, nt = vb.pick_backend('both', rc, p0, now=100.0, next_turn=nt)
        rc[b3] += 1
        b4_alt, nt = vb.pick_backend('both', rc, p0, now=100.0, next_turn=nt)
        self.assertEqual((b1, b2, b3, b4_alt), ('codex', 'gemini', 'codex', 'gemini'))
        # Balances toward fewer active jobs
        b4, _ = vb.pick_backend('both', {'codex': 3, 'gemini': 1}, p0, now=100.0, next_turn=0)
        self.assertEqual(b4, 'gemini')
        b5, _ = vb.pick_backend('both', {'codex': 1, 'gemini': 3}, p0, now=100.0, next_turn=1)
        self.assertEqual(b5, 'codex')
        # Seamless failover when one backend is rate-limited
        b6, _ = vb.pick_backend('both', {'codex': 4, 'gemini': 0}, {'codex': 0.0, 'gemini': 200.0}, now=100.0)
        self.assertEqual(b6, 'codex')
        b7, _ = vb.pick_backend('both', {'codex': 0, 'gemini': 4}, {'codex': 200.0, 'gemini': 0.0}, now=100.0)
        self.assertEqual(b7, 'gemini')
        # Returns None only when both are paused
        b8, _ = vb.pick_backend('both', {'codex': 0, 'gemini': 0}, {'codex': 200.0, 'gemini': 200.0}, now=100.0)
        self.assertIsNone(b8)
        # Single-backend modes respect their own pause only
        self.assertEqual(vb.pick_backend('codex', {'codex': 0, 'gemini': 0}, {'codex': 0.0, 'gemini': 200.0}, now=100.0)[0], 'codex')
        self.assertIsNone(vb.pick_backend('gemini', {'codex': 0, 'gemini': 0}, {'codex': 0.0, 'gemini': 200.0}, now=100.0)[0])

    def test_view_batch_reads_image_backend_and_handles_gemini_limits(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sfile = root / '.codex_jobs' / '_app' / 'settings.json'
            sfile.parent.mkdir(parents=True)
            with mock.patch.object(vb, 'ROOT', root):
                self.assertEqual(vb.read_image_backend(), 'codex')
                self.assertEqual(vb.read_parallel(8), 8)
                sfile.write_text(json.dumps({'image_backend': 'gemini', 'view_parallel': 5}), encoding='utf-8')
                self.assertEqual(vb.read_image_backend(), 'gemini')
                self.assertEqual(vb.read_image_backend('codex'), 'codex')
                self.assertEqual(vb.read_parallel(8), 5)

            log503 = root / 'log503.txt'
            log503.write_text('HTTP 503 UNAVAILABLE: No capacity available for model gemini-3.1-flash-image on the server', encoding='utf-8')
            self.assertEqual(vb.limit_reset(log503, now=1000.0), 1000 + vb.GEMINI_CAPACITY_BACKOFF)
            self.assertEqual(vb.GEMINI_CAPACITY_BACKOFF, 60)

            log429 = root / 'log429.txt'
            log429.write_text('Error 429 RESOURCE_EXHAUSTED: quota exceeded', encoding='utf-8')
            self.assertEqual(vb.limit_reset(log429, now=1000.0), 1000 + vb.GEMINI_QUOTA_BACKOFF)


class ProvisionalViewsBadgeTests(unittest.TestCase):
    def test_provisional_views_badge_states(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Concept front only -> 'no views'
            (root / 'provisional' / 'set_a' / 'human_male').mkdir(parents=True)
            (root / 'provisional' / 'set_a' / 'human_male' / 'outfit_front.png').write_bytes(b'png')
            self.assertEqual(catalog.provisional_views_badge(root, 'set_a'), {'text': 'no views', 'tone': ''})

            # 2. Partial views inside provisional/<set>/<race>/<module>/ -> 'views 2/4'
            m1 = root / 'provisional' / 'set_b' / 'human_male' / 'outfit'
            m1.mkdir(parents=True)
            (m1 / 'front.png').write_bytes(b'png')
            (m1 / 'back.png').write_bytes(b'png')
            self.assertEqual(catalog.provisional_views_badge(root, 'set_b'), {'text': 'views 2/4', 'tone': 'info'})

            # 3. Complete 4 views -> 'views generated'
            (m1 / 'front_three_quarter.png').write_bytes(b'png')
            (m1 / 'back_three_quarter.png').write_bytes(b'png')
            self.assertEqual(catalog.provisional_views_badge(root, 'set_b'), {'text': 'views generated', 'tone': 'ok'})

            # 4. Views in processing_views/<set>--<job>/ -> detected too
            j1 = root / 'processing_views' / 'set_c--123456789abc' / 'human_male' / 'outfit'
            j1.mkdir(parents=True)
            for v in catalog.VIEW_FILES:
                (j1 / v).write_bytes(b'png')
            self.assertEqual(catalog.provisional_views_badge(root, 'set_c'), {'text': 'views generated', 'tone': 'ok'})


if __name__ == '__main__':
    unittest.main()
