#!/usr/bin/env python3
"""Preview app v2 server (phase 1): loopback HTTP, static web/ app, /files/ + /mfiles/ like serve.py, and /api/v2/*.

    python tools/preview/v2/server.py [--port 8766] [--root <project root>] [--open] [--read-only] [--no-orchestrator] [--manage-services]

`--manage-services` (default OFF) lets this server adopt / start / stop / restart the pipeline services (supervisor, view runner, convert
worker; DESIGN_PHASE4.md A and H). Without it the server never starts, stops or signals any of them, and the Queue tab's `service` op answers
409; everything else (mode, settings, release, view retry, convert reset, balance check) still works.

serve.py is imported as a library (its scans, caches and file rules); the old site it served was retired in phase 6 (this server is the site).
Safety rules (DESIGN.md section 6):
* Every route (index, static, files, API) only answers a `Host` that is loopback (127.0.0.1 / localhost / [::1] on our port) or one of the
  tailnet names found at start (`tailscale status --json`) / listed in `.codex_jobs/_app/settings.json` `allowed_hosts`; anything else
  gets 421. Every POST needs the per-run token (`X-Token`, injected into index.html as <meta name="v2-token">) and an `Origin`, when
  sent, that is http(s) on one of those hosts (403 otherwise).
* Path inputs of /, static, /files/ and /mfiles/ are checked as TEXT first (no `..`, no drive, no UNC, no anchored path, no stream
  names) and only then touch the filesystem; forbidden = 403, a permitted path that does not exist = 404.
* One v2 server per root may write (`.codex_jobs/_app/server.lock`); a second one serves reads only and answers POSTs with 503.
"""
from __future__ import annotations

import argparse
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
import sys
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser

HERE = Path(__file__).resolve().parent
for _p in (HERE.parent, HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import serve  # noqa: E402  (tools/preview/serve.py, used as a library)
import actions  # noqa: E402
import builds  # noqa: E402
import colab_status  # noqa: E402
import catalog  # noqa: E402
import decisions  # noqa: E402
import guard  # noqa: E402
import label_review_lane  # noqa: E402
import paint_labels  # noqa: E402
import modes  # noqa: E402
import orchestrator  # noqa: E402
import progress  # noqa: E402
import run_estimate  # noqa: E402
import settings as app_settings  # noqa: E402
import taskqueue  # noqa: E402

WEB = HERE.parent / 'web'
DEFAULT_ROOT = serve.DEFAULT_ROOT
STATIC_TYPES = {'.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.json': 'application/json',
                '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.map': 'application/json', '.txt': 'text/plain',
                '.woff': 'font/woff', '.woff2': 'font/woff2', '.wasm': 'application/wasm', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}
FILE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.glb')
BODY_LIMIT = 16384
THUMB_LIMIT = 8 * 1024 * 1024
PLACEHOLDER = ('<!doctype html><html><head><meta charset="utf-8"><title>Preview v2</title></head><body>'
               '<p>Preview v2 backend is running. The web app (tools/preview/web/index.html) has not been written yet.</p></body></html>')
META = re.compile(r'<meta\s+name="v2-token"[^>]*>', re.I)
BAD_PATH_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')       # drive letters / alternate streams / wildcards: none belongs in a served path
POST_PATHS = ('/api/v2/action', '/api/v2/lod', '/api/v2/thumbnail', '/api/v2/amount', '/api/v2/shoes', '/api/v2/hands', '/api/v2/hand_fit', '/api/v2/foot_fit', '/api/v2/hand_align', '/api/v2/aligned_mirror', '/api/v2/stitch', '/api/v2/decimate', '/api/v2/queue',
              '/api/v2/label_edits', '/api/v2/mirror', '/api/v2/cut_mesh', '/api/v2/lod_trial')
COMPUTE_POSTS = ('/api/v2/cut_mesh', '/api/v2/lod_trial')   # POSTs that only compute an answer or write scratch trials under experiments/: answered by a read-only server too
SERVICES_OFF = 'service management is off (start the server with --manage-services)'
CREDITS_TTL = 20.0               # seconds a credits snapshot (Hyper3D submission scan) is reused by GET /api/v2/queue
GZIP_MIN_BYTES = 1024            # static / GLB responses larger than this are gzipped when the client sends Accept-Encoding: gzip
GZIP_CACHE_MAX_ENTRIES = 256
GZIP_CACHE_MAX_BYTES = 32 * 1024 * 1024
_GZIP_CACHE: dict[tuple[str, str], bytes] = {}
_GZIP_CACHE_BYTES = [0]
_GZIP_LOCK = threading.Lock()


def _is_compressible(content_type: str) -> bool:
    ct = (content_type or '').split(';', 1)[0].strip().lower()
    return ct.startswith('text/') or ct in ('application/javascript', 'application/json', 'image/svg+xml', 'model/gltf-binary')


def _gzip_cached(raw: bytes, cache_key: tuple[str, str] | None = None) -> bytes:
    if cache_key is not None:
        with _GZIP_LOCK:
            hit = _GZIP_CACHE.get(cache_key)
        if hit is not None:
            return hit
    compressed = gzip.compress(raw, 6)
    if cache_key is not None and len(compressed) <= 8 * 1024 * 1024:
        with _GZIP_LOCK:
            if len(_GZIP_CACHE) >= GZIP_CACHE_MAX_ENTRIES or _GZIP_CACHE_BYTES[0] + len(compressed) > GZIP_CACHE_MAX_BYTES:
                _GZIP_CACHE.clear()
                _GZIP_CACHE_BYTES[0] = 0
            if cache_key not in _GZIP_CACHE:
                _GZIP_CACHE[cache_key] = compressed
                _GZIP_CACHE_BYTES[0] += len(compressed)
    return compressed


# GET /api/v2/layers (user 2026-12-02: switching races in the Aligned dialog took ~5 s per race): catalog.layers_for_race reads the whole
# derivation (catalog.derive_all, reused for only 1 s), so nearly every race switch paid a full derivation. The answer of EVERY race is now
# made from one derivation and reused for LAYERS_TTL seconds while nothing was written through the app (catalog.invalidate, which every
# write and every finished task calls); with catalog.STATE_TTL = 0 nothing is reused.
LAYERS_TTL = 30.0
_LAYERS: dict[tuple[str, str], tuple[float, int, dict]] = {}
_LAYERS_LOCK = threading.Lock()


def layers_cached(root: Path, race: str) -> dict:
    if not catalog.STATE_TTL > 0 or not LAYERS_TTL > 0:
        return catalog.layers_for_race(root, race)
    key = (str(root), race)

    def hit() -> dict | None:
        entry = _LAYERS.get(key)
        return entry[2] if entry and entry[1] == catalog._GEN[0] and time.monotonic() - entry[0] < LAYERS_TTL else None

    if (found := hit()) is not None:
        return found
    with _LAYERS_LOCK:
        if (found := hit()) is not None:
            return found
        gen = catalog._GEN[0]
        races = catalog.derive_all(root)['races']
        if race not in races:
            return catalog.layers_for_race(root, race)         # (raises NotFound)
        made = time.monotonic()
        for other in races:
            _LAYERS[(str(root), other)] = (made, gen, catalog.layers_for_race(root, other))
        return _LAYERS[key][2]


def queue_health(root: Path) -> dict | None:
    """`state.queue_health` (DESIGN_PHASE3.md E5): None while the layer-build queue database is fine, else {ok: false, errors, corrupt, since}
    (the catalog keeps working; the orchestrator keeps the damaged file and rebuilds the queue). A repair is reported once as {ok: true, repaired}."""
    health = taskqueue.for_root(root).health_view()
    if health.get('ok'):
        return {'ok': True, 'repaired': health['repaired']} if health.get('repaired') else None
    return {'ok': False, 'errors': [str(health.get('error'))], 'corrupt': bool(health.get('corrupt')), 'since': health.get('since')}


def inject_token(html: str, token: str) -> str:
    """index.html with `<meta name="v2-token" content="...">` (an existing one is replaced)."""
    tag = f'<meta name="v2-token" content="{token}">'
    if META.search(html):
        return META.sub(tag, html, count=1)
    lower = html.lower()
    for marker, after in (('</head>', False), ('<head>', True)):
        at = lower.find(marker)
        if at >= 0:
            at += len(marker) if after else 0
            return html[:at] + tag + html[at:]
    return tag + html


# ---------------------------------------------------------------------------------------------------------------- hosts

def discover_hosts(root: Path, run=subprocess.run, port: int | None = None) -> list[str]:
    """Extra Host names to accept: this machine's tailnet name(s) (`tailscale status --json`) and `allowed_hosts` of
    `.codex_jobs/_app/settings.json`. A missing tailscale or file just means none."""
    names: list[str] = []
    try:
        out = run(['tailscale', 'status', '--json'], capture_output=True, text=True, timeout=5, check=False)
        me = (json.loads(out.stdout or '{}').get('Self') or {}) if out.returncode == 0 else {}
        names += [str(me.get('DNSName') or '').rstrip('.'), str(me.get('HostName') or '')]
        names += [str(ip) for ip in me.get('TailscaleIPs') or []]
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        pass
    if port is not None:   # `tailscale serve` front-ends that proxy to this server keep their own port in the Host header (found at cut-over)
        try:
            out = run(['tailscale', 'serve', 'status', '--json'], capture_output=True, text=True, timeout=5, check=False)
            web = (json.loads(out.stdout or '{}').get('Web') or {}) if out.returncode == 0 else {}
            for hostport, cfg in web.items():
                for handler in ((cfg or {}).get('Handlers') or {}).values():
                    target = urlsplit(str((handler or {}).get('Proxy') or ''))
                    if target.hostname in ('127.0.0.1', 'localhost', '::1') and target.port == port:
                        names.append(str(hostport))
        except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
            pass
    names += list(app_settings.load(root)['allowed_hosts'])          # settings.load: the only settings reader (DESIGN_PHASE4.md H)
    return sorted({n.strip().lower() for n in names if n and n.strip()})


def host_set(port: int, extra: list[str], bind: str = '127.0.0.1') -> frozenset[str]:
    """Every accepted `Host` header value: loopback on our port, the bind address, and each extra name (with and without the port)."""
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}', f'{bind}:{port}'}
    for name in extra:
        hosts |= {name.lower(), f'{name.lower()}:{port}'}
    return frozenset(hosts)


# ---------------------------------------------------------------------------------------------------------- phase 4 views

def services_view(ctx: dict) -> dict:
    manager = ctx.get('services')
    if manager is None:
        return {'managed': False, 'message': SERVICES_OFF, 'services': {}, 'convert_jobs': None, 'errors': [], 'problems': None}
    return manager.view()


def credits_view(root: Path, ctx: dict) -> dict:
    """credits.snapshot, reused for CREDITS_TTL (the Hyper3D scan walks models/); a read-only server never writes credits.json."""
    import credits
    hit = ctx.get('_credits')
    if hit and time.monotonic() - hit[0] < CREDITS_TTL and hit[1] == credits.read_cache(root).get('tripo'):
        value = hit[2]
    else:
        value = credits.snapshot(root, persist=not ctx.get('read_only'))
        ctx['_credits'] = (time.monotonic(), credits.read_cache(root).get('tripo'), value)
    tripo = ctx.get('tripo')
    return dict(value) | {'check': tripo.view() if tripo else None}


def run_all_estimate(root: Path, credits_now: dict) -> dict:
    """`run_all_estimate` of GET /api/v2/queue: what "Run everything now" would cost (run_estimate.py; the scan runs in the background and is cached,
    this never blocks and never raises: a failure is the `error` field)."""
    try:
        # the credits snapshot is reused for CREDITS_TTL: take the Tripo setting fresh, so a change shows at once
        fresh = dict(credits_now or {}, tripo=dict((credits_now or {}).get('tripo') or {}, mode=app_settings.load(root)['tripo']))
        return run_estimate.get(root, fresh)
    except Exception as exc:  # noqa: BLE001  (display only)
        return {'pending': False, 'error': f'{type(exc).__name__}: {exc}'}


def queue_extras(root: Path, ctx: dict) -> dict:
    """The phase 4 keys of GET /api/v2/queue (DESIGN_PHASE4.md H): services, mode, credits, run_all_estimate, disk, views, conversions, holds,
    settings."""
    races = serve._base_races(root)
    try:
        usage = shutil.disk_usage(root)
        disk = {'free': usage.free, 'total': usage.total, 'path': str(root)}
    except OSError as exc:
        disk = {'free': None, 'total': None, 'error': str(exc)}
    try:
        import services
        hold = services.hold_state(root)
    except Exception as exc:  # noqa: BLE001  (display only)
        hold = {'reason': f'unknown ({type(exc).__name__}: {exc})'}
    credits_now = credits_view(root, ctx)
    return {'services': services_view(ctx), 'mode': modes.snapshot(root), 'credits': credits_now, 'run_all_estimate': run_all_estimate(root, credits_now),
            'disk': disk,
            'views': progress.views_section(root), 'conversions': progress.conversions_section(root),
            'hyper3d_lane': progress.hyper3d_lane_section(root),
            'holds': progress.holds_section(root, lambda prefix: catalog.job_set(prefix, races, root)), 'settings': app_settings.load(root),
            'colab': colab_status.view(root, ctx, app_settings.load(root)),
            'settings_health': app_settings.health(root, reload=False), 'convert_hold': hold}


def status_of(root: Path, ctx: dict) -> dict:
    """`state.status` (DESIGN_PHASE4.md H): the header chip. services_problems is None without --manage-services."""
    manager = ctx.get('services')
    out = progress.status_summary(root, manager.problems() if manager else None, queue_health(root),
                                  scanned=(manager.last_tick is not None) if manager else None)
    manual = modes.manual_pause(root)                           # recheck finding 5: the pause a confirmed monster Run now must echo
    return out | {'pause_id': manual['pause_id'] if manual else None}


# ------------------------------------------------------------------------------------------------------- path containment

def clean_relative(raw: str) -> str | None:
    """The decoded relative path of a URL tail, or None when it is not a plain relative path (traversal, anchored, drive, UNC,
    stream names, control characters, Windows trailing dots/spaces). Pure text: nothing here touches the filesystem."""
    rel = unquote(raw).replace('\\', '/')
    if not rel or BAD_PATH_CHARS.search(rel) or rel.startswith('/'):
        return None
    for part in rel.split('/'):
        if part in ('', '.', '..') or part != part.rstrip(' .'):
            return None
    return rel


def _contained(file: Path, base: Path) -> bool:
    try:
        file.resolve(strict=False).relative_to(base.resolve(strict=True))
    except (ValueError, OSError):
        return False
    return True


def lookup(base: Path, raw: str, suffixes, allow=None) -> tuple[Path | None, int]:
    """(file, 200) | (None, 403 forbidden) | (None, 404 missing) for URL tail `raw` below `base`."""
    rel = clean_relative(raw)
    if rel is None:
        return None, 403
    file = base / rel
    if file.suffix.lower() not in suffixes and not (allow and allow(file)):
        return None, 403
    if not _contained(file, base):
        return None, 403
    if not file.is_file():
        return None, 404
    return file, 200


def _symmap(file: Path) -> bool:
    return file.name in ('symmap.bin', 'symmap.json') and file.parent.name.startswith('lod_') and file.parent.parent.name == 'fitlab'


def files_lookup(root: Path, path: str) -> tuple[Path | None, int]:
    """serve.py's `/files/` rule: image/GLB suffixes (and the fit lab symmetry maps) inside the project root. The bare layers are part of the
    project root too (`<root>/tools/preview/cache/layers/`, phase 3 re-check R13): nothing is ever served from another root."""
    return lookup(root, path.removeprefix('/files/'), FILE_SUFFIXES, _symmap)


def mfiles_lookup(root: Path, path: str) -> tuple[Path | None, int]:
    return lookup(serve.monsters.monsters_root(root), path.removeprefix(serve.monsters.FILE_PREFIX), serve.monsters.SERVED)


def static_lookup(web: Path, path: str) -> tuple[Path | None, int]:
    return lookup(web, path.lstrip('/'), tuple(STATIC_TYPES))


# ------------------------------------------------------------------------------------------------------------- handler

def make_handler(root: Path, token: str, web: Path = WEB, ctx: dict | None = None):
    ctx = ctx if ctx is not None else {'hosts': None, 'read_only': False, 'message': None, 'notes': []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):      # quiet; the old site's actions.jsonl is the audit trail
            pass

        # ------------------------------------------------------------------------------------------------ responses
        def send_json(self, status: int, data: object) -> None:
            raw = json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Vary', 'Accept-Encoding')
            if 'gzip' in (self.headers.get('Accept-Encoding') or '').lower() and len(raw) > 4096:
                body = gzip.compress(raw, 6)
                self.send_header('Content-Encoding', 'gzip')
            else:
                body = raw
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _send_raw(self, body: bytes, content_type: str, cache: str | None = None, etag: str | None = None,
                      gzipped: bool = False, vary: bool = False) -> None:
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            if gzipped:
                self.send_header('Content-Encoding', 'gzip')
            if vary:
                self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            if cache:
                self.send_header('Cache-Control', cache)
            if etag:
                self.send_header('ETag', etag)
            self.end_headers()
            self.wfile.write(body)

        def send_bytes(self, raw: bytes, content_type: str, cache: str | None = None, etag: str | None = None,
                       cache_key: tuple[str, str] | None = None) -> None:
            compressible = _is_compressible(content_type)
            accepts_gzip = 'gzip' in (self.headers.get('Accept-Encoding') or '').lower()
            if compressible and accepts_gzip and len(raw) > GZIP_MIN_BYTES:
                body = _gzip_cached(raw, cache_key)
                self._send_raw(body, content_type, cache, etag, gzipped=True, vary=True)
            else:
                self._send_raw(raw, content_type, cache, etag, gzipped=False, vary=compressible)

        def fail(self, status: int, message: str, **extra) -> None:
            self.send_json(status, {'ok': False, 'error': message} | extra)

        def send_file(self, file: Path, status: int, cache: str | None = None, content_type: str | None = None, revalidate: bool = False) -> None:
            if file is None:
                self.send_error(status)
                return
            ct = content_type or ('model/gltf-binary' if file.suffix.lower() == '.glb' else mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
            compressible = _is_compressible(ct)
            accepts_gzip = 'gzip' in (self.headers.get('Accept-Encoding') or '').lower()
            etag = None
            if revalidate:      # ETag from mtime + size: the browser asks again every time and gets a 304 while the file is unchanged
                try:
                    st = file.stat()
                except OSError:
                    self.send_error(404)
                    return
                etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
                if etag in [t.strip() for t in (self.headers.get('If-None-Match') or '').split(',')]:
                    self.send_response(304)
                    self.send_header('ETag', etag)
                    self.send_header('Cache-Control', cache or 'no-cache')
                    if compressible:
                        self.send_header('Vary', 'Accept-Encoding')
                    self.end_headers()
                    return
                if compressible and accepts_gzip:
                    with _GZIP_LOCK:
                        cached_gz = _GZIP_CACHE.get((str(file), etag))
                    if cached_gz is not None:
                        self._send_raw(cached_gz, ct, cache, etag, gzipped=True, vary=True)
                        return
            try:
                data = file.read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_bytes(data, ct, cache, etag, cache_key=(str(file), etag) if etag else None)

        # ------------------------------------------------------------------------------------------------- host / origin
        def host_ok(self) -> bool:
            hosts = ctx.get('hosts')
            return hosts is None or (self.headers.get('Host') or '').strip().lower() in hosts

        def origin_ok(self) -> bool:
            origin = self.headers.get('Origin')
            if origin is None:
                return True
            split = urlsplit(origin)
            hosts = ctx.get('hosts')
            return split.scheme in ('http', 'https') and bool(split.netloc) and (hosts is None or split.netloc.lower() in hosts)

        # ------------------------------------------------------------------------------------------------------ GET
        def do_GET(self) -> None:
            if not self.host_ok():
                self.send_error(421, 'Unknown host')
                return
            split = urlsplit(self.path)
            path, query = split.path, parse_qs(split.query)
            if path in ('/', '/index.html'):
                index = web / 'index.html'
                if not os.path.lexists(index):
                    html = PLACEHOLDER
                else:
                    file, _status = static_lookup(web, 'index.html')      # the same containment check as every other static file
                    if file is None:
                        self.send_error(404)
                        return
                    html = file.read_text(encoding='utf-8')
                self.send_bytes(inject_token(html, token).encode(), 'text/html; charset=utf-8', 'no-store')
            elif path == '/api/v2/state':
                data = dict(catalog.state(root))
                data['server'] = {'read_only': bool(ctx.get('read_only')), 'message': ctx.get('message'), 'notes': list(ctx.get('notes') or []),
                                  'orchestrator': bool(ctx.get('orchestrator')), 'manage_services': bool(ctx.get('services')), 'pid': os.getpid()}
                data['queue_health'] = queue_health(root)
                data['status'] = status_of(root, ctx)
                self.send_json(200, data)
            elif path == '/api/v2/layers':
                try:
                    self.send_json(200, layers_cached(root, (query.get('race') or [''])[0]))
                except catalog.NotFound as exc:
                    self.fail(404, str(exc))
            elif path == '/api/v2/queue':
                self.send_json(200, orchestrator.queue_state(root, bool(ctx.get('orchestrator'))) | queue_extras(root, ctx))
            elif path == '/api/v2/item':
                try:
                    item_id = (query.get('id') or [''])[0]
                    if (query.get('backup') or [''])[0].lower() in ('1', 'true', 'yes'):
                        self.send_json(200, catalog.item_backup(root, item_id))
                    else:
                        if (query.get('refresh') or [''])[0].lower() in ('1', 'true', 'yes'):
                            if item_id.startswith('set:'):
                                catalog.invalidate_sets(root, [serve.safe_name(item_id.removeprefix('set:'))])
                            else:
                                catalog.invalidate()
                        self.send_json(200, catalog.item(root, item_id))
                except catalog.NotFound as exc:
                    self.fail(404, str(exc))
                except (ValueError, OSError) as exc:
                    self.fail(400, str(exc))
            elif path == '/api/v2/label_review':         # the set's label review: lane status + its summary file (label_review_lane.py)
                try:
                    self.send_json(200, label_review_lane.view(root, (query.get('id') or [''])[0]))
                except catalog.NotFound as exc:
                    self.fail(404, str(exc))
                except (ValueError, OSError) as exc:
                    self.fail(400, str(exc))
            elif path == '/api/v2/clean_hems':           # the set's last Clean hems run (clean_hems.py; the 3D dialog's Clean hems)
                try:
                    import clean_hems
                    self.send_json(200, clean_hems.view(root, (query.get('id') or [''])[0]))
                except catalog.NotFound as exc:
                    self.fail(404, str(exc))
                except (ValueError, OSError) as exc:
                    self.fail(400, str(exc))
            elif path == '/api/v2/label_edits':          # face label edits of a reduced LOD (paint_labels.py; the 3D modal's paint mode)
                try:
                    self.send_json(200, paint_labels.get(root, query))
                except catalog.NotFound as exc:
                    self.fail(404, str(exc))
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    self.fail(400, str(exc))
            elif path == '/api/v2/lod_trial':            # LOD / decimation A/B lab (lod_trial.py; non-destructive under experiments/lod_ab_trial/)
                try:
                    import lod_trial
                    s = (query.get('set') or [''])[0]
                    if s:
                        self.send_json(200, lod_trial.get_unit_view(root, s, (query.get('job') or [''])[0],
                                                                    (query.get('race') or [''])[0], (query.get('module') or [''])[0]))
                    else:
                        self.send_json(200, lod_trial.list_modules(root))
                except FileNotFoundError as exc:
                    self.fail(404, str(exc))
                except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                    self.fail(400, str(exc))
            elif path.startswith('/api/'):
                self.send_error(404)
            elif path.startswith('/files/'):
                file, status = files_lookup(root, path)
                # GLBs are revalidated (user 2026-12-02): a reduced LOD url carries no version and a colour LOD is rebuilt in place, so an hour
                # of max-age could show (and paint on) the old mesh. The dialogs keep the bytes in memory (viewer.js fetchGlb): one 304 per page.
                if file is not None and file.suffix.lower() == '.glb':
                    self.send_file(file, status, 'private, no-cache', revalidate=True)
                else:
                    self.send_file(file, status, 'private, max-age=3600')
            elif path.startswith(serve.monsters.FILE_PREFIX):
                file, status = mfiles_lookup(root, path)
                if file is not None and file.suffix.lower() == '.glb':
                    self.send_file(file, status, 'private, no-cache', revalidate=True)
                else:
                    self.send_file(file, status, 'private, max-age=3600', revalidate=True)
            else:
                file, _status = static_lookup(web, path)                    # static: everything unusable is a plain 404
                static_cache = 'public, max-age=86400' if path.startswith('/vendor/') else 'no-cache'
                self.send_file(file, 404, static_cache, None if file is None else
                               STATIC_TYPES[file.suffix.lower()] + ('; charset=utf-8' if file.suffix.lower() in ('.js', '.mjs', '.css', '.html') else ''),
                               revalidate=True)

        # ----------------------------------------------------------------------------------------------------- POST
        def authorised(self) -> bool:
            if not secrets.compare_digest((self.headers.get('X-Token') or '').encode(), token.encode()):
                return False
            return self.origin_ok()

        def read_body(self, limit: int) -> bytes:
            try:
                size = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                raise ValueError('Invalid request size') from None
            if size < 1 or size > limit:
                raise ValueError('Invalid request size')
            return self.rfile.read(size)

        def do_POST(self) -> None:
            if not self.host_ok():
                self.send_error(421, 'Unknown host')
                return
            split = urlsplit(self.path)
            if not self.authorised():
                self.fail(403, 'Missing or wrong token, or foreign origin')
                return
            if split.path not in POST_PATHS:
                self.send_error(404)
                return
            if ctx.get('read_only') and split.path not in COMPUTE_POSTS:
                self.fail(503, ctx.get('message') or 'This server is read-only', code='read_only')
                return
            body = None
            try:
                if split.path == '/api/v2/thumbnail':
                    url = parse_qs(split.query).get('url', [''])[0]
                    result = serve.write_thumb(root, url, self.read_body(THUMB_LIMIT))
                    catalog.invalidate()
                    self.send_json(200, result)
                    return
                body = json.loads(self.read_body(paint_labels.POST_LIMIT if split.path in ('/api/v2/label_edits', '/api/v2/cut_mesh') else BODY_LIMIT))
                import lod_trial
                handler = {'/api/v2/action': actions.perform, '/api/v2/lod': actions.set_lod, '/api/v2/amount': actions.set_amount, '/api/v2/shoes': actions.set_shoes, '/api/v2/hands': actions.set_hands,
                           '/api/v2/hand_fit': actions.set_hand_fit, '/api/v2/foot_fit': actions.set_foot_fit, '/api/v2/hand_align': actions.set_hand_align, '/api/v2/aligned_mirror': actions.set_aligned_mirror, '/api/v2/stitch': actions.set_stitch, '/api/v2/decimate': actions.set_decimate, '/api/v2/queue': lambda r, b: actions.queue_op(r, b, ctx), '/api/v2/label_edits': paint_labels.save,
                           '/api/v2/mirror': actions.set_mirror, '/api/v2/cut_mesh': paint_labels.cut_mesh, '/api/v2/lod_trial': lod_trial.run_trial}[split.path]
                result = handler(root, body)
                if split.path == '/api/v2/queue' and isinstance(body, dict) and body.get('op') == 'settings' and ctx.get('hosts') is not None:
                    # newly allowed host names are accepted at once (a removed one only after a restart)
                    ctx['hosts'] = ctx['hosts'] | host_set(self.server.server_port, result['settings']['allowed_hosts'], self.server.server_address[0])
                self.send_json(200, result)
            except guard.Conflict as exc:
                catalog.invalidate()
                extra = {k: v for k, v in (getattr(exc, 'extra', None) or {}).items() if k in ('changes', 'file', 'files', 'pause_id', 'pauses')}   # `changes` of 409 changed / stale; `file(s)` of a monster 409 missing; `pause_id` + `pauses` of a monster 409 confirm (the Run now challenge: its id and the pauses to show)
                extra |= {'rev': exc.current} if isinstance(exc, decisions.RevConflict) else {}
                self.send_json(409, {'ok': False, 'error': str(exc), 'code': exc.code, 'item': self.current_item(body)} | extra)
            except catalog.NotFound as exc:
                self.fail(404, str(exc))
            except guard.ReadOnly as exc:
                self.fail(503, str(exc), code='read_only')
            except app_settings.SettingsError as exc:
                self.fail(400, str(exc), problems=exc.problems)
            except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
                self.fail(400, str(exc))

        def current_item(self, body: object) -> object:
            try:
                return catalog.item(root, body['id'])
            except Exception:
                return None

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    lock: guard.ServerLock | None = None
    orchestrator: orchestrator.Orchestrator | None = None
    services: orchestrator.ServiceManager | None = None

    def server_close(self) -> None:
        keep_lock = False
        if self.services:
            # the services thread only: the services themselves keep running. A thread still busy with a stop request keeps the writer lock
            # held until this process exits (review F5): no other server may start a second manager meanwhile.
            keep_lock = not self.services.stop()
            if not keep_lock:
                self.services = None
        if self.orchestrator:
            self.orchestrator.stop()           # the thread and its lock; running builds are detached and keep going
            self.orchestrator = None
        super().server_close()
        if self.lock and not keep_lock:
            self.lock.release()
            self.lock = None


def create_server(root: Path = DEFAULT_ROOT, host: str = '127.0.0.1', port: int = 0, token: str | None = None, web: Path = WEB,
                  extra_hosts: list[str] | None = None, read_only: bool | None = None, run_orchestrator: bool = False,
                  manage_services: bool = False, services_interval: float = orchestrator.SERVICE_INTERVAL,
                  background_reconcile: bool = False) -> Server:
    """`extra_hosts` = additional accepted Host names (None = discover the tailnet name and settings.json; [] = loopback only).
    `read_only` None = take the single-writer lock and serve read-only when another server holds it; True = never write.
    `run_orchestrator` starts the layer-build orchestrator thread, only in the server that holds the writer lock (and its own
    orchestrator.lock: when another process holds that, this server is read-only with a banner).
    `manage_services` (default False; `--manage-services`) starts the services thread (orchestrator.ServiceManager), only in a writer server.
    Without it nothing here ever adopts, starts, stops or signals a pipeline service."""
    root = Path(root)
    token = token or secrets.token_urlsafe(18)
    ctx: dict = {'hosts': None, 'read_only': False, 'message': None, 'notes': []}
    server = Server((host, port), make_handler(root, token, Path(web), ctx))
    server.token = token
    server.ctx = ctx
    ctx['hosts'] = host_set(server.server_port, discover_hosts(root, port=server.server_port) if extra_hosts is None else list(extra_hosts), host)
    lock = guard.ServerLock(root)
    if read_only or not lock.acquire():
        ctx['read_only'] = True
        ctx['message'] = ('Read-only: another preview v2 server holds the writer lock of this project; use that one to change anything'
                          if read_only is None else 'Read-only server')
    else:
        server.lock = lock
        ctx['notes'] = actions.recover_at_start(root)
        ctx['tripo'] = orchestrator.TripoCheck(root)
        ctx['colab_stop'] = colab_status.StopInstances(root)
        # with --manage-services the manager exists first: the monster dispatcher waits for its `hold_asserted` (set once the startup conversion
        # hold exists), so no monster conversion starts before the hold (phase 5 review F2); without it the CONVERT_HOLD / PAUSE files decide
        manager = orchestrator.ServiceManager(root, interval=services_interval) if manage_services else None
        if run_orchestrator:
            # app_url: the label review lane's tasks write their label edits through THIS server (its port)
            runner = orchestrator.Orchestrator(root, monster_ready=getattr(manager, 'hold_asserted', None),
                                               app_url=f'http://127.0.0.1:{server.server_port}')
            if runner.start(background_reconcile=background_reconcile):
                server.orchestrator = runner
                ctx['orchestrator'] = True
            else:
                ctx['read_only'] = True
                ctx['message'] = 'Read-only: another process holds the orchestrator lock (.codex_jobs/_app/orchestrator.lock) and runs the builds'
        if manager is not None and not ctx['read_only']:
            manager.start()
            server.services = manager
            ctx['services'] = manager
    ctx['manage_services'] = bool(ctx.get('services'))
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    parser.add_argument('--open', action='store_true')
    parser.add_argument('--read-only', action='store_true')
    parser.add_argument('--no-orchestrator', action='store_true', help='do not run the layer-build orchestrator in this server')
    parser.add_argument('--manage-services', action='store_true',
                        help='adopt / start / stop / restart the pipeline services (supervisor, view runner, convert worker); default off')
    args = parser.parse_args()
    server = create_server(args.root.resolve(), port=args.port, read_only=True if args.read_only else None, run_orchestrator=not args.no_orchestrator,
                           manage_services=args.manage_services, background_reconcile=True)
    url = f'http://127.0.0.1:{server.server_port}/'
    print(url, '(read-only)' if server.ctx['read_only'] else '', '(orchestrator)' if server.ctx.get('orchestrator') else '',
          '(services managed)' if server.ctx.get('services') else '', flush=True)
    for note in server.ctx['notes']:
        print('recovery:', note, flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
