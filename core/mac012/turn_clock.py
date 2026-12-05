from __future__ import annotations
import json
import subprocess
import threading
import time
from collections import deque
import mac_profile as _profile
AIM_MS = 370
TOUCH_TO_UP_US = 44500
CERTAIN_MIN_TICKS = 22
CERTAIN_DIGIT = 2

def certain_land(moment: int) -> int:
    land = moment + CERTAIN_MIN_TICKS
    return land + (CERTAIN_DIGIT - land) % 10

class TurnClock:

    def __init__(self, adb, serial) -> None:
        self.adb, self.serial = (adb, serial)
        self.lock = threading.Lock()
        self.arrivals: deque = deque(maxlen=200)
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        from native_core.mumu_live_protocol import verify_runtime
        while True:
            try:
                pid = verify_runtime(self.adb, self.serial)['pid']
                args = f'{pid} {hex(_profile.MANAGER_RVA)} {hex(_profile.ROOT_CONTEXT_OFFSET)} 1000 3600'
                import device_tools as DT
                from mac_profile import root_shell
                if DT.active():
                    process = DT.popen(self.adb, self.serial, 'turn_clock', args, root=lambda c: root_shell(c, self.adb, self.serial))
                else:
                    process = subprocess.Popen([str(self.adb), '-s', self.serial, 'shell', root_shell(f'/data/local/tmp/turn_clock {args}', self.adb, self.serial)], stdout=subprocess.PIPE, text=True, bufsize=1)
                last = None
                for line in process.stdout:
                    if not line.startswith('{'):
                        continue
                    row = json.loads(line)
                    received = row.get('received')
                    if received is None:
                        continue
                    if last is not None and received != last:
                        with self.lock:
                            self.arrivals.append((int(row['us']), int(received)))
                    last = received
            except Exception:
                pass
            time.sleep(2)

    def arrival(self, received: int) -> int | None:
        with self.lock:
            return next((us for us, r in reversed(self.arrivals) if r == received), None)

    def newest(self) -> int | None:
        with self.lock:
            return self.arrivals[-1][1] if self.arrivals else None

    def touch_at(self, land: int, now_us: int, ready_us: int=0) -> tuple[str, int | None]:
        received = land - 13
        arrived = self.arrival(received)
        if arrived is None:
            newest = self.newest()
            return ('wait', None) if newest is None or newest < received else ('missed', None)
        start = arrived + AIM_MS * 1000 - TOUCH_TO_UP_US
        if start < max(now_us + 5000, ready_us):
            return ('missed', None)
        return ('tap', start)
