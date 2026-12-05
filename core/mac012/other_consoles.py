from __future__ import annotations
import os
import re
import subprocess
import sys

def serials_in_use(exclude_pid: int | None=None) -> set[str]:
    if sys.platform == 'win32':
        return set()
    try:
        out = subprocess.run(['ps', '-axww', '-o', 'pid=,command='], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    mine = exclude_pid or os.getpid()
    used = set()
    for line in out.splitlines():
        pid, _, command = line.strip().partition(' ')
        if not pid.isdigit() or int(pid) == mine or (not re.search('(^|/|\\s)mac012/console\\.py\\b', command)):
            continue
        try:
            env = subprocess.run(['ps', 'eww', '-p', pid, '-o', 'command='], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        found = re.search('\\bCR_MUMU_SERIAL=(\\S+)', env)
        if found:
            used.add(found.group(1))
    return used

def taken(serial: str) -> bool:
    return serial in serials_in_use()
if __name__ == '__main__':
    busy = [s for s in sys.argv[1:] if s in serials_in_use()]
    for s in busy:
        print(s)
    sys.exit(1 if busy else 0)
