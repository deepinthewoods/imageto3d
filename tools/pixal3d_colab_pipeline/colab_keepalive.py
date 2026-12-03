"""Tell Colab's tunnel that runtimes are in use: GET <colab>/tun/m/<endpoint>/keep-alive/ (what Colab's own clients send).

    <colab CLI's python> colab_keepalive.py NAME [NAME ...]

Runs with the Colab CLI's own interpreter (its uv tool venv), so it uses the CLI's login and its record of each session's
endpoint. Prints one JSON object {name: "ok" | "gone" | "error: ..."}; exit 0 unless the CLI cannot be imported.

Why (2026-11-26): runtimes driven only over `colab ssh` ended ~21 min after allocation (no kernel activity: fixed by the
keepalive cell, colab_manager.KEEPALIVE) and, with that cell running, still ended ~44-47 min after allocation. Colab's tunnel
also wants client keep-alive requests; colab_manager.py sends them every `keepalive_ping_s`.
"""
import json
import sys
from urllib.parse import urljoin


def main(names):
    try:
        from colab_cli.client import TUN_ENDPOINT
        from colab_cli.common import state
    except Exception as error:  # noqa: BLE001
        print(json.dumps({'_error': f'the Colab CLI cannot be imported: {error}'}))
        return 2
    out = {}
    client = state.client
    for name in names:
        try:
            session = state.get_session(name)
        except Exception as error:  # noqa: BLE001
            out[name] = f'error: no such session ({type(error).__name__})'
            continue
        if not session or not getattr(session, 'endpoint', None):
            out[name] = 'error: no endpoint'
            continue
        url = urljoin(client.colab_domain, f'{TUN_ENDPOINT}/{session.endpoint}/keep-alive/')
        try:
            response = client.session.request('GET', url, params={'authuser': '0'}, timeout=30,
                                              headers={'X-Colab-Tunnel': 'Google', 'X-Colab-Client-Agent': 'colab-cli'})
            out[name] = 'ok' if response.ok else 'gone' if response.status_code == 404 else f'error: HTTP {response.status_code}'
        except Exception as error:  # noqa: BLE001
            out[name] = f'error: {type(error).__name__}: {error}'[:200]
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
