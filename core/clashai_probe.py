import faulthandler
import os
import sys
import time
from pathlib import Path
faulthandler.dump_traceback_later(90, exit=True)
started = time.time()
sys.path.insert(0, str(Path(__file__).resolve().parent / 'mac012'))
steps = []

def load():
    for name in ('numpy', 'zstandard', 'orjson', 'cryptography', 'model_server', 'tap_points'):
        t = time.time()
        __import__(name)
        steps.append(f'{name} {time.time() - t:.1f} s')
if 'thread' in sys.argv[1:]:
    import threading
    worker = threading.Thread(target=load)
    worker.start()
    worker.join()
else:
    load()
print('loaded: ' + ', '.join(steps), file=sys.stderr, flush=True)
faulthandler.cancel_dump_traceback_later()
os._exit(0)
