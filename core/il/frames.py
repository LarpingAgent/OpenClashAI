from __future__ import annotations
import base64
import copyreg
import os
import pickle
import types
from pathlib import Path
FRAME_FORMAT = 'clashai-engine-frames.v1'

def _mappingproxy(mapping: dict) -> types.MappingProxyType:
    return types.MappingProxyType(mapping)
copyreg.pickle(types.MappingProxyType, lambda proxy: (_mappingproxy, (dict(proxy),)))

def frame_path(out: Path, tag: str) -> Path:
    return out / 'frames' / tag[:2] / f'{tag}.jsonl.zst'

def save_replay(out: Path, result: dict, every: int) -> int:
    import orjson
    import zstandard
    from il.timeline import build_timeline, timeline_to_json
    calibrated = result['calibrated']
    header = {'format': FRAME_FORMAT, 'replay_tag': result['replay_tag'], 'end_tick': result['end_tick'], 'ended_at': result['ended_at'], 'every': every, 'frames': len(result['frames']), 'first_tick': result['frames'][0]['tick'] if result['frames'] else None, 'commands': result['commands'], 'queued': result['queued'], 'failures': result['failures'], 'fidelity': result['fidelity'], 'timeline': timeline_to_json(build_timeline(calibrated)), 'calibrated_pickle': base64.b64encode(pickle.dumps(calibrated, protocol=5)).decode()}
    body = b'\n'.join([orjson.dumps(header, option=orjson.OPT_NON_STR_KEYS)] + [orjson.dumps(frame) for frame in result['frames']])
    data = zstandard.ZstdCompressor(level=9).compress(body)
    path = frame_path(out, result['replay_tag'])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.part')
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return len(data)

def save_recorded(out: Path, header: dict, frames: list[dict]) -> int:
    import orjson
    import zstandard
    body = b'\n'.join([orjson.dumps(header, option=orjson.OPT_NON_STR_KEYS)] + [orjson.dumps(frame) for frame in frames])
    data = zstandard.ZstdCompressor(level=9).compress(body)
    path = frame_path(out, header['replay_tag'])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.part')
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return len(data)

def load_replay(path: Path, with_replay: bool=True) -> tuple[dict, list[dict]]:
    import orjson
    import zstandard
    lines = zstandard.ZstdDecompressor().decompress(path.read_bytes(), max_output_size=1 << 31).split(b'\n')
    header = orjson.loads(lines[0])
    encoded = header.pop('calibrated_pickle', None)
    expert = header.pop('expert_actions_pickle', None)
    if with_replay:
        if encoded is not None:
            header['calibrated'] = pickle.loads(base64.b64decode(encoded))
        if expert is not None:
            header['expert_actions'] = pickle.loads(base64.b64decode(expert))
    return (header, [orjson.loads(line) for line in lines[1:]])

def load_header(path: Path) -> dict:
    import io
    import orjson
    import zstandard
    with path.open('rb') as handle, zstandard.ZstdDecompressor().stream_reader(handle) as reader:
        line = io.BufferedReader(reader, buffer_size=1 << 20).readline()
    header = orjson.loads(line)
    header.pop('calibrated_pickle', None)
    header.pop('expert_actions_pickle', None)
    return header
