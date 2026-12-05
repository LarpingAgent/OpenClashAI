import sys

def detach() -> None:
    if sys.platform != 'win32':
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    nul = kernel32.CreateFileW('NUL', 2147483648 | 1073741824, 3, None, 3, 0, None)
    if nul and nul != ctypes.c_void_p(-1).value:
        kernel32.SetStdHandle(4294967286, nul)

def quiet_children() -> None:
    if sys.platform != 'win32':
        return
    import subprocess
    original = subprocess.Popen.__init__
    if getattr(original, '_clashai_quiet', False):
        return

    def __init__(self, *args, **kwargs):
        flags = int(kwargs.get('creationflags') or 0)
        if not flags & 16:
            kwargs['creationflags'] = flags | 134217728
        original(self, *args, **kwargs)
    __init__._clashai_quiet = True
    subprocess.Popen.__init__ = __init__
detach()
quiet_children()
