"""Turn the app's Colab downloads on or off through the running preview app (Queue setting `colab_downloads`).

    python -X utf8 tools/pixal3d_colab_pipeline/set_downloads.py on|off [--port 8765]

Used by a one-off Windows scheduled task to stop downloads at a set time (e.g. before the user's connection gets slow).
"""
import argparse
import json
import re
import sys
import urllib.request


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('state', choices=('on', 'off'))
    ap.add_argument('--port', type=int, default=8765)
    args = ap.parse_args(argv)
    base = f'http://127.0.0.1:{args.port}'
    page = urllib.request.urlopen(base + '/', timeout=30).read().decode('utf-8', 'replace')
    match = re.search(r'name="v2-token" content="([^"]+)"', page)
    if not match:
        print('no app token found (is the app running?)', file=sys.stderr)
        return 1
    body = json.dumps({'op': 'settings', 'patch': {'colab_downloads': args.state == 'on'}}).encode()
    req = urllib.request.Request(base + '/api/v2/queue', data=body, method='POST',
                                 headers={'Content-Type': 'application/json', 'X-Token': match.group(1)})
    reply = json.loads(urllib.request.urlopen(req, timeout=60).read().decode('utf-8'))
    print('colab_downloads =', reply.get('settings', {}).get('colab_downloads'), '| ok =', reply.get('ok'))
    return 0 if reply.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
