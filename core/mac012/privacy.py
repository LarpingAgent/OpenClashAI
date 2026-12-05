from __future__ import annotations
_HOME_RE = None

def private_paths(text):
    import os
    import re
    global _HOME_RE
    if not isinstance(text, str) or not text:
        return text
    home = os.path.expanduser('~')
    if home and home not in ('~', '/', '\\'):
        for form in {home, home.replace('\\', '/'), home.replace('\\', '\\\\')}:
            text = text.replace(form, '~')
    if _HOME_RE is None:
        _HOME_RE = re.compile('(?i)(?:[a-z]:)?(?:\\\\\\\\|\\\\|/)(?:users|documents and settings)(?:\\\\\\\\|\\\\|/)[^\\\\/\\r\\n"\\\'<>|:*?]+|/hom[e]/[^/\\s"\\\']+|/var/roo[t]')
    return _HOME_RE.sub('~', text)
