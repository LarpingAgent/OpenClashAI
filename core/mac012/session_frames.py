from __future__ import annotations
import hashlib
import io
import os
import sys
from pathlib import Path
PLAIN, PACKED = ('frames.jsonl', 'frames.jsonl.zst')
CHUNK = 1 << 22

def session_of(path) -> Path:
    path = Path(path)
    return path.parent if path.name in (PLAIN, PACKED) else path

def has_frames(path) -> bool:
    session = session_of(path)
    return any(((session / name).is_file() and (session / name).stat().st_size for name in (PACKED, PLAIN)))

def lines(path, binary: bool=False):
    import zstandard
    session = session_of(path)
    if (session / PACKED).is_file():
        with open(session / PACKED, 'rb') as raw:
            reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
            stream = io.BufferedReader(reader, CHUNK)
            for line in stream if binary else io.TextIOWrapper(stream, encoding='utf-8'):
                yield line
    if (session / PLAIN).is_file():
        with open(session / PLAIN, 'rb' if binary else 'r', **{} if binary else {'encoding': 'utf-8'}) as plain:
            yield from plain
frame_lines = lines

def _sha(stream) -> str:
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b''):
        h.update(block)
    return h.hexdigest()

class _Locked:

    def __init__(self, session: Path):
        self.path = session / 'frames.lock'

    def __enter__(self):
        self.handle = open(self.path, 'a+b')
        if os.name == 'nt':
            import msvcrt
            import time
            while True:
                try:
                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.01)
        else:
            import fcntl
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if os.name == 'nt':
            import msvcrt
            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        self.handle.close()
        return False

def roll(session) -> tuple[int, int]:
    session = session_of(session)
    with _Locked(session):
        return _roll(session)

def _roll(session: Path) -> tuple[int, int]:
    import zstandard
    plain, packed = (session / PLAIN, session / PACKED)
    if not plain.is_file() or plain.stat().st_size == 0:
        return (0, 0)
    size = plain.stat().st_size
    with open(plain, 'rb') as src:
        want = _sha(src)
    start = packed.stat().st_size if packed.is_file() else 0
    with open(plain, 'rb') as src, open(packed, 'ab') as out:
        zstandard.ZstdCompressor(level=3, threads=-1).copy_stream(src, out, size=size)
        out.flush()
        os.fsync(out.fileno())
    with open(packed, 'rb') as raw:
        raw.seek(start)
        got = _sha(zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=False))
    if got != want:
        with open(packed, 'r+b') as out:
            out.truncate(start)
        raise OSError(f'{plain}: the compressed copy does not read back identical; kept uncompressed')
    with open(plain, 'r+b') as out:
        out.truncate(0)
    return (size, packed.stat().st_size - start)

class FrameLog:

    def __init__(self, session):
        self.session = session_of(session)
        self.session.mkdir(parents=True, exist_ok=True)
        self.pending: list[str] = []
        try:
            roll(self.session)
        except OSError as error:
            print(f'frames: {error}', file=sys.stderr, flush=True)

    def write(self, text: str) -> None:
        self.pending.append(text)

    def flush(self) -> None:
        if not self.pending:
            return
        text, self.pending = (''.join(self.pending), [])
        with _Locked(self.session), open(self.session / PLAIN, 'a', encoding='utf-8') as out:
            out.write(text)

    def roll(self) -> None:
        self.flush()
        try:
            roll(self.session)
        except OSError as error:
            print(f'frames: {error}', file=sys.stderr, flush=True)

def main(argv: list[str]) -> int:
    if not argv or argv[0] != 'compress':
        print(__doc__)
        return 2
    total = [0, 0]
    for name in argv[1:]:
        size, added = roll(name)
        total[0] += size
        total[1] += added
        print(f'{name}: {size / 1000000.0:.1f} MB -> {added / 1000000.0:.1f} MB (read back identical)', flush=True)
    print(f'total {total[0] / 1000000000.0:.2f} GB -> {total[1] / 1000000000.0:.3f} GB')
    return 0
if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
