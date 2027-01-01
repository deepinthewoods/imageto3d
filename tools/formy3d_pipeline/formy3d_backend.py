"""formy3d.com (Tripo3D H3.1, multi-view) as a third image->3D backend for convert_job.py.

  formy3d_backend.py submit <views_dir> <out_dir> [--dry-run] [--allow-paid] [--expect-cost N]
  formy3d_backend.py collect <out_dir>
  formy3d_backend.py batch <spec.json> [--parallel N] [--allow-paid] [--expect-cost N]
  formy3d_backend.py preview <out_dir> [--views <views_dir>]   read-only: sign-in, balance, form, displayed cost
  formy3d_backend.py inspect <out_dir>                        read-only: look the generation up in My 3D Models
  formy3d_backend.py bind <out_dir> <generation-uuid>          recover a submit interrupted before the id was captured

Contract with convert_job.py: <out_dir>/studio_submission.json is the record Tripo's studio.mjs writes
(`status` submitted -> exported, `project_id`, `exports.GLB.path`) plus `backend: "formy3d"`.

Cost safety (fail closed):
- Generate is the only credit-spending click. It needs --allow-paid, the displayed price (`Generate 3D Model - N`)
  must equal config expected_costs.generate (or --expect-cost N) and stay within budget_credits, and the intent is
  flushed to the record BEFORE the click. A record that already exists is never resubmitted.
- The POST /api/demo/gen-3d the click sends is inspected first (request_guard): a body whose pbr / quad /
  geometry_quality / model disagrees with config.json is aborted before it leaves the browser.
- Download is free (no ledger row) and collect never clicks anything that spends credits.

Browser: Playwright Firefox, persistent profile separate from the user's Firefox, cookies for host formy3d.com copied
from the ordinary profile (formy3d_cookies.py, values never printed). It runs headful on a private X display
(tools/hidden_display.py) so no window appears on the desktop; PIPELINE_SHOW_WINDOWS=1 shows it. Never headless,
never minimised. The live selectors were verified read-only on 2026-10-23; the Generate click and everything after
it are UNVERIFIED until a supervised paid run (see README.md). Offline tests fake the session.
"""
import argparse
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HYPER3D = ROOT / 'tools/hyper3d_pipeline'
TRIPO = ROOT / 'tools/tripo_pipeline'
for folder in (str(HYPER3D), str(TRIPO), str(HERE)):
    if folder not in sys.path:
        sys.path.insert(0, folder)
import portable  # noqa: E402
import rodin_backend as rb  # noqa: E402  (validate_views, inspect_glb, Record, Stop, paid_gate, ...)
from job_state import atomic_json, now  # noqa: E402
from platform_compat import lock_nonblocking  # noqa: E402

Stop = rb.Stop
paid_gate = rb.paid_gate
GateClosed = rb.GateClosed
EXIT_GATE_CLOSED = rb.EXIT_GATE_CLOSED
CONFIG = HERE / 'config.json'
RECORD = rb.RECORD
UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')


# --------------------------------------------------------------------------- config / inputs

def load_config(path=CONFIG):
    config = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    for key in ('view_order', 'view_slots', 'expected_costs', 'generator_url', 'texture', 'geometry_quality'):
        if key not in config:
            raise ValueError(f'config.json is missing {key!r}')
    return config


def validate_views(views_dir, config):
    """rodin_backend.validate_views (PNG, 8-bit RGBA, identical size, never resized); `uploaded` maps to slots.
    A three-view module (`views_omitted.json`) simply has no entry for the omitted view's slot (Left/Right/Back stays empty)."""
    plan = rb.validate_views(views_dir, config)
    plan['slots'] = {name: config['view_slots'][name] for name in plan['uploaded']}
    if 'Front View' not in plan['slots'].values():
        raise ValueError('the Front View slot is required but front.png is not among the uploaded views')
    return plan


def parse_generate_cost(text):
    """Credits from the Generate label (`Generate 3D Model - 167`); None while no price is shown."""
    match = re.search(r'(\d+(?:\.\d+)?)\s*$', ' '.join((text or '').split()))
    if not match:
        return None
    value = float(match.group(1))
    return int(value) if value.is_integer() else value


def label_of(text):
    """First non-empty line of an element's text: the control label ('PBR', 'Quad Mesh', 'Texture')."""
    for line in (text or '').splitlines():
        if line.strip():
            return line.strip()
    return ''


def _quat_mul(a, b):
    """Hamilton product of two glTF [x, y, z, w] quaternions."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _rotate_vec_y(v, c, s):
    """Rotate 3D vector [x, y, z] around glTF +Y by angle with cos=c, sin=s."""
    return [c * v[0] + s * v[2], v[1], -s * v[0] + c * v[2]]


def rotate_glb_y(data: bytes, degrees: float) -> bytes:
    """Apply a pure-JSON rotation around glTF +Y (`degrees` = -90 turns a +X-facing Formy3D Tripo H3.1 export to face +Z
    in glTF = -Y in Blender, matching Tripo Studio and Hyper3D). Composes directly onto the scene's root node(s) so
    Blender's `transform_apply` bakes it onto the mesh without re-encoding the binary buffer."""
    if not degrees or abs(degrees) < 1e-9:
        return data
    if len(data) < 20 or data[:4] != b'glTF':
        raise ValueError('not a binary glTF (GLB)')
    json_len, json_type = struct.unpack('<II', data[12:20])
    if json_type != 0x4E4F534A:
        raise ValueError('first GLB chunk is not JSON')
    gltf = json.loads(data[20:20 + json_len].decode('utf-8'))
    rest = data[20 + json_len:]
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    qy = [0.0, math.sin(rad / 2.0), 0.0, math.cos(rad / 2.0)]
    # Column-major 4x4 rotation matrix around glTF +Y: Ry = [[c,0,s,0],[0,1,0,0],[-s,0,c,0],[0,0,0,1]]
    nodes = gltf.get('nodes') or []
    scenes = gltf.get('scenes') or []
    scene_idx = gltf.get('scene', 0)
    roots = list(scenes[scene_idx].get('nodes', [])) if 0 <= scene_idx < len(scenes) else list(range(len(nodes)))
    for idx in roots:
        if not (0 <= idx < len(nodes)):
            continue
        node = nodes[idx]
        if 'matrix' in node and len(node['matrix']) == 16:
            m = node['matrix']
            out = list(m)
            for col in range(4):
                x, y, z = m[col * 4], m[col * 4 + 1], m[col * 4 + 2]
                out[col * 4] = c * x + s * z
                out[col * 4 + 1] = y
                out[col * 4 + 2] = -s * x + c * z
            node['matrix'] = out
        else:
            if 'translation' in node and len(node['translation']) == 3:
                node['translation'] = _rotate_vec_y(node['translation'], c, s)
            prev = node.get('rotation', [0.0, 0.0, 0.0, 1.0])
            node['rotation'] = _quat_mul(qy, prev)
    chunk = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
    pad = (-len(chunk)) % 4
    if pad:
        chunk += b' ' * pad
    total = 12 + 8 + len(chunk) + len(rest)
    header = struct.pack('<III', 0x46546C67, struct.unpack('<I', data[4:8])[0], total)
    return header + struct.pack('<II', len(chunk), 0x4E4F534A) + chunk + rest


def straighten_glb_file(path: Path):
    """Run tools/tripo_pipeline/straighten_glb.py on `path` in place (using in-process numpy/scipy when available,
    else the pipeline's numpy/scipy Python via hidden-console subprocess). Returns the JSON info dict or None."""
    path = Path(path)
    try:
        import straighten_glb
        if straighten_glb.HAVE_NUMERIC:
            return straighten_glb.straighten_file(path)
    except Exception:  # noqa: BLE001
        pass
    script = TRIPO / 'straighten_glb.py'
    if not script.is_file():
        return None
    pythons = [p for p in portable.venv_python_candidates(ROOT) if p and Path(p).is_file()]
    sys_py = shutil.which('python') or shutil.which('python3')
    if sys_py and sys_py not in pythons:
        pythons.append(sys_py)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    for py in pythons:
        try:
            r = subprocess.run([py, '-X', 'utf8', str(script), str(path), '--in-place', '--json'],
                               capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=60, creationflags=flags)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout.strip():
            try:
                return json.loads(r.stdout.strip().splitlines()[-1])
            except ValueError:
                return None
    return None


def pick_glb(urls, config):
    """The GLB to download from a generation's `result_urls` (a list or its JSON string)."""
    if isinstance(urls, str):
        try:
            urls = json.loads(urls)
        except ValueError:
            urls = []
    glbs = [u for u in (urls or []) if isinstance(u, str) and u.split('?')[0].lower().endswith('.glb')]
    if not glbs:
        raise Stop('the finished generation lists no GLB in result_urls')
    if len(glbs) > 1:
        hint = 'pbr' if config.get('pbr') else config.get('glb_pick', 'model')
        glbs = [u for u in glbs if hint in u.rsplit('/', 1)[-1].lower()] or glbs
    return glbs[0]


def check_request(payload, config):
    """Compare the body the Generate click is about to POST with config.json; returns a list of problems.
    Only fields that are present are compared (names from the client bundle, unverified live)."""
    problems = []
    if not isinstance(payload, dict):
        return ['request body is not a JSON object']
    model = str(payload.get('model', '')).lower()
    if 'tripo' not in model or 'h3.1' not in model:
        problems.append(f'model {payload.get("model")!r} is not Tripo H3.1')
    if config.get('multi_view') and model and 'multiview' not in model.replace('-', '').replace('_', '') \
            and not payload.get('back_image') and not payload.get('left_image') and not payload.get('right_image'):
        problems.append('multi-view was configured but the request carries only one image')
    for key in ('pbr', 'quad'):
        if key in payload and bool(payload[key]) != bool(config.get(key)):
            problems.append(f'{key}={payload[key]!r} but config says {config.get(key)!r}')
    if 'geometry_quality' in payload and str(payload['geometry_quality']).lower() != str(config['geometry_quality']).lower():
        problems.append(f'geometry_quality={payload["geometry_quality"]!r} but config says {config["geometry_quality"]!r}')
    if 'texture_quality' in payload and config['texture'] != 'No textures':
        # Live POST /api/demo/gen-3d (verified 2026-12-26) maps UI "HD" -> Tripo API "detailed"
        allowed_tex = {str(config['texture']).lower(), 'standard' if config['texture'] == 'Standard' else 'hd'}
        if config['texture'] == 'HD':
            allowed_tex.add('detailed')
        if str(payload['texture_quality']).lower() not in allowed_tex:
            problems.append(f'texture_quality={payload["texture_quality"]!r} but config says {config["texture"]!r}')
    if config['texture'] != 'No textures' and payload.get('texture') is False:
        problems.append('texture=false but config wants a textured model')
    return problems


def summarize_request(payload):
    """Request body without image data: keys, scalar values, and the size/prefix of every data URL."""
    summary = {}
    for key, value in (payload or {}).items():
        if isinstance(value, str) and value.startswith('data:'):
            summary[key] = {'data_url_prefix': value[:30], 'chars': len(value)}
        elif isinstance(value, (str, int, float, bool)) or value is None:
            summary[key] = value
        else:
            summary[key] = f'<{type(value).__name__}>'
    return summary


# --------------------------------------------------------------------------- record

class FormyRecord(rb.Record):
    """studio_submission.json with write-before-click intents (rodin_backend.Record semantics, formy3d ids)."""

    def bind_generation(self, generation_uuid, request_id=None):
        match = UUID.fullmatch(generation_uuid or '')
        if not match:
            raise ValueError('Expected a formy3d generation uuid (as listed by My 3D Models)')
        ident = generation_uuid.lower()
        if self.data.get('generation_uuid') not in (None, ident):
            raise ValueError('This record is already bound to a different generation')
        self.save('generation_linked', generation_uuid=ident, project_id=ident,
                  **({'request_id': request_id} if request_id else {}))


def _record_data(plan, config):
    return {
        'backend': 'formy3d', 'source': plan['views_dir'], 'images': plan['images'],
        'images_uploaded': plan['uploaded'], 'input_resolution': plan['input_resolution'],
        **({'views_omitted': plan['views_omitted']} if plan.get('views_omitted') else {}),
        'settings': {'workflow': 'formy3d / Tripo3D H3.1' + (' / Multi Images' if config.get('multi_view') else ' / Single Image'),
                     'slots': plan['slots'], 'texture': config['texture'], 'geometry_quality': config['geometry_quality'],
                     'pbr': bool(config.get('pbr')), 'quad': bool(config.get('quad')), 'format': 'GLB',
                     'remove_lighting': None},
        'status': 'preparing', 'started_at': now(), 'generation_uuid': None, 'request_id': None,
        'project_id': None, 'pending_action': None, 'actions': {}, 'stage': 'new',
        'free_retries': bool(config.get('free_retries')),
    }


# --------------------------------------------------------------------------- orchestration

def submit(views_dir, out_dir, *, config=None, session_factory=None, dry_run=False, allow_paid=False,
           expect_cost=None):
    """Fill the form and (only with allow_paid and a matching displayed price) press Generate.

    The record is created at the last moment, just before the intent and the click, so a failure while filling
    the form never leaves a stale record behind. Returns the record data (status `submitted`)."""
    config = config or load_config()
    out_dir = Path(out_dir)
    plan = validate_views(views_dir, config)
    if (out_dir / RECORD).exists():
        raise Stop(f'Submission record already exists; collect or inspect instead: {out_dir / RECORD}')
    out_dir.mkdir(parents=True, exist_ok=True)
    expected = expect_cost if expect_cost is not None else config['expected_costs'].get('generate')
    session_factory = session_factory or (lambda: PlaywrightFormy3d(config, out_dir))
    with session_factory() as session:
        session.require_signed_in()
        balance = session.read_balance()
        session.open_generator()
        paths = [(name, Path(plan['views_dir']) / name) for name in plan['uploaded']]
        upload = session.prepare_form(paths, plan['slots'], config) or {}
        cost = session.read_cost()
        session.screenshot('before_submit')
        data = _record_data(plan, config)
        data.update(upload_info=upload, displayed_cost_credits=cost, balance_start=balance, ready_at=now(),
                    status='ready_to_submit')
        if dry_run:
            data['status'] = 'dry_run'
            atomic_json(out_dir / RECORD, data)
            return data
        if not allow_paid:
            raise Stop(f'Generate spends {cost} credits; nothing was clicked. Pass --allow-paid '
                       f'(displayed cost {cost}, expected {expected})')
        rb.check_cost('generate', cost, expected)
        if balance is not None and cost is not None and balance < cost:
            raise Stop(f'balance {balance} is below the displayed cost {cost}')
        budget = config.get('budget_credits')
        if budget is not None and (cost or 0) > budget:
            raise Stop(f'generate: cost {cost} exceeds budget_credits {budget}')
        paid_gate.check()                            # closed gate stops before creating the record
        record_box = {}

        def _dispatch():
            rec = FormyRecord.create(out_dir / RECORD, data)
            rec.intent('generate')                   # flushed before the click: never repeated
            rec.save('credits_committed', credits_committed=cost)
            record_box['record'] = rec
            return session.click_generate(config)

        outcome = paid_gate.checked_dispatch(_dispatch)
        record = record_box['record']
        record.save('submission_clicked', status='submission_attempted', submit_clicked_at=now(),
                    request_summary=outcome.get('request_summary'))
        session.screenshot('after_submit')
        ident = outcome.get('generation_uuid')
        if outcome.get('code') == 0 and ident:
            record.bind_generation(ident, outcome.get('request_id'))
            record.save('submitted', status='submitted', after_submit_at=now(), pending_action=None,
                        queue_position=outcome.get('queue_position'))
        else:
            record.save('needs_review', status='submission_needs_review', after_submit_at=now(),
                        response_summary={k: outcome.get(k) for k in ('code', 'message', 'error')})
            raise Stop('Generate was clicked but no generation id came back '
                       f'({outcome.get("message") or outcome.get("error") or "no response"}); check My 3D Models '
                       f'and run: formy3d_backend.py bind {out_dir} <generation-uuid>')
    return record.data


def collect(out_dir, *, config=None, session_factory=None, timeout_s=None):
    """Poll My 3D Models for the generation until it completes, download the GLB, check it, record exports.GLB."""
    config = config or load_config()
    out_dir = Path(out_dir)
    record = FormyRecord(out_dir / RECORD)
    data = record.data
    if data.get('backend') != 'formy3d':
        raise Stop(f'{record.path} is not a formy3d record')
    if data.get('status') not in ('submitted', 'exported'):
        raise Stop(f'record status {data.get("status")!r}; inspect {record.path}')
    exported = data.get('exports', {}).get('GLB')
    if exported and Path(exported['path']).is_file():
        return rb._finish(record, exported)
    if not data.get('generation_uuid'):
        raise Stop('record has no generation id; find the model in My 3D Models and run bind')
    if timeout_s is None:
        env = os.environ.get('FORMY3D_COLLECT_WAIT_MIN')
        timeout_s = float(env) * 60 if env else config.get('stage_timeout_s', 1800)
    session_factory = session_factory or (lambda: PlaywrightFormy3d(config, out_dir))
    with session_factory() as session:
        session.require_signed_in()
        generation = session.wait_generation(data['generation_uuid'], timeout_s, config.get('poll_interval_s', 15))
        record.save('generation_observed', stage='completed', pending_action=None, generation={
            k: generation.get(k) for k in ('model', 'status', 'credits_consumed', 'created_at', 'completed_at')})
        consumed = generation.get('credits_consumed')
        expected = data.get('displayed_cost_credits')
        if consumed is not None and expected is not None and float(consumed) != float(expected):
            record.save('cost_mismatch', cost_mismatch={'displayed': expected, 'consumed': consumed})
        url = pick_glb(generation.get('result_urls'), config)
        path = session.download_glb(url, generation['uuid'])
        record.save('balance', balance_end=session.read_balance())
        return _record_export(record, path, straighten_info=getattr(session, 'last_straighten', None))


def _record_export(record, path, straighten_info=None):
    path = Path(path)
    report = rb.inspect_glb(path)
    exports = dict(record.data.get('exports', {}))
    entry = {'path': str(path), 'bytes': path.stat().st_size, 'sha256': rb.sha256_file(path),
             'downloaded_at': now(), 'inspection': report}
    if isinstance(straighten_info, dict) and straighten_info.get('applied'):
        entry['yaw_straighten'] = {k: straighten_info.get(k) for k in ('yaw_deg', 'rotate_deg', 'cost_zero', 'cost_best', 'cost_ratio')}
    exports['GLB'] = entry
    record.save('exported', exports=exports, studio_result={
        'topology': 'triangle', 'faces': report['triangles'], 'inspected_at': now()})
    return rb._finish(record, exports['GLB'])


def _batch_emit(tag, payload):
    print(f'{tag} {json.dumps(payload, default=str)}', flush=True)


def batch(items, *, parallel=4, allow_paid=False, expect_cost=None, config=None, session_factory=None, timeout_s=None):
    """Pipelined submit + poll + download for multiple Formy3D modules in ONE browser session.

    `items`: list of {'key': str, 'views_dir': path, 'out_dir': path}. Keeps up to `parallel` (1..10) generations
    in flight simultaneously, checking `paid_gate` before every new Generate click. If the gate closes mid-batch,
    stops submitting new modules but finishes collecting and downloading every already-paid in-flight module.
    Never re-submits an existing record. Emits streaming `BATCH_SUBMITTED` / `BATCH_EXPORTED` / `BATCH_FAILED` /
    `BATCH_DONE` JSON lines on stdout so convert_job.py can hand off each exported GLB to Colab CPU immediately.
    """
    config = config or load_config()
    parallel = max(1, min(10, int(parallel)))
    if timeout_s is None:
        env = os.environ.get('FORMY3D_COLLECT_WAIT_MIN')
        timeout_s = float(env) * 60 if env else config.get('stage_timeout_s', 1800)
    poll_s = float(config.get('poll_interval_s', 15))
    expected = config['expected_costs']['generate'] if expect_cost is None else expect_cost

    pending = []
    in_flight = []
    exported = []
    failed = []

    for raw in items:
        key = str(raw['key'])
        views_dir = Path(raw['views_dir'])
        out_dir = Path(raw['out_dir'])
        rec_path = out_dir / RECORD
        if rec_path.exists():
            rec = FormyRecord(rec_path)
            d = rec.data
            if d.get('backend') != 'formy3d':
                err = f'{rec_path} belongs to backend {d.get("backend")!r}, not formy3d'
                failed.append({'key': key, 'error': err})
                _batch_emit('BATCH_FAILED', {'key': key, 'error': err})
                continue
            exp = (d.get('exports') or {}).get('GLB')
            if d.get('status') == 'exported' and exp and Path(exp['path']).is_file():
                exported.append({'key': key, 'out_dir': str(out_dir), 'path': exp['path'], 'already_exported': True})
                _batch_emit('BATCH_EXPORTED', {'key': key, 'out_dir': str(out_dir), 'path': exp['path'], 'already_exported': True})
                continue
            if d.get('status') == 'submitted' and d.get('generation_uuid'):
                in_flight.append({'key': key, 'views_dir': views_dir, 'out_dir': out_dir, 'rec': rec,
                                  'uuid': str(d['generation_uuid']).lower(), 'started_t': time.monotonic()})
                continue
            err = f'existing record status {d.get("status")!r} needs inspection ({rec_path})'
            failed.append({'key': key, 'error': err})
            _batch_emit('BATCH_FAILED', {'key': key, 'error': err})
        else:
            pending.append({'key': key, 'views_dir': views_dir, 'out_dir': out_dir})

    if not pending and not in_flight:
        summary = {'exported': exported, 'failed': failed, 'pending': [], 'gate_closed': None, 'stopped': None}
        _batch_emit('BATCH_DONE', summary)
        return summary

    if pending and not allow_paid:
        raise Stop('batch submit requires --allow-paid when unsubmitted modules are present')

    session_root = Path(items[0]['out_dir']).parent
    session_factory = session_factory or (lambda: PlaywrightFormy3d(config, session_root))
    effective_parallel = parallel
    gate_reason = None
    stop_submitting = None
    poll_errors = 0

    with session_factory() as session:
        session.require_signed_in()

        def poll_once():
            nonlocal poll_errors
            if not in_flight:
                return False
            try:
                gens = session.list_generations()
                poll_errors = 0
            except Exception as exc:  # noqa: BLE001  transient poll hiccup must not drop in-flight paid work
                poll_errors += 1
                _batch_emit('BATCH_POLL_WARN', {'attempt': poll_errors, 'error': str(exc)[:200]})
                if poll_errors >= 8:
                    raise Stop(f'formy3d batch polling failed {poll_errors} times in a row: {exc}') from None
                return False
            by_id = {str(g.get('uuid', '')).lower(): g for g in (gens or []) if isinstance(g, dict)}
            finished_any = False
            still = []
            for slot in in_flight:
                g = by_id.get(slot['uuid'])
                st = str((g or {}).get('status', '')).lower()
                if g and st == 'completed':
                    elapsed = round(time.monotonic() - slot['started_t'], 1)
                    rec = slot['rec']
                    rec.save('generation_observed', stage='completed', pending_action=None, generation={
                        k: g.get(k) for k in ('model', 'status', 'credits_consumed', 'created_at', 'completed_at')})
                    consumed = g.get('credits_consumed')
                    disp = rec.data.get('displayed_cost_credits')
                    if consumed is not None and disp is not None and float(consumed) != float(disp):
                        rec.save('cost_mismatch', cost_mismatch={'displayed': disp, 'consumed': consumed})
                    url = pick_glb(g.get('result_urls'), config)
                    session.set_output_dir(slot['out_dir'])
                    path = session.download_glb(url, g['uuid'])
                    bal = session.read_balance()
                    rec.save('balance', balance_end=bal)
                    _record_export(rec, path, straighten_info=getattr(session, 'last_straighten', None))
                    ev = {'key': slot['key'], 'out_dir': str(slot['out_dir']), 'path': str(path),
                          'uuid': slot['uuid'], 'elapsed_s': elapsed, 'balance': bal}
                    exported.append(ev)
                    _batch_emit('BATCH_EXPORTED', ev)
                    finished_any = True
                elif g and st in ('failed', 'error', 'cancelled', 'canceled'):
                    err = f'generation {slot["uuid"]} ended as {st!r}: {g.get("error_message")}'
                    failed.append({'key': slot['key'], 'error': err})
                    _batch_emit('BATCH_FAILED', {'key': slot['key'], 'error': err})
                    finished_any = True
                elif time.monotonic() - slot['started_t'] > timeout_s:
                    err = f'generation {slot["uuid"]} timed out after {int(timeout_s)}s (resumable)'
                    failed.append({'key': slot['key'], 'error': err})
                    _batch_emit('BATCH_FAILED', {'key': slot['key'], 'error': err})
                    finished_any = True
                else:
                    still.append(slot)
            in_flight[:] = still
            return finished_any

        while pending or in_flight:
            # Check if a paused gate has re-opened while we were still collecting in-flight work
            if gate_reason and pending and not stop_submitting:
                try:
                    paid_gate.check()
                    gate_reason = None
                    _batch_emit('BATCH_GATE_OPEN', {'pending': len(pending), 'in_flight': len(in_flight)})
                except GateClosed as exc:
                    gate_reason = str(exc)

            # Fill open slots up to effective_parallel
            submitted_this_pass = 0
            while pending and len(in_flight) < effective_parallel and not gate_reason and not stop_submitting:
                try:
                    paid_gate.check()
                except GateClosed as exc:
                    gate_reason = str(exc)
                    _batch_emit('BATCH_GATE_CLOSED', {'reason': gate_reason, 'in_flight': len(in_flight), 'pending': len(pending)})
                    break
                item = pending.pop(0)
                key, views_dir, out_dir = item['key'], item['views_dir'], item['out_dir']
                rec_path = out_dir / RECORD
                if rec_path.exists():
                    err = f'submission record appeared concurrently: {rec_path}'
                    failed.append({'key': key, 'error': err})
                    _batch_emit('BATCH_FAILED', {'key': key, 'error': err})
                    continue
                try:
                    plan = validate_views(views_dir, config)
                except Exception as exc:  # noqa: BLE001
                    failed.append({'key': key, 'error': str(exc)})
                    _batch_emit('BATCH_FAILED', {'key': key, 'error': str(exc)})
                    continue
                out_dir.mkdir(parents=True, exist_ok=True)
                session.set_output_dir(out_dir)
                try:
                    session.open_generator()
                    paths = [(name, Path(plan['views_dir']) / name) for name in plan['uploaded']]
                    form_info = session.prepare_form(paths, plan['slots'], config)
                    cost = session.read_cost()
                    balance = session.read_balance()
                    rb.check_cost('generate', cost, expected)
                    if balance is not None and cost is not None and balance < cost:
                        raise Stop(f'balance {balance} is below the displayed cost {cost}')
                    budget = config.get('budget_credits')
                    if budget is not None and (cost or 0) > budget:
                        raise Stop(f'generate: cost {cost} exceeds budget_credits {budget}')
                    data = _record_data(plan, config)
                    data.update(upload_info=form_info, displayed_cost_credits=cost, balance_start=balance,
                                status='ready_to_submit', ready_at=now())
                    session.screenshot('before_submit')
                    paid_gate.check()
                    record_box = {}

                    def _dispatch():
                        rec = FormyRecord.create(rec_path, data)
                        rec.intent('generate')
                        rec.save('credits_committed', credits_committed=cost)
                        record_box['record'] = rec
                        return session.click_generate(config)

                    outcome = paid_gate.checked_dispatch(_dispatch)
                except GateClosed as exc:
                    gate_reason = str(exc)
                    pending.insert(0, item)
                    _batch_emit('BATCH_GATE_CLOSED', {'reason': gate_reason, 'in_flight': len(in_flight), 'pending': len(pending)})
                    break
                except Stop as exc:
                    stop_submitting = str(exc)
                    pending.insert(0, item)
                    _batch_emit('BATCH_STOP_SUBMITTING', {'reason': stop_submitting, 'in_flight': len(in_flight)})
                    break
                except Exception as exc:  # noqa: BLE001
                    if not rec_path.exists():
                        failed.append({'key': key, 'error': f'submit setup failed: {exc}'})
                        _batch_emit('BATCH_FAILED', {'key': key, 'error': f'submit setup failed: {exc}'})
                        continue
                    stop_submitting = f'{key}: unexpected error after record creation: {exc}'
                    _batch_emit('BATCH_STOP_SUBMITTING', {'reason': stop_submitting, 'in_flight': len(in_flight)})
                    break

                rec = record_box['record']
                rec.save('submission_clicked', status='submission_attempted', submit_clicked_at=now(),
                         request_summary=outcome.get('request_summary'))
                session.screenshot('after_submit')
                ident = outcome.get('generation_uuid')
                if outcome.get('code') == 0 and ident:
                    rec.bind_generation(ident, outcome.get('request_id'))
                    rec.save('submitted', status='submitted', after_submit_at=now(), pending_action=None,
                             queue_position=outcome.get('queue_position'))
                    in_flight.append({'key': key, 'views_dir': views_dir, 'out_dir': out_dir, 'rec': rec,
                                      'uuid': ident.lower(), 'started_t': time.monotonic()})
                    submitted_this_pass += 1
                    _batch_emit('BATCH_SUBMITTED', {'key': key, 'uuid': ident.lower(),
                                                    'queue_position': outcome.get('queue_position'),
                                                    'in_flight': len(in_flight), 'pending': len(pending),
                                                    'balance': balance})
                    # Poll briefly every 2 submits so fast ~2 min generations get collected promptly
                    if submitted_this_pass % 2 == 0 and len(in_flight) >= 2:
                        poll_once()
                else:
                    # Check whether the server explicitly refused concurrency with 0 credits deducted
                    bal_after = session.read_balance()
                    explicit_refusal = (outcome.get('code') not in (None, 0) and len(in_flight) >= 1
                                        and balance is not None and bal_after is not None
                                        and float(bal_after) == float(balance))
                    if explicit_refusal:
                        rec.save('rate_limited', status='rate_limited', after_submit_at=now(), pending_action=None,
                                 response_summary={k: outcome.get(k) for k in ('code', 'message', 'error')})
                        archived = rec_path.with_name(f'studio_submission.rate_limited_{int(time.time())}.json')
                        os.replace(rec_path, archived)
                        pending.insert(0, item)
                        effective_parallel = max(1, len(in_flight))
                        _batch_emit('BATCH_CAP', {'key': key, 'capped_parallel': effective_parallel,
                                                  'message': outcome.get('message') or outcome.get('error')})
                        break
                    rec.save('needs_review', status='submission_needs_review', after_submit_at=now(),
                             response_summary={k: outcome.get(k) for k in ('code', 'message', 'error')})
                    err = (f'Generate was clicked for {key} but no generation id came back '
                           f'({outcome.get("message") or outcome.get("error") or "no response"}); inspect {rec_path}')
                    failed.append({'key': key, 'error': err})
                    _batch_emit('BATCH_FAILED', {'key': key, 'error': err})
                    stop_submitting = err
                    break

            if not in_flight:
                break
            finished_any = poll_once()
            if in_flight and not (finished_any and pending and len(in_flight) < effective_parallel and not gate_reason and not stop_submitting):
                time.sleep(poll_s)

    summary = {'exported': exported, 'failed': failed, 'pending': [p['key'] for p in pending],
               'gate_closed': gate_reason, 'stopped': stop_submitting, 'effective_parallel': effective_parallel}
    _batch_emit('BATCH_DONE', summary)
    if gate_reason and not exported and pending:
        raise GateClosed(gate_reason)
    if stop_submitting and not exported:
        raise Stop(stop_submitting)
    return summary


def preview(out_dir, *, views_dir=None, config=None, session_factory=None):
    """Read-only: sign-in, balance, the form (with the views when given) and the displayed Generate cost.
    Never creates a submission record and never clicks Generate. Writes preview.json + screenshots."""
    config = config or load_config()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    session_factory = session_factory or (lambda: PlaywrightFormy3d(config, out_dir))
    info = {'at': now()}
    with session_factory() as session:
        session.require_signed_in()
        info['balance'] = session.read_balance()
        session.open_generator()
        info['model_chip'] = session.model_chip_text()
        if views_dir:
            plan = validate_views(views_dir, config)
            paths = [(name, Path(plan['views_dir']) / name) for name in plan['uploaded']]
            info['form'] = session.prepare_form(paths, plan['slots'], config)
            info['displayed_cost_credits'] = session.read_cost()
        session.screenshot('preview')
    atomic_json(out_dir / 'preview.json', info)
    return info


def inspect_only(out_dir, *, config=None, session_factory=None):
    """Read-only: look the recorded generation up in My 3D Models and note its server state."""
    config = config or load_config()
    out_dir = Path(out_dir)
    record = FormyRecord(out_dir / RECORD)
    if not record.data.get('generation_uuid'):
        return record.data
    session_factory = session_factory or (lambda: PlaywrightFormy3d(config, out_dir))
    with session_factory() as session:
        session.require_signed_in()
        generation = session.find_generation(record.data['generation_uuid'])
        record.save('inspected', last_observation={
            'found': generation is not None, 'status': (generation or {}).get('status'),
            'credits_consumed': (generation or {}).get('credits_consumed')})
    return record.data


# --------------------------------------------------------------------------- browser (live selectors, paid path unverified)

class PlaywrightFormy3d:
    """Playwright Firefox session on a private X display. Read-only steps and form filling were verified live
    (2026-10-23); click_generate and the status handling are UNVERIFIED and fail closed."""

    def __init__(self, config, out_dir, *, show_window=False):
        self.config, self.out, self.show_window = config, Path(out_dir), bool(show_window)
        self.downloads = self.out / 'downloads'
        self.playwright = self.ctx = self.page = self._lock_file = None
        self.last_request = None
        self.last_straighten = None

    # -- lifecycle
    def __enter__(self):
        from playwright.sync_api import sync_playwright
        import formy3d_cookies
        sys.path.insert(0, str(ROOT / 'tools'))
        from hidden_display import hidden_display
        self.out.mkdir(parents=True, exist_ok=True)
        self.downloads.mkdir(parents=True, exist_ok=True)
        # Windows: no private X display, so automated runs use headless Firefox (PIPELINE_SHOW_WINDOWS=1 or login shows it).
        # Linux: headful on a private Xvfb display (never headless, never minimised).
        headless = (sys.platform == 'win32' and not self.show_window and os.environ.get('PIPELINE_SHOW_WINDOWS') != '1')
        display = None if (headless or self.show_window) else hidden_display()
        env = {**os.environ, 'DISPLAY': display} if display else None
        profile = Path(os.path.expanduser(self.config.get('profile_dir', '~/.local/share/formy3d-playwright-firefox')))
        profile.parent.mkdir(parents=True, exist_ok=True)
        lock_path = profile.with_name(profile.name + '.lock')
        self._lock_file = open(lock_path, 'a+b')
        try:
            lock_nonblocking(self._lock_file)
        except OSError:
            self._lock_file.close()
            self._lock_file = None
            raise Stop(f'formy3d Firefox profile is busy (lock held: {lock_path}); wait for the other run or close the login window') from None
        self.playwright = sync_playwright().start()
        try:
            self.ctx = self.playwright.firefox.launch_persistent_context(
                str(profile), headless=headless, viewport={'width': 1440, 'height': 1000}, accept_downloads=True,
                **({'env': env} if env else {}))
            try:
                cookies = formy3d_cookies.firefox_cookies_any()
                if cookies:
                    self.ctx.add_cookies(cookies)
            except FileNotFoundError as exc:
                if sys.platform != 'win32' or os.environ.get('FORMY3D_FIREFOX_PROFILE'):
                    raise Stop(str(exc)) from None
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self.ctx:
                self.ctx.close()
        finally:
            try:
                if self.playwright:
                    self.playwright.stop()
            finally:
                if self._lock_file:
                    try:
                        self._lock_file.close()
                    except OSError:
                        pass
                self.ctx = self.playwright = self._lock_file = None

    # -- helpers
    def set_output_dir(self, out_dir):
        self.out = Path(out_dir)
        self.downloads = self.out / 'downloads'
        self.out.mkdir(parents=True, exist_ok=True)
        self.downloads.mkdir(parents=True, exist_ok=True)
        self.last_straighten = None

    def screenshot(self, label):
        self.page.screenshot(path=str(self.out / f'{label}.png'))

    def _post_json(self, path):
        response = self.ctx.request.post(self.config['site'] + path, headers={'Content-Type': 'application/json'})
        if response.status != 200:
            raise Stop(f'POST {path} answered HTTP {response.status}')
        return response.json()

    def require_signed_in(self):
        """GET /api/auth/session has a `user` only for a valid session (verified live)."""
        self.page.goto(self.config['site'] + '/my-models', wait_until='domcontentloaded', timeout=60000)
        time.sleep(3)
        session = self.ctx.request.get(self.config['site'] + '/api/auth/session').json()
        if not (isinstance(session, dict) and session.get('user')):
            self.screenshot('signed_out')
            raise Stop('formy3d profile is signed out; sign in via `tools\\formy3d_pipeline\\login.cmd` '
                       '(or sign in to formy3d.com in ordinary Firefox) and run again')

    def read_balance(self):
        """left_credits from POST /api/get-user-credits (verified live); None when it cannot be read."""
        try:
            return self._post_json('/api/get-user-credits')['data']['left_credits']
        except (Stop, KeyError, TypeError, ValueError):
            return None

    # -- form
    def open_generator(self):
        page = self.page
        page.goto(self.config['generator_url'], wait_until='domcontentloaded', timeout=60000)
        page.locator(f'[data-model-family={self.config["model_family"]}]').first.wait_for(timeout=30000)
        time.sleep(2)
        chip = self.model_chip_text()
        if self.config['model_version_label'].lower() not in chip.lower():
            self.screenshot('model_not_h31')
            raise Stop(f'Tripo chip reads {chip!r}, expected {self.config["model_version_label"]}; refusing to continue')

    def model_chip_text(self):
        return ' '.join(self.page.locator(f'[data-model-family={self.config["model_family"]}]').first.inner_text().split())

    def _slot_locator(self, label):
        return self.page.locator('div.space-y-2').filter(
            has=self.page.locator('label', has_text=label)).locator('input[type=file]').first

    def _slot_has_image(self, label):
        return self.page.locator('div.space-y-2').filter(has=self.page.locator('label', has_text=label)) \
            .locator('img').count() > 0

    def _controls(self):
        """Labels of the select triggers and switches inside #controls, in DOM order."""
        return self.page.evaluate("""() => {
            const label = e => (e.parentElement ? e.parentElement.innerText : '');
            const root = document.querySelector('#controls');
            const pick = sel => [...root.querySelectorAll(sel)].map(e => label(e));
            return {selects: pick('button[role=combobox]'), switches: pick('button[role=switch]')};
        }""")

    def _ensure_settings_open(self):
        page = self.page
        if page.locator('#controls button[role=combobox]').count() == 0:
            page.locator('#controls').get_by_text('Settings', exact=True).first.click()
            time.sleep(1.5)
        if page.locator('#controls button[role=combobox]').count() == 0:
            self.screenshot('settings_missing')
            raise Stop('Settings panel did not open')

    def _choose(self, index, option):
        page = self.page
        trigger = page.locator('#controls button[role=combobox]').nth(index)
        if trigger.inner_text().strip().lower() == option.lower():
            return
        trigger.click()
        time.sleep(.6)
        page.get_by_role('option', name=option, exact=True).click()
        time.sleep(1.2)
        if trigger.inner_text().strip().lower() != option.lower():
            self.screenshot('select_failed')
            raise Stop(f'Select did not change to {option!r} (reads {trigger.inner_text().strip()!r})')

    def _switch(self, index, wanted):
        switch = self.page.locator('#controls button[role=switch]').nth(index)
        if (switch.get_attribute('aria-checked') == 'true') != wanted:
            switch.click()
            time.sleep(1.2)
        if (switch.get_attribute('aria-checked') == 'true') != wanted:
            self.screenshot('switch_failed')
            raise Stop(f'Switch {index} did not become {wanted}')

    def prepare_form(self, paths, slots, config):
        """Tripo H3.1 -> Multi Images (or Single), upload the views by slot label, set Texture / Geometry / PBR / Quad,
        verify every value by reading it back. Nothing here spends credits."""
        page = self.page
        info = {'multi_view': bool(config.get('multi_view')), 'slots': {}}
        page.get_by_text('Multi Images' if config.get('multi_view') else 'Single Image', exact=True).first.click()
        time.sleep(1.5)
        if config.get('multi_view'):
            for name, path in paths:
                label = slots[name]
                self._slot_locator(label).set_input_files(str(path))
                time.sleep(3)
                if not self._slot_has_image(label):
                    self.screenshot('upload_failed')
                    raise Stop(f'{name} did not appear in the {label} slot')
                info['slots'][label] = name
        else:
            page.locator('input[type=file]').first.set_input_files(str(paths[0][1]))
            time.sleep(4)
            info['slots']['single'] = paths[0][0]
        self._ensure_settings_open()
        controls = self._controls()
        want_selects = ['Texture', 'Geometry Quality']
        got = [label_of(t) for t in controls['selects']]
        if got[:2] != want_selects:
            self.screenshot('controls_unexpected')
            raise Stop(f'Select controls read {got}, expected {want_selects}; the page layout changed')
        switches = [label_of(t) for t in controls['switches']]
        if switches[:2] != ['PBR', 'Quad Mesh']:
            self.screenshot('controls_unexpected')
            raise Stop(f'Switches read {switches}, expected [PBR, Quad Mesh]; the page layout changed')
        self._choose(0, config['texture'])
        self._choose(1, config['geometry_quality'])
        self._switch(0, bool(config.get('pbr')))
        self._switch(1, bool(config.get('quad')))
        info['read_back'] = {'texture': self.page.locator('#controls button[role=combobox]').nth(0).inner_text().strip(),
                             'geometry_quality': self.page.locator('#controls button[role=combobox]').nth(1).inner_text().strip(),
                             'pbr': self.page.locator('#controls button[role=switch]').nth(0).get_attribute('aria-checked'),
                             'quad': self.page.locator('#controls button[role=switch]').nth(1).get_attribute('aria-checked')}
        return info

    def _generate_button(self):
        return self.page.get_by_role('button', name=re.compile('Generate 3D Model')).first

    def read_cost(self):
        """The credit price on the Generate button once it has settled (two equal reads)."""
        last, deadline = None, time.monotonic() + 20
        while time.monotonic() < deadline:
            cost = parse_generate_cost(self._generate_button().inner_text())
            if cost is not None and cost == last:
                return cost
            last = cost
            time.sleep(1.5)
        return last

    # -- the paid click (UNVERIFIED)
    def click_generate(self, config):
        """Click Generate once; the POST /api/demo/gen-3d it sends is checked first and its response parsed."""
        page = self.page
        pattern = re.compile(r'/api/demo/gen-3d(\?.*)?$')
        problems = []

        def guard(route):
            request = route.request
            try:
                payload = json.loads(request.post_data or '{}')
            except ValueError:
                payload = None
            self.last_request = summarize_request(payload if isinstance(payload, dict) else {})
            found = check_request(payload, config) if config.get('request_guard', True) else []
            if found:
                problems.extend(found)
                route.abort()
            else:
                route.continue_()

        page.route(pattern, guard)
        try:
            with page.expect_response(lambda r: pattern.search(r.url) is not None and r.request.method == 'POST',
                                      timeout=120000) as waiting:
                self._generate_button().click()
            body = waiting.value.json()
        except Exception as exc:  # noqa: BLE001  a timeout/abort: the intent is already recorded, never click again
            if problems:
                raise Stop('request guard aborted Generate (nothing was sent): ' + '; '.join(problems))
            return {'code': None, 'error': str(exc)[:300], 'request_summary': self.last_request}
        finally:
            page.unroute(pattern, guard)
        data = body.get('data') or {}
        return {'code': body.get('code'), 'message': body.get('message'), 'request_id': data.get('requestId'),
                'generation_uuid': data.get('generation_uuid'), 'queue_position': data.get('queuePosition'),
                'request_summary': self.last_request}

    # -- collect
    def _generations(self):
        return self._post_json('/api/get-user-generations')['data']['generations']

    def list_generations(self):
        return self._generations()

    def find_generation(self, generation_uuid):
        for generation in self._generations():
            if str(generation.get('uuid')).lower() == generation_uuid.lower():
                return generation
        return None

    def wait_generation(self, generation_uuid, timeout_s, interval_s):
        deadline = time.monotonic() + timeout_s
        failed = {'failed', 'error', 'cancelled', 'canceled'}
        while time.monotonic() < deadline:
            generation = self.find_generation(generation_uuid)
            status = str((generation or {}).get('status', '')).lower()
            if generation and status == 'completed':
                return generation
            if generation and status in failed:
                raise Stop(f'generation {generation_uuid} ended as {status!r}: {generation.get("error_message")}')
            time.sleep(interval_s)
        raise TimeoutError('Generation did not finish; the saved record can be collected again later')

    def download_glb(self, url, generation_uuid):
        target = self.downloads.parent.resolve() / f'glb_{generation_uuid}.glb'
        if target.exists():
            raise FileExistsError(f'Export destination exists: {target}')
        timeout = self.config.get('download_timeout_s', 600) * 1000
        response = self.ctx.request.get(url, timeout=timeout)
        if response.status != 200:             # fall back to the site's own asset proxy
            from urllib.parse import quote
            response = self.ctx.request.get(f'{self.config["site"]}/api/proxy/glb-remote?url={quote(url, safe="")}',
                                            timeout=timeout)
        if response.status != 200:
            raise Stop(f'GLB download answered HTTP {response.status}')
        body = response.body()
        if body[:4] != b'glTF':
            raise Stop('downloaded file is not a binary glTF')
        yaw = float(self.config.get('export_yaw_deg', -90))
        if yaw:
            body = rotate_glb_y(body, yaw)
        target.write_bytes(body)
        if self.config.get('auto_straighten_yaw', True):
            self.last_straighten = straighten_glb_file(target)
        return target


def login(config=None):
    """Open NORMAL, un-automated Firefox (no Playwright/Marionette attached, so Google Sign-In works) on a
    dedicated login profile (`~/.local/share/formy3d-login-firefox`). After signing in and closing Firefox,
    `formy3d_cookies.py` copies only the formy3d.com session cookies into the headless Playwright runner."""
    import subprocess
    import formy3d_cookies
    import native_browser
    config = config or load_config()
    firefox = native_browser.FIREFOX
    if not firefox:
        raise Stop('Normal Firefox executable not found; install Firefox or set HYPER3D_FIREFOX to firefox.exe')
    profile = formy3d_cookies.LOGIN_PROFILE
    profile.mkdir(parents=True, exist_ok=True)
    url = config['site'] + '/my-models'
    print(f'Opening normal Firefox (no automation attached) to {url}.', flush=True)
    print('Sign in to formy3d.com, then close that Firefox window.', flush=True)
    flags = ['-no-remote', '-profile'] if sys.platform == 'win32' else ['--no-remote', '--profile']
    code = subprocess.call([firefox, *flags, str(profile), url])
    cookies = formy3d_cookies.firefox_cookies(profile)
    return {'status': 'login_window_closed', 'exit_code': code, 'cookies': formy3d_cookies.cookie_names(cookies)}


# --------------------------------------------------------------------------- CLI

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('submit')
    p.add_argument('views_dir')
    p.add_argument('out_dir')
    p.add_argument('--dry-run', action='store_true', help='fill the form, screenshot, never press Generate')
    p.add_argument('--allow-paid', action='store_true')
    p.add_argument('--expect-cost', type=float, metavar='N')
    p = sub.add_parser('collect')
    p.add_argument('out_dir')
    p = sub.add_parser('batch', help='pipelined parallel submit + collect for a JSON spec of modules')
    p.add_argument('spec_json')
    p.add_argument('--parallel', type=int, default=4)
    p.add_argument('--allow-paid', action='store_true')
    p.add_argument('--expect-cost', type=float, metavar='N')
    p = sub.add_parser('preview', help='read-only: sign-in, balance, form and displayed cost')
    p.add_argument('out_dir')
    p.add_argument('--views', metavar='DIR')
    p = sub.add_parser('inspect')
    p.add_argument('out_dir')
    p = sub.add_parser('bind')
    p.add_argument('out_dir')
    p.add_argument('generation_uuid')
    sub.add_parser('login', help='open visible Firefox on the formy3d profile to sign in')
    args = parser.parse_args(argv)
    try:
        if args.command == 'submit':
            cost = None if args.expect_cost is None else (int(args.expect_cost) if args.expect_cost.is_integer() else args.expect_cost)
            result = submit(args.views_dir, args.out_dir, dry_run=args.dry_run, allow_paid=args.allow_paid,
                            expect_cost=cost)
        elif args.command == 'collect':
            result = collect(args.out_dir)
        elif args.command == 'batch':
            spec = json.loads(Path(args.spec_json).read_text(encoding='utf-8-sig'))
            cost = None if args.expect_cost is None else (int(args.expect_cost) if args.expect_cost.is_integer() else args.expect_cost)
            result = batch(spec.get('modules') or [], parallel=args.parallel or spec.get('parallel', 4),
                           allow_paid=args.allow_paid, expect_cost=cost)
        elif args.command == 'preview':
            result = preview(args.out_dir, views_dir=args.views)
        elif args.command == 'inspect':
            result = inspect_only(args.out_dir)
        elif args.command == 'login':
            result = login()
        else:
            record = FormyRecord(Path(args.out_dir) / RECORD)
            record.bind_generation(args.generation_uuid)
            result = record.data
    except GateClosed as exc:
        print(f'PAID GATE CLOSED: {exc}', file=sys.stderr)
        raise SystemExit(EXIT_GATE_CLOSED)
    except Stop as exc:
        print(f'STOPPED: {exc}', file=sys.stderr)
        raise SystemExit(3)
    keys = ('status', 'stage', 'generation_uuid', 'project_id', 'displayed_cost_credits', 'balance', 'model_chip', 'cookies')
    print(json.dumps({k: result.get(k) for k in keys if k in result}
                     | ({'exports': result['exports']} if 'exports' in result else {}), indent=2, default=str))


if __name__ == '__main__':
    main()
