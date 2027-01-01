#!/usr/bin/env python3
"""Pure-Python stdlib Google Drive REST API v3 client for Colab workers (zero rclone dependency).

Replaces rclone inside Colab VMs (where Google's abuse scanner terminates VMs ~25-55s after `rclone` runs,
even for Google Drive transfers). Uses only the Python standard library (`urllib.request`) with the same
sandboxed `drive.file` OAuth2 credentials (`client_id`, `client_secret`, `refresh_token`) extracted from
the local rclone remote config and written to `<base>/drive_creds.json`.

Implements the exact subcommand surface used by `reduce_worker.py` and `layers_worker.py`:
  lsjson, moveto, cat, rcat, copyto, copy, purge
"""
from __future__ import annotations

import fnmatch
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

FOLDER_MIME = 'application/vnd.google-apps.folder'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
FILES_URL = 'https://www.googleapis.com/drive/v3/files'
UPLOAD_URL = 'https://www.googleapis.com/upload/drive/v3/files'
STATIC_DIRS = frozenset({'pixal3d_colab', 'reduce', 'layers', 'queue', 'pending', 'claimed',
                         'done', 'failed', 'workers', 'cache', 'code', 'ns'})
CHUNK_BYTES = 16 * 1024 * 1024          # 16 MB resumable upload chunks (multiple of 256 KB)
MULTIPART_MAX = 5 * 1024 * 1024         # <= 5 MB uses single-request multipart upload
RETRY_CODES = frozenset({429, 500, 502, 503, 504})


class DriveError(RuntimeError):
    """Non-404 Drive API failure."""


class NotFoundError(DriveError):
    """Requested Drive file or folder does not exist."""


def _q_escape(text: str) -> str:
    return text.replace('\\', '\\\\').replace("'", "\\'")


def split_remote(spec: str) -> tuple[bool, list[str]]:
    """Return (is_remote, path_parts). Remote paths look like `gdrive_colab:a/b/c` (not Windows `C:\\...`)."""
    if ':' in spec:
        prefix, rest = spec.split(':', 1)
        if len(prefix) > 1 and '/' not in prefix and '\\' not in prefix:
            parts = [p for p in rest.strip('/').split('/') if p]
            return True, parts
    return False, []


class DriveClient:
    """Thread-safe pure-Python Google Drive v3 client."""

    def __init__(self, creds_path: str | Path):
        self.creds_path = Path(creds_path)
        self._creds = json.loads(self.creds_path.read_text(encoding='utf-8'))
        self._tok_lock = threading.Lock()
        self._dir_lock = threading.Lock()
        self._access_token: str | None = self._creds.get('access_token')
        self._expires_at: float = 0.0
        self._dir_cache: dict[tuple[str, str], str] = {}

    def _token(self, force_refresh: bool = False) -> str:
        with self._tok_lock:
            now = time.time()
            if not force_refresh and self._access_token and now < self._expires_at - 120:
                return self._access_token
            body = urllib.parse.urlencode({
                'client_id': self._creds['client_id'],
                'client_secret': self._creds['client_secret'],
                'refresh_token': self._creds['refresh_token'],
                'grant_type': 'refresh_token',
            }).encode('utf-8')
            req = urllib.request.Request(TOKEN_URL, data=body, method='POST',
                                         headers={'Content-Type': 'application/x-www-form-urlencoded'})
            last_err = None
            for attempt in range(4):
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                    self._access_token = data['access_token']
                    self._expires_at = time.time() + float(data.get('expires_in', 3600))
                    return self._access_token
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    time.sleep(1.5 * (2 ** attempt))
            raise DriveError(f'OAuth token refresh failed: {last_err}')

    def _request(self, method: str, url: str, *, data: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 120,
                 expect_json: bool = True, stream_to: Path | None = None):
        refreshed = False
        last_err = None
        for attempt in range(5):
            tok = self._token(force_refresh=refreshed)
            hdrs = {'Authorization': f'Bearer {tok}'}
            if headers:
                hdrs.update(headers)
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if stream_to is not None:
                        tmp = stream_to.with_name(f'.{stream_to.name}.{os.getpid()}.{threading.get_ident()}.tmp')
                        tmp.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            with open(tmp, 'wb') as out_f:
                                while True:
                                    chunk = resp.read(1 << 20)
                                    if not chunk:
                                        break
                                    out_f.write(chunk)
                            os.replace(tmp, stream_to)
                        except Exception:
                            tmp.unlink(missing_ok=True)
                            raise
                        return resp.status, resp.headers, None
                    raw = resp.read()
                    if expect_json:
                        return resp.status, resp.headers, json.loads(raw.decode('utf-8')) if raw else {}
                    return resp.status, resp.headers, raw
            except urllib.error.HTTPError as exc:
                err_body = ''
                try:
                    err_body = exc.read().decode('utf-8', 'replace')[:300]
                except Exception:  # noqa: BLE001
                    pass
                if exc.code == 401 and not refreshed:
                    refreshed = True
                    continue
                if exc.code == 404:
                    raise NotFoundError(f'HTTP 404 for {url}: {err_body}') from None
                if exc.code in RETRY_CODES and attempt < 4:
                    time.sleep((1.5 ** attempt) + random.random())
                    last_err = f'HTTP {exc.code}: {err_body}'
                    continue
                raise DriveError(f'HTTP {exc.code} {method} {url}: {err_body}') from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < 4:
                    time.sleep((1.5 ** attempt) + random.random())
                    last_err = str(exc)
                    continue
                raise DriveError(f'{method} {url} failed: {exc}') from None
        raise DriveError(f'{method} {url} failed after retries: {last_err}')

    # ------------------------------------------------------------------ query & resolve

    def _list_query(self, q: str, fields: str = 'files(id,name,mimeType,modifiedTime,size,parents)',
                    timeout: float = 120) -> list[dict]:
        out: list[dict] = []
        page_token: str | None = None
        while True:
            params = {'q': q, 'fields': f'nextPageToken,{fields}', 'pageSize': '1000',
                      'orderBy': 'createdTime asc'}
            if page_token:
                params['pageToken'] = page_token
            url = f'{FILES_URL}?{urllib.parse.urlencode(params)}'
            _, _, body = self._request('GET', url, timeout=timeout)
            out.extend(body.get('files') or [])
            page_token = body.get('nextPageToken')
            if not page_token:
                break
        return out

    def _find_children(self, parent_id: str, name: str, *, folders_only: bool = False,
                       files_only: bool = False, timeout: float = 60) -> list[dict]:
        q = f"'{_q_escape(parent_id)}' in parents and name='{_q_escape(name)}' and trashed=false"
        if folders_only:
            q += f" and mimeType='{FOLDER_MIME}'"
        elif files_only:
            q += f" and mimeType!='{FOLDER_MIME}'"
        return self._list_query(q, timeout=timeout)

    def _resolve_folder(self, parts: list[str], *, create: bool = False, timeout: float = 60) -> str:
        cur = 'root'
        for idx, name in enumerate(parts):
            cacheable = name in STATIC_DIRS or (idx > 0 and parts[idx - 1] == 'ns')
            if cacheable:
                cached = self._dir_cache.get((cur, name))
                if cached:
                    cur = cached
                    continue
            if create:
                with self._dir_lock:
                    if cacheable and (cur, name) in self._dir_cache:
                        cur = self._dir_cache[(cur, name)]
                        continue
                    rows = self._find_children(cur, name, folders_only=True, timeout=timeout)
                    if rows:
                        fid = rows[0]['id']
                    else:
                        meta = json.dumps({'name': name, 'mimeType': FOLDER_MIME, 'parents': [cur]}).encode('utf-8')
                        _, _, created = self._request('POST', f'{FILES_URL}?fields=id', data=meta,
                                                      headers={'Content-Type': 'application/json; charset=utf-8'},
                                                      timeout=timeout)
                        fid = created['id']
                    if cacheable:
                        self._dir_cache[(cur, name)] = fid
                    cur = fid
            else:
                rows = self._find_children(cur, name, folders_only=True, timeout=timeout)
                if not rows:
                    raise NotFoundError(f'folder not found: {"/".join(parts[:idx + 1])}')
                fid = rows[0]['id']
                if cacheable:
                    self._dir_cache[(cur, name)] = fid
                cur = fid
        return cur

    def _resolve_all(self, parts: list[str], timeout: float = 60) -> tuple[str, list[dict]]:
        """Return (parent_id, matching entries for parts[-1])."""
        if not parts:
            return 'root', [{'id': 'root', 'name': '', 'mimeType': FOLDER_MIME, 'parents': []}]
        parent_id = self._resolve_folder(parts[:-1], create=False, timeout=timeout)
        rows = self._find_children(parent_id, parts[-1], timeout=timeout)
        if not rows:
            raise NotFoundError(f'not found: {"/".join(parts)}')
        return parent_id, rows

    # ------------------------------------------------------------------ upload helpers

    def _upload_bytes(self, parent_id: str, name: str, data: bytes, existing_id: str | None = None,
                      timeout: float = 300) -> str:
        if existing_id:
            url = f'{UPLOAD_URL}/{existing_id}?uploadType=media&fields=id'
            _, _, body = self._request('PATCH', url, data=data,
                                       headers={'Content-Type': 'application/octet-stream'}, timeout=timeout)
            return body['id']
        boundary = f'gd_mp_{os.getpid()}_{random.randrange(1 << 30)}'
        meta = json.dumps({'name': name, 'parents': [parent_id]}).encode('utf-8')
        body = (
            f'--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'.encode('utf-8')
            + meta
            + f'\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n'.encode('utf-8')
            + data
            + f'\r\n--{boundary}--\r\n'.encode('utf-8')
        )
        url = f'{UPLOAD_URL}?uploadType=multipart&fields=id'
        _, _, res = self._request('POST', url, data=body,
                                  headers={'Content-Type': f'multipart/related; boundary={boundary}'},
                                  timeout=timeout)
        return res['id']

    def _upload_file(self, parent_id: str, name: str, local: Path, timeout: float = 1800) -> str:
        size = local.stat().st_size
        existing = self._find_children(parent_id, name, files_only=True, timeout=60)
        existing_id = existing[0]['id'] if existing else None
        if size <= MULTIPART_MAX:
            return self._upload_bytes(parent_id, name, local.read_bytes(), existing_id=existing_id, timeout=timeout)
        # Resumable upload for large files (> 5 MB: result.tgz, Blender archive, etc.)
        if existing_id:
            init_url = f'{UPLOAD_URL}/{existing_id}?uploadType=resumable&fields=id'
            init_method = 'PATCH'
            meta = b'{}'
        else:
            init_url = f'{UPLOAD_URL}?uploadType=resumable&fields=id'
            init_method = 'POST'
            meta = json.dumps({'name': name, 'parents': [parent_id]}).encode('utf-8')
        _, hdrs, _ = self._request(
            init_method, init_url, data=meta,
            headers={
                'Content-Type': 'application/json; charset=UTF-8',
                'X-Upload-Content-Type': 'application/octet-stream',
                'X-Upload-Content-Length': str(size),
            },
            timeout=120, expect_json=False,
        )
        session_uri = hdrs.get('Location') or hdrs.get('location')
        if not session_uri:
            raise DriveError(f'resumable upload init returned no Location header for {name}')
        with open(local, 'rb') as fh:
            offset = 0
            while offset < size:
                chunk = fh.read(CHUNK_BYTES)
                end = offset + len(chunk) - 1
                cr = f'bytes {offset}-{end}/{size}'
                last_err = None
                for attempt in range(5):
                    tok = self._token()
                    req = urllib.request.Request(
                        session_uri, data=chunk, method='PUT',
                        headers={
                            'Authorization': f'Bearer {tok}',
                            'Content-Type': 'application/octet-stream',
                            'Content-Range': cr,
                            'Content-Length': str(len(chunk)),
                        },
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=max(120, timeout)) as resp:
                            raw = resp.read()
                            if resp.status in (200, 201):
                                return json.loads(raw.decode('utf-8'))['id']
                            break
                    except urllib.error.HTTPError as exc:
                        if exc.code == 308:
                            break       # chunk accepted, continue to next chunk
                        if exc.code in RETRY_CODES and attempt < 4:
                            time.sleep((1.5 ** attempt) + random.random())
                            last_err = f'HTTP {exc.code}'
                            continue
                        raise DriveError(f'resumable upload chunk {cr} failed: HTTP {exc.code}') from None
                    except (urllib.error.URLError, TimeoutError, OSError) as exc:
                        if attempt < 4:
                            time.sleep((1.5 ** attempt) + random.random())
                            last_err = str(exc)
                            continue
                        raise DriveError(f'resumable upload chunk {cr} failed: {exc}') from None
                else:
                    raise DriveError(f'resumable upload failed at {cr}: {last_err}')
                offset += len(chunk)
        raise DriveError(f'resumable upload ended without final 200 response for {name}')

    # ------------------------------------------------------------------ rclone-compatible ops

    def lsjson(self, parts: list[str], *, includes: list[str] | None = None,
               files_only: bool = True, recursive: bool = True, timeout: float = 180) -> str:
        folder_id = self._resolve_folder(parts, create=False, timeout=min(60, timeout))
        includes = list(includes or [])
        rows: list[dict] = []

        # Fast path for the hot worker poll: `--include /*/READY --include /_PAUSE` (depth <= 2)
        if recursive and includes and all(p.startswith('/') and p.count('/') <= 2 for p in includes):
            top_patterns = [p[1:] for p in includes if p.count('/') == 1]
            sub_patterns = [p[1:].split('/', 1) for p in includes if p.count('/') == 2]
            top_children = self._list_query(f"'{_q_escape(folder_id)}' in parents and trashed=false", timeout=timeout)
            subfolders: dict[str, str] = {}
            for item in top_children:
                is_dir = item.get('mimeType') == FOLDER_MIME
                if is_dir:
                    if any(fnmatch.fnmatch(item['name'], pat_d) for pat_d, _ in sub_patterns):
                        subfolders[item['id']] = item['name']
                    if not files_only and any(fnmatch.fnmatch(item['name'], pat) for pat in top_patterns):
                        rows.append({'Path': item['name'], 'ModTime': item.get('modifiedTime', ''), 'Size': -1})
                else:
                    if any(fnmatch.fnmatch(item['name'], pat) for pat in top_patterns):
                        rows.append({'Path': item['name'], 'ModTime': item.get('modifiedTime', ''),
                                     'Size': int(item.get('size') or 0)})
            if subfolders and sub_patterns:
                exact_names = sorted({fn for _, fn in sub_patterns if not any(ch in fn for ch in '*?[')})
                has_wild = any(any(ch in fn for ch in '*?[') for _, fn in sub_patterns)
                ids = list(subfolders)
                for i in range(0, len(ids), 40):
                    batch = ids[i:i + 40]
                    p_clause = ' or '.join(f"'{_q_escape(fid)}' in parents" for fid in batch)
                    q = f'({p_clause}) and trashed=false'
                    if files_only:
                        q += f" and mimeType!='{FOLDER_MIME}'"
                    if exact_names and not has_wild:
                        n_clause = ' or '.join(f"name='{_q_escape(n)}'" for n in exact_names)
                        q += f' and ({n_clause})'
                    for item in self._list_query(q, timeout=timeout):
                        for pid in item.get('parents') or []:
                            dname = subfolders.get(pid)
                            if not dname:
                                continue
                            rel = f'{dname}/{item["name"]}'
                            if any(fnmatch.fnmatch(dname, pd) and fnmatch.fnmatch(item['name'], pf)
                                   for pd, pf in sub_patterns):
                                rows.append({'Path': rel, 'ModTime': item.get('modifiedTime', ''),
                                             'Size': int(item.get('size') or 0)})
            return json.dumps(rows)

        def walk(fid: str, prefix: str) -> None:
            children = self._list_query(f"'{_q_escape(fid)}' in parents and trashed=false", timeout=timeout)
            for item in children:
                rel = f'{prefix}/{item["name"]}' if prefix else item['name']
                is_dir = item.get('mimeType') == FOLDER_MIME
                if not is_dir or not files_only:
                    if not includes or any(fnmatch.fnmatch('/' + rel, pat) for pat in includes):
                        rows.append({'Path': rel, 'ModTime': item.get('modifiedTime', ''),
                                     'Size': -1 if is_dir else int(item.get('size') or 0)})
                if is_dir and recursive:
                    walk(item['id'], rel)

        walk(folder_id, '')
        return json.dumps(rows)

    def cat(self, parts: list[str], timeout: float = 120) -> str:
        _, rows = self._resolve_all(parts, timeout=min(60, timeout))
        chunks = []
        for item in rows:
            if item.get('mimeType') == FOLDER_MIME:
                continue
            url = f'{FILES_URL}/{item["id"]}?alt=media'
            _, _, raw = self._request('GET', url, timeout=timeout, expect_json=False)
            chunks.append(raw.decode('utf-8', 'replace'))
        if not chunks:
            raise NotFoundError(f'file not found: {"/".join(parts)}')
        return ''.join(chunks)

    def rcat(self, parts: list[str], data: str | bytes, timeout: float = 120) -> str:
        if not parts:
            raise DriveError('rcat requires a file path')
        parent_id = self._resolve_folder(parts[:-1], create=True, timeout=min(60, timeout))
        name = parts[-1]
        payload = data.encode('utf-8') if isinstance(data, str) else bytes(data)
        existing = self._find_children(parent_id, name, files_only=True, timeout=60)
        existing_id = existing[0]['id'] if existing else None
        self._upload_bytes(parent_id, name, payload, existing_id=existing_id, timeout=timeout)
        return ''

    def moveto(self, src_parts: list[str], dst_parts: list[str], timeout: float = 300) -> str:
        src_parent, rows = self._resolve_all(src_parts, timeout=min(60, timeout))
        item = rows[0]
        dst_parent = self._resolve_folder(dst_parts[:-1], create=True, timeout=min(60, timeout))
        dst_name = dst_parts[-1]
        # If overwriting an existing destination file (not folder), remove old destination first
        if item.get('mimeType') != FOLDER_MIME:
            for dup in self._find_children(dst_parent, dst_name, files_only=True, timeout=60):
                if dup['id'] != item['id']:
                    try:
                        self._request('DELETE', f'{FILES_URL}/{dup["id"]}', timeout=60, expect_json=False)
                    except NotFoundError:
                        pass
        old_parents = ','.join(item.get('parents') or [src_parent])
        params: dict[str, str] = {'fields': 'id,name,parents'}
        if dst_parent != src_parent:
            params['addParents'] = dst_parent
            params['removeParents'] = old_parents
        body = json.dumps({'name': dst_name}).encode('utf-8') if dst_name != item['name'] else b'{}'
        url = f'{FILES_URL}/{item["id"]}?{urllib.parse.urlencode(params)}'
        self._request('PATCH', url, data=body,
                      headers={'Content-Type': 'application/json; charset=utf-8'}, timeout=timeout)
        return ''

    def copyto(self, src: str, dst: str, timeout: float = 1800) -> str:
        src_rem, src_parts = split_remote(src)
        dst_rem, dst_parts = split_remote(dst)
        if src_rem and not dst_rem:
            _, rows = self._resolve_all(src_parts, timeout=min(60, timeout))
            files = [r for r in rows if r.get('mimeType') != FOLDER_MIME]
            if not files:
                raise NotFoundError(f'file not found: {src}')
            url = f'{FILES_URL}/{files[0]["id"]}?alt=media'
            self._request('GET', url, timeout=timeout, stream_to=Path(dst))
            return ''
        if not src_rem and dst_rem:
            parent_id = self._resolve_folder(dst_parts[:-1], create=True, timeout=min(60, timeout))
            self._upload_file(parent_id, dst_parts[-1], Path(src), timeout=timeout)
            return ''
        raise DriveError(f'copyto requires one remote and one local path: {src} -> {dst}')

    def copy(self, src: str, dst: str, *, excludes: list[str] | None = None, timeout: float = 1800) -> str:
        excludes = list(excludes or [])
        src_rem, src_parts = split_remote(src)
        dst_rem, dst_parts = split_remote(dst)
        if src_rem and not dst_rem:
            fid = self._resolve_folder(src_parts, create=False, timeout=min(60, timeout))
            dst_dir = Path(dst)
            dst_dir.mkdir(parents=True, exist_ok=True)
            children = self._list_query(f"'{_q_escape(fid)}' in parents and trashed=false", timeout=min(120, timeout))
            for item in children:
                if item.get('mimeType') == FOLDER_MIME:
                    continue
                if any(fnmatch.fnmatch(item['name'], pat) for pat in excludes):
                    continue
                url = f'{FILES_URL}/{item["id"]}?alt=media'
                self._request('GET', url, timeout=timeout, stream_to=dst_dir / item['name'])
            return ''
        if not src_rem and dst_rem:
            src_dir = Path(src)
            fid = self._resolve_folder(dst_parts, create=True, timeout=min(60, timeout))
            for path in sorted(src_dir.iterdir()):
                if not path.is_file():
                    continue
                if any(fnmatch.fnmatch(path.name, pat) for pat in excludes):
                    continue
                self._upload_file(fid, path.name, path, timeout=timeout)
            return ''
        raise DriveError(f'copy requires one remote and one local path: {src} -> {dst}')

    def purge(self, parts: list[str], timeout: float = 300) -> str:
        _, rows = self._resolve_all(parts, timeout=min(60, timeout))
        for item in rows:
            try:
                self._request('DELETE', f'{FILES_URL}/{item["id"]}', timeout=timeout, expect_json=False)
            except NotFoundError:
                pass
        return ''

    # ------------------------------------------------------------------ rclone arg dispatcher

    def run_command(self, args: tuple[str, ...] | list[str], *, timeout: float = 600,
                    data: str | bytes | None = None) -> str:
        if not args:
            raise DriveError('empty Drive command')
        cmd = args[0]
        rest = list(args[1:])
        includes: list[str] = []
        excludes: list[str] = []
        pos: list[str] = []
        files_only = False
        recursive = False
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == '--include' and i + 1 < len(rest):
                includes.append(rest[i + 1])
                i += 2
            elif a == '--exclude' and i + 1 < len(rest):
                excludes.append(rest[i + 1])
                i += 2
            elif a == '--files-only':
                files_only = True
                i += 1
            elif a in ('-R', '--recursive'):
                recursive = True
                i += 1
            elif a.startswith('-'):
                # ignore rclone-specific flags like --no-mimetype, --drive-use-trash=false
                i += 1
            else:
                pos.append(a)
                i += 1
        if cmd == 'lsjson':
            _, parts = split_remote(pos[0])
            return self.lsjson(parts, includes=includes, files_only=files_only, recursive=recursive, timeout=timeout)
        if cmd == 'cat':
            _, parts = split_remote(pos[0])
            return self.cat(parts, timeout=timeout)
        if cmd == 'rcat':
            _, parts = split_remote(pos[0])
            return self.rcat(parts, '' if data is None else data, timeout=timeout)
        if cmd == 'moveto':
            _, src_p = split_remote(pos[0])
            _, dst_p = split_remote(pos[1])
            return self.moveto(src_p, dst_p, timeout=timeout)
        if cmd == 'copyto':
            return self.copyto(pos[0], pos[1], timeout=timeout)
        if cmd == 'copy':
            return self.copy(pos[0], pos[1], excludes=excludes, timeout=timeout)
        if cmd == 'purge':
            _, parts = split_remote(pos[0])
            return self.purge(parts, timeout=timeout)
        raise DriveError(f'unsupported Drive command: {cmd!r}')
