"""Copy only formy3d.com cookies from the user's ordinary Firefox profile (read-only, private temp copy).

Mirrors tools/tripo_pipeline/import_firefox_cookies.py. Cookie values are only ever returned to the caller
(to be added to a Playwright context); this module never prints, logs or writes them anywhere.
"""
import contextlib
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

HOST = 'formy3d.com'


LOGIN_PROFILE = Path.home() / '.local/share/formy3d-login-firefox'


def default_profiles():
    """Candidate ordinary Firefox profiles to check for formy3d.com cookies, in priority order.

    If `$FORMY3D_FIREFOX_PROFILE` is set, only that explicit path is returned. On Windows, checks the dedicated
    un-automated login profile (`~/.local/share/formy3d-login-firefox`, opened by `formy3d_backend.py login`), then the shared
    workflow Firefox profile (`~/.local/share/hyper3d-workflow-profile`), then Store (MSIX) Firefox profiles,
    then regular `%APPDATA%\\Mozilla\\Firefox\\Profiles\\*` (preferring `*.default-release*`). On Linux, checks
    the login profile first, then the snap Firefox default profile."""
    if os.environ.get('FORMY3D_FIREFOX_PROFILE'):
        return [Path(os.environ['FORMY3D_FIREFOX_PROFILE']).expanduser()]
    if os.name == 'nt':
        candidates = [LOGIN_PROFILE, Path.home() / '.local/share/hyper3d-workflow-profile']
        local_app = os.environ.get('LOCALAPPDATA')
        if local_app:
            pkg_root = Path(local_app) / 'Packages'
            if pkg_root.is_dir():
                for pkg in sorted(pkg_root.glob('Mozilla.Firefox_*')):
                    pdir = pkg / 'LocalCache/Roaming/Mozilla/Firefox/Profiles'
                    if pdir.is_dir():
                        profs = sorted((p for p in pdir.iterdir() if p.is_dir()),
                                       key=lambda p: (not p.name.endswith('.default-release'), p.name))
                        candidates.extend(profs)
        app_data = os.environ.get('APPDATA')
        if app_data:
            pdir = Path(app_data) / 'Mozilla/Firefox/Profiles'
            if pdir.is_dir():
                profs = sorted((p for p in pdir.iterdir() if p.is_dir()),
                               key=lambda p: (not p.name.endswith('.default-release'), p.name))
                candidates.extend(profs)
        return candidates
    return [LOGIN_PROFILE, Path.home() / 'snap/firefox/common/.mozilla/firefox/kdkuxy50.default']


PROFILE = default_profiles()[0]


def firefox_cookies(profile=None, host=HOST):
    """Unexpired cookies for `host` and its subdomains, as Playwright cookie dicts."""
    profile = Path(PROFILE if profile is None else profile)
    if not profile.is_dir():
        raise FileNotFoundError(f'Ordinary Firefox profile not found: {profile}')
    if not (profile / 'cookies.sqlite').is_file():
        return []
    base = Path.home() / '.local/share'
    base.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='formy3d-cookie-copy-', dir=base)
    try:
        try:
            os.chmod(tmp, 0o700)
        except OSError:
            pass
        for name in ('cookies.sqlite', 'cookies.sqlite-wal', 'cookies.sqlite-shm'):
            source = profile / name
            if source.exists():
                shutil.copy2(source, Path(tmp) / name)
        with contextlib.closing(sqlite3.connect(Path(tmp) / 'cookies.sqlite')) as db:
            rows = db.execute('''select name,value,host,path,expiry,isSecure,isHttpOnly,sameSite
                                 from moz_cookies where host = ? or host = ? or host like ?''',
                              (host, '.' + host, '%.' + host)).fetchall()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    now = time.time()
    result = []
    for name, value, domain, path, expiry, secure, http_only, same_site in rows:
        expires = expiry / 1000 if expiry > 10**11 else expiry
        if expires and expires <= now:
            continue
        cookie = {'name': name, 'value': value, 'domain': domain, 'path': path,
                  'secure': bool(secure), 'httpOnly': bool(http_only)}
        if expires:
            cookie['expires'] = expires
        if same_site == 0 and secure:
            cookie['sameSite'] = 'None'
        elif same_site == 2:
            cookie['sameSite'] = 'Strict'
        else:
            cookie['sameSite'] = 'Lax'
        result.append(cookie)
    return result


def firefox_cookies_any(host=HOST):
    """Unexpired cookies from the first candidate Firefox profile that has any for `host`, or [] when none does.
    If `$FORMY3D_FIREFOX_PROFILE` is explicitly set and missing, still raises FileNotFoundError."""
    explicit = bool(os.environ.get('FORMY3D_FIREFOX_PROFILE'))
    for prof in default_profiles():
        if not prof.is_dir():
            if explicit:
                raise FileNotFoundError(f'Ordinary Firefox profile not found: {prof}')
            continue
        cookies = firefox_cookies(prof, host=host)
        if cookies:
            return cookies
    return []


def cookie_names(cookies):
    """Names only, safe to log."""
    return sorted({c['name'] for c in cookies})
