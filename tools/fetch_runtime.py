"""Download Clash AI runtime parts from the real server and keep them locally.

Usage:  python fetch_runtime.py [outdir]
Parts:  python + libs, for win and mac (the only platforms the exe asks for).
Each part is a plain zip served at:
    https://api.clashais.com/runtime?platform=<win|mac>&part=<python|libs>
The exe verifies a SHA256 after download (hash is not in the response; the
exe pins it or recomputes - either way the zips here are byte-identical to
what a fresh install receives).
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

SERVER = 'https://api.clashais.com'
PARTS = [('win', 'python'), ('win', 'libs'), ('mac', 'python'), ('mac', 'libs')]
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for platform, part in PARTS:
        url = f'{SERVER}/runtime?platform={platform}&part={part}'
        dest = OUT / f'{part}-{platform}.zip'
        print(f'GET {url}')
        with urllib.request.urlopen(url, timeout=300) as r, open(dest, 'wb') as f:
            f.write(r.read())
        print(f'  -> {dest} ({dest.stat().st_size:,} bytes)')


if __name__ == '__main__':
    main()
