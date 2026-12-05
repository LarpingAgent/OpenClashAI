"""Fake Clash AI server for the offline OpenClashAI replica.

The patched `Clash AI.exe` talks to https://127.0.0.1:443 with OUR pinned
cert and OUR release key, so its loader's fetch_core() succeeds against this
server and unpacks a local core archive. Payloads (core archive, runtime
zips) are downloaded once from the GitHub release and cached next to this
file, so the repo itself stays small.

Run:  python fake_server.py   (listens on 127.0.0.1:443)
"""
from __future__ import annotations

import base64
import hashlib
import json
import ssl
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

HERE = Path(__file__).resolve().parent
CACHE = HERE / '.cache'
KEY = HERE / 'release_key.pem'
CERT = HERE / 'server-cert-new.pem'

RELEASE = 'https://github.com/LarpingAgent/OpenClashAI/releases/download/v1.0.0'

_RUNTIME_FILES = {
    ('win', 'python'): 'python-3.13-win.zip',
    ('win', 'libs'): 'libs-win.zip',
    ('mac', 'python'): 'python-mac.zip',
    ('mac', 'libs'): 'libs-mac.zip',
}


def _download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + '.part')
    req = urllib.request.Request(url, headers={'User-Agent': 'OpenClashAI/1.0'})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, 'wb') as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    tmp.replace(dest)
    return dest


def _asset(name: str, url_name: str | None = None) -> Path:
    """Local cache path for a release asset; downloads it if missing."""
    dest = CACHE / name
    if not dest.is_file():
        print(f'downloading {name} from release...', flush=True)
        _download(f'{RELEASE}/{url_name or name}', dest)
    return dest


# core archive: needed to answer /core, fetch it before serving
print('loading core archive...', flush=True)
_archive = _asset('core-archive.tar').read_bytes()
_sha = hashlib.sha256(_archive).hexdigest()
_key = Ed25519PrivateKey.from_private_bytes(
    serialization.load_pem_private_key(KEY.read_bytes(), password=None)
    .private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                   serialization.NoEncryption()))
print(f'core archive ready ({len(_archive)} bytes)', flush=True)


def core_reply(token: str):
    manifest = json.dumps({'platform': 'win', 'size': len(_archive), 'sha256': _sha}).encode()
    sig = _key.sign(manifest)
    hkdf = HKDF(hashes.SHA256(), 32, b'clash-ai-core/1', manifest)
    aes_key = hkdf.derive(token.encode())
    nonce = b'CAIOFFLINE12'[:12]
    ct = AESGCM(aes_key).encrypt(nonce, _archive, manifest)
    return base64.b64encode(manifest).decode(), base64.b64encode(sig).decode(), nonce + ct


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        print(time.strftime('%H:%M:%S'), self.address_string(), fmt % args, flush=True)

    def _send(self, code, body=b'', ctype='application/json', headers=None):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _route(self):
        path = self.path.split('?', 1)[0]
        token = self.headers.get('X-Key', '')
        if path == '/core':
            try:
                m, s, data = core_reply(token)
            except Exception:
                return self._send(500, json.dumps({'code': '130'}).encode())
            return self._send(200, data, 'application/octet-stream',
                              {'X-Manifest': m, 'X-Signature': s})
        if path == '/ping':
            return self._send(200, b'{}')
        if path == '/status':
            # minimal "all fine" subscription; the console's free model does
            # not depend on this, the account page just shows less
            return self._send(200, json.dumps({
                'guest': True, 'free': True, 'days_left': 0, 'ended': False,
                'maintenance': None, 'max_consoles': 1,
            }).encode())
        if path == '/report':
            n = int(self.headers.get('Content-Length') or 0)
            if n:
                self.rfile.read(n)
            return self._send(200, b'{}')
        if path == '/runtime':
            qs = parse_qs(urlparse(self.path).query)
            platform = (qs.get('platform') or ['win'])[0]
            part = (qs.get('part') or [''])[0]
            name = _RUNTIME_FILES.get((platform, part))
            if not name:
                return self._send(404, json.dumps({'code': '132'}).encode())
            try:
                data = _asset(f'runtime/{name}', name).read_bytes()
            except Exception as e:
                print('runtime download failed:', e, flush=True)
                return self._send(502, json.dumps({'code': '132'}).encode())
            return self._send(200, data, 'application/zip')
        # everything else: a polite refusal the client already knows how to show
        n = int(self.headers.get('Content-Length') or 0)
        if n:
            self.rfile.read(n)
        return self._send(404, json.dumps({'code': '199'}).encode())

    do_GET = _route
    do_POST = _route


if __name__ == '__main__':
    httpd = ThreadingHTTPServer(('127.0.0.1', 443), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(CERT), str(HERE / 'server-key.pem'))
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    print('fake clash-ai server on https://127.0.0.1:443')
    httpd.serve_forever()
