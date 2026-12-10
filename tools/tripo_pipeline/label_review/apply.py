"""Write a label review's result into the app as label edits (user request 2026-11-27).

The review starts from the Lips tool at strength 100 (suspects.py basis); an agent judged the patches in decisions.json
([{patch, decision: keep|recolour|revert|partial, role, confidence, reason}]; `partial` = only part of the patch is wrong, described in
`reason`: nothing is changed, the patch is listed under `partial` in applied.json for a person to fix). The edits written are:
    final = basis (Lips@100 changes) - Lips patches the agent reverted + the agent's recolours, then the user's own saved edits on top
            (a face the user edited is never changed: their edits always win),
stored as `faces` = every face whose final role differs from the GLB's own, plus a `lips` entry (strength 100, applied = Lips faces that
keep the Lips role, rejected = Lips faces the agent reverted) so the 3D modal shows it, the user's marks, and (default) marks on the faces
the agent changed with confidence below --mark-below so the user can find the uncertain ones. The edits file has no reason field: every
agent-changed face's reason goes to the sidecar applied.json in the review folder.

Through the running app only (GET / POST /api/v2/label_edits, tools/preview/v2/paint_labels.py), which checks the GLB hash, the job, the
set lock and that nobody saved in between. DRY RUN by default (writes applied.json with "posted": false); --apply posts.

    python -X utf8 tools/tripo_pipeline/label_review/apply.py <review dir> [--decisions decisions.json] [--apply] [--mark-below 0.5]
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse
import urllib.request

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common as C  # noqa: E402
from common import lr  # noqa: E402

# LABEL_REVIEW_APP: another app server than the live one (full_pass.py sets it for every step it starts; a dev / test server)
APP = os.environ.get('LABEL_REVIEW_APP') or 'http://127.0.0.1:8765'


# ------------------------------------------------------------------------------------------------------------------ decisions
def load_decisions(path: Path) -> list[dict]:
    dec = json.loads(Path(path).read_text(encoding='utf-8'))
    if isinstance(dec, dict):
        dec = dec.get('decisions', [])
    if not isinstance(dec, list):
        raise ValueError(f'{path}: expected a list of decisions')
    return dec


def decision_role(pt: dict, d: dict):
    """The single role a decision gives the whole patch (None = keep; 'revert' gives each face its role before Lips -> '<before>')."""
    kind = str(d.get('decision', 'keep')).lower()
    if kind == 'keep' or kind.startswith('partial'):      # partial: only some faces are wrong -> flagged, nothing changed
        return None
    if kind == 'revert':
        return '<before>'
    role = d.get('role')
    if pt.get('lips') and role == pt['lips'].get('from'):
        return '<before>'                       # recolouring a Lips patch to its old role = revert (face by face)
    return role


def decide(sj: dict, start: np.ndarray, dec: list[dict], before: np.ndarray | None = None) -> tuple[np.ndarray, list[dict]]:
    """(labels after the decisions, [{face, from, to, patch, decision, confidence, reason}]) starting from the basis `start`."""
    by_id = {d['patch']: d for d in sj['patches']}
    out = start.copy()
    changes = []
    for d in dec:
        pt = by_id.get(d.get('patch'))
        if pt is None:
            continue
        role = decision_role(pt, d)
        if role is None:
            continue
        for i in pt['faces']:
            new = (before[i] if before is not None else start[i]) if role == '<before>' else role
            if new != out[i]:
                changes.append({'face': int(i), 'from': str(out[i]), 'to': str(new), 'patch': pt['patch'],
                                'decision': str(d.get('decision')), 'confidence': d.get('confidence'), 'reason': d.get('reason', '')})
                out[i] = new
    return out, changes


# ------------------------------------------------------------------------------------------------------------------------ app
def _get(url: str, timeout=30):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def app_edits(sj: dict, app: str = APP) -> dict:
    q = urllib.parse.urlencode({'id': f"set:{sj.get('app_set') or sj['set']}", 'race': sj['race'], 'module': sj['module'], 'lod': sj['lod']})
    return json.loads(_get(f'{app}/api/v2/label_edits?{q}'))


def app_token(app: str = APP) -> str:
    html = _get(f'{app}/').decode('utf-8', 'replace')
    m = re.search(r'<meta\s+name="v2-token"\s+content="([^"]+)"', html)
    if not m:
        raise RuntimeError('no v2-token in the app page')
    return m.group(1)


def post_edits(body: dict, app: str = APP) -> dict:
    req = urllib.request.Request(f'{app}/api/v2/label_edits', data=json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json', 'X-Token': app_token(app), 'Origin': app})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'POST refused ({e.code}): {e.read().decode("utf-8", "replace")[:500]}') from None


# ---------------------------------------------------------------------------------------------------------------------- build
def build(review_dir: Path, decisions: Path | None, app: str = APP, mark_below: float = 0.5, force: bool = False,
          mark_partial: bool = False) -> tuple[dict, dict]:
    """(POST body, applied.json record) for a review folder, against the app's current edits. `mark_partial`: the faces of the patches the
    agent answered `partial` (nothing changed there) are added to the marks, so the user finds them in the 3D modal."""
    review_dir = Path(review_dir)
    sj = json.loads((review_dir / 'suspects.json').read_text(encoding='utf-8'))
    z = np.load(review_dir / 'face_scores.npz')
    basis = z['labels'].astype(object)
    before = z['labels_before_lips'].astype(object) if 'labels_before_lips' in z.files else basis.copy()
    dpath = Path(decisions) if decisions else review_dir / 'decisions.json'
    dec = load_decisions(dpath) if dpath.is_file() else None
    if dec is None and not force:
        raise SystemExit(f'{dpath}: no decisions (use --force to write the Lips@100 changes alone)')
    cur = app_edits(sj, app)
    problems = []
    if cur.get('source_sha256') != sj.get('source_sha256'):
        problems.append(f"the GLB changed since the review ({str(sj.get('source_sha256'))[:12]} reviewed, {str(cur.get('source_sha256'))[:12]} now)")
    if cur.get('faces') != sj['face_count']:
        problems.append(f"face count {cur.get('faces')} != reviewed {sj['face_count']}")
    if cur.get('job') != sj['job']:
        problems.append(f"the conversion changed (job {cur.get('job')} now, {sj['job']} reviewed)")
    if cur.get('locked'):
        problems.append('the set is approved (locked)')
    if problems:
        raise SystemExit('refusing: ' + '; '.join(problems))
    rec = cur.get('edits') if isinstance(cur.get('edits'), dict) and 'error' not in cur.get('edits') else None
    user_faces = {int(k): v for k, v in ((rec or {}).get('faces') or {}).items()}
    prev = review_dir / 'applied.json'
    if prev.is_file() and not force:
        old = json.loads(prev.read_text(encoding='utf-8'))
        if old.get('posted') and old.get('response', {}).get('updated_at') == (rec or {}).get('updated_at'):
            raise SystemExit(f'{prev}: this review was already applied (edits {old["response"]["updated_at"]}); --force to apply again')
    _, _, orig = lr.read_glb(Path(sj['glb']))
    agent, changes = decide(sj, basis, dec or [], before)
    final = agent.copy()
    for i, r in user_faces.items():           # the user's own edits always win
        final[i] = r
    changes = [c for c in changes if c['face'] not in user_faces]
    roles = cur.get('roles') or []
    bad = sorted({str(final[i]) for i in range(len(final)) if final[i] != orig[i] and final[i] not in roles and i not in user_faces})   # (the user's own faces go back as they are, `remove` included)
    if bad:
        raise SystemExit(f'refusing: roles {bad} are not assignable here (roles: {roles})')
    faces = {str(i): str(final[i]) for i in range(len(final)) if final[i] != orig[i]}
    lips_faces = [int(i) for i in sj.get('lips_applied', [])]
    applied = sorted(i for i in lips_faces if i not in user_faces and final[i] == basis[i])
    rejected = sorted(i for i in lips_faces if i not in user_faces and final[i] == before[i])
    now = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    lips = list((rec or {}).get('lips') or [])
    if lips_faces:
        lips.append({'strength': sj.get('lips_strength') or 100, 'applied': applied, 'rejected': rejected, 'at': now})
    marks = set(int(i) for i in (rec or {}).get('marks') or [])
    if mark_below > 0:
        marks |= {c['face'] for c in changes if c['confidence'] is not None and float(c['confidence']) < mark_below}
    if mark_partial:
        partial_ids = {d.get('patch') for d in dec or [] if str(d.get('decision', '')).lower().startswith('partial')}
        marks |= {int(i) for p in sj['patches'] if p['patch'] in partial_ids for i in p['faces']}
    body = {'id': f"set:{sj.get('app_set') or sj['set']}", 'race': sj['race'], 'module': sj['module'], 'lod': sj['lod'], 'job': sj['job'],
            'source_sha256': cur['source_sha256'], 'base_updated_at': (rec or {}).get('updated_at'), 'face_count': cur['faces'],
            'faces': faces, 'marks': sorted(marks)}
    if lips:
        body['lips'] = lips
    by_patch = Counter(c['patch'] for c in changes)
    record = {'review_dir': str(review_dir), 'decisions': str(dpath) if dec is not None else None, 'at': now, 'posted': False,
              'base_updated_at': body['base_updated_at'], 'user_edited_faces': len(user_faces),
              'faces_in_edits': len(faces), 'lips_applied': len(applied), 'lips_reverted': len(rejected),
              'agent_changed_faces': len(changes), 'agent_changed_patches': len(by_patch), 'marked': len(marks),
              'decisions_summary': dict(Counter(str(d.get('decision')) for d in dec or [])),
              'partial': [{'patch': d.get('patch'), 'faces': next((p['faces'] for p in sj['patches'] if p['patch'] == d.get('patch')), []),
                           'reason': d.get('reason', ''), 'confidence': d.get('confidence')}
                          for d in dec or [] if str(d.get('decision', '')).lower().startswith('partial')],
              'changes': changes}
    return body, record


def build_v2(work_dir: Path, app: str = APP, force: bool = False) -> tuple[dict, dict]:
    """Build (POST body, applied_v2.json record) from Phase-3 `decisions_v2.json`, checking GLB hash,
    job, lock, and preserving every face the user edited."""
    work_dir = Path(work_dir)
    dpath = work_dir / 'decisions_v2.json'
    if not dpath.is_file():
        raise SystemExit(f'{dpath}: missing decisions_v2.json (run agent_tool.py finalize first)')
    dec = json.loads(dpath.read_text(encoding='utf-8-sig'))
    sj = {'set': dec['set'], 'job': dec['job'], 'race': dec['race'], 'module': dec['module'], 'lod': dec['lod']}
    cur = app_edits(sj, app)
    problems = []
    if cur.get('source_sha256') != dec.get('source_sha256'):
        problems.append('the GLB changed since agent_tool init')
    if cur.get('faces') != dec.get('face_count'):
        problems.append(f"face count {cur.get('faces')} != {dec.get('face_count')}")
    if cur.get('job') != dec.get('job'):
        problems.append(f"job changed ({cur.get('job')} != {dec.get('job')})")
    if cur.get('locked'):
        problems.append('the set is approved (locked)')
    if problems:
        raise SystemExit('refusing: ' + '; '.join(problems))
    rec = cur.get('edits') if isinstance(cur.get('edits'), dict) and 'error' not in cur.get('edits') else None
    user_faces = {int(k): v for k, v in ((rec or {}).get('faces') or {}).items()}
    allowed = set(cur.get('roles') or [])
    merged = {str(k): v for k, v in user_faces.items()}
    added = 0
    for k, role in (dec.get('faces') or {}).items():
        fi = int(k)
        if fi in user_faces:
            continue
        if role not in allowed:
            raise SystemExit(f'refusing: role {role!r} is not assignable here (roles: {sorted(allowed)})')
        merged[str(fi)] = role
        added += 1
    now = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    body = {
        'id': f"set:{dec['set']}", 'race': dec['race'], 'module': dec['module'], 'lod': dec['lod'], 'job': dec['job'],
        'source_sha256': cur['source_sha256'], 'base_updated_at': (rec or {}).get('updated_at'),
        'face_count': cur['faces'], 'faces': merged, 'marks': sorted(int(i) for i in (rec or {}).get('marks') or []),
    }
    if (rec or {}).get('lips'):
        body['lips'] = rec['lips']
    record = {
        'schema': 2, 'work_dir': str(work_dir), 'decisions': str(dpath), 'at': now, 'posted': False,
        'user_edited_faces': len(user_faces), 'agent_faces_added': added, 'faces_in_edits': len(merged),
        'gnn_applied': len(dec.get('gnn_applied') or []), 'gnn_reverted': len(dec.get('gnn_reverted') or []),
    }
    return body, record


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('review_dir')
    ap.add_argument('--decisions')
    ap.add_argument('--v2', action='store_true', help='apply Phase-3 decisions_v2.json from an agent_tool work dir')
    ap.add_argument('--apply', action='store_true', help='POST to the app (default: dry run)')
    ap.add_argument('--mark-below', type=float, default=0.5, help='mark agent-changed faces with confidence below this (0 = none)')
    ap.add_argument('--force', action='store_true', help='apply without decisions / again')
    ap.add_argument('--mark-partial', action='store_true', help='also mark the faces of the patches answered `partial`')
    ap.add_argument('--app', default=APP)
    a = ap.parse_args(argv)
    rd = Path(a.review_dir).resolve()
    if a.v2:
        body, record = build_v2(rd, a.app, a.force)
        if a.apply:
            record['response'] = post_edits(body, a.app)
            record['posted'] = True
        (rd / ('applied_v2.json' if a.apply else 'applied_v2_dry_run.json')).write_text(json.dumps(record, indent=1), encoding='utf-8')
        print(json.dumps(record, indent=1))
        if not a.apply:
            print('dry run: nothing posted (use --apply)')
        return
    body, record = build(rd, a.decisions, a.app, a.mark_below, a.force, a.mark_partial)
    if a.apply:
        record['response'] = post_edits(body, a.app)
        record['posted'] = True
    (rd / ('applied.json' if a.apply else 'applied_dry_run.json')).write_text(json.dumps(record, indent=1), encoding='utf-8')
    summary = {k: v for k, v in record.items() if k != 'changes'}
    print(json.dumps(summary, indent=1))
    if not a.apply:
        print('dry run: nothing posted (use --apply)')


if __name__ == '__main__':
    main()
