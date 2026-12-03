"""Wspólny kod serwera nauczyciela (master) i agenta stanowiska.

Tylko biblioteka standardowa Pythona - nic nie trzeba doinstalowywać.
"""
import hashlib
import json
import os
import re
import subprocess
import sys

PROTOCOL_VERSION = 1
DEFAULT_HTTP_PORT = 8765
DISCOVERY_PORT = 50506
DISCOVERY_REQUEST = b"BLENDERFARM_DISCOVER"
DISCOVERY_REPLY_PREFIX = "BLENDERFARM_MASTER"

# Pliki agenta rozsyłane przez serwer (instalacja i samoaktualizacja agentów).
AGENT_FILES = ["agent.py", "farm_common.py", "render_setup.py"]

HERE = os.path.dirname(os.path.abspath(__file__))

# Domyślny katalog agenta na stanowisku (tam trafiają też pobrane wersje Blendera).
AGENT_HOME = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "BlenderFarm")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000 if os.name == "nt" else 0

VERSION_RE = re.compile(r"Blender (\d+\.\d+\.\d+)")


def version_key(v):
    try:
        return tuple(int(x) for x in v.split("."))
    except (ValueError, AttributeError):
        return (0,)


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def agent_code_hash():
    """Skrót plików agenta - gdy się zmieni, agenci pobiorą nowy kod."""
    h = hashlib.sha256()
    for name in AGENT_FILES:
        with open(os.path.join(HERE, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read())
    return h.hexdigest()[:16]


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def blender_version_of(exe):
    """Zwraca wersję (np. '5.2.2') wskazanego blender.exe albo None."""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             timeout=60, creationflags=CREATE_NO_WINDOW,
                             errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = VERSION_RE.search(out)
    return m.group(1) if m else None


def find_blenders(managed_dir):
    """Znajduje dostępne instalacje Blendera: {wersja: ścieżka do blender.exe}.

    Najpierw wersje pobrane przez farmę (managed_dir/<wersja>/.../blender.exe),
    potem zainstalowane w systemie (Program Files).
    """
    found = {}
    if os.path.isdir(managed_dir):
        for ver in os.listdir(managed_dir):
            vdir = os.path.join(managed_dir, ver)
            if not os.path.isdir(vdir) or not os.path.exists(os.path.join(vdir, ".complete")):
                continue
            for root, _dirs, files in os.walk(vdir):
                if "blender.exe" in files:
                    found[ver] = os.path.join(root, "blender.exe")
                    break
    roots = []
    for env in ("ProgramFiles", "ProgramW6432"):
        p = os.environ.get(env)
        if p:
            roots.append(os.path.join(p, "Blender Foundation"))
    for root in dict.fromkeys(roots):
        if not os.path.isdir(root):
            continue
        for d in os.listdir(root):
            exe = os.path.join(root, d, "blender.exe")
            if os.path.exists(exe) and exe not in found.values():
                ver = blender_version_of(exe)
                if ver and ver not in found:
                    found[ver] = exe
    return found


def log(*args):
    if sys.stdout is not None:  # pythonw.exe nie ma konsoli
        try:
            print(*args, flush=True)
        except OSError:
            pass
