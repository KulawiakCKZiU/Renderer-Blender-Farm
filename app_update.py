"""Aktualizacja aplikacji farmy z repozytorium na GitHubie (tylko komputer nauczyciela).

Serwer porównuje najnowszy commit z gałęzi z zapamiętanym. Jeśli jest nowszy, pobiera
archiwum ZIP tego commita i porównuje pliki z lokalnymi. Zmienione pliki są podmieniane,
gdy farma nic nie renderuje. Potem serwer restartuje się (kod wyjścia 3, aplikacja
„Farma renderujaca.exe” uruchamia go ponownie). Stanowiska pobierają nowego agenta
z komputera nauczyciela same, tak jak dotąd.

Nigdy nie są ruszane: folder data (zadania, ustawienia, paczki Blendera), instalatory stanowisk.
"""
import hashlib
import io
import json
import os
import shutil
import time
import urllib.error
import urllib.request
import zipfile

import farm_common as fc

DEFAULT_REPO = "KulawiakCKZiU/Renderer-Blender-Farm"
DEFAULT_BRANCH = "main"
PROTECTED = {"data", "instalator stanowiska", ".git", "__pycache__", ".claude"}
REQUIRED = ("master.py", "agent.py", "farm_common.py", "web/index.html")
MAX_ZIP = 100 * 1024 * 1024
LAUNCHER_EXE = "Farma renderujaca.exe"
RESTART_EXIT_CODE = 3

state = {"status": "idle", "local": None, "remote": None, "remote_date": None, "remote_message": None,
         "checked": None, "error": None, "changed": []}
_pending = {}   # ścieżka względna -> zawartość (bajty) czekająca na instalację


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "BlenderFarm-Updater/1",
                                               "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def _digest(data):
    # Porównanie bez różnic końców linii (git na Windows może zamieniać LF na CRLF).
    if b"\0" not in data[:8000]:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def _local_digest(rel):
    p = os.path.join(fc.HERE, rel)
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return _digest(f.read())


def check(settings):
    """Sprawdza GitHub. Zwraca True, gdy czeka aktualizacja do zainstalowania."""
    repo = settings.get("app_repo") or DEFAULT_REPO
    branch = settings.get("app_branch") or DEFAULT_BRANCH
    state.update(status="checking", error=None, local=settings.get("app_commit"))
    try:
        info = json.loads(_get("https://api.github.com/repos/%s/commits/%s" % (repo, branch)).read())
        sha = info["sha"]
        state.update(remote=sha, remote_date=info["commit"]["committer"]["date"],
                     remote_message=info["commit"]["message"].splitlines()[0][:120], checked=time.time())
        if sha == settings.get("app_commit") and not _pending:
            state.update(status="current", changed=[])
            return False
        with _get("https://codeload.github.com/%s/zip/%s" % (repo, sha), timeout=120) as r:
            data = r.read(MAX_ZIP + 1)
        if len(data) > MAX_ZIP:
            raise RuntimeError("Archiwum aktualizacji jest podejrzanie duże")
        files = {}
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                if name.endswith("/"):
                    continue
                parts = name.split("/")[1:]           # pomiń folder główny „repo-sha/”
                if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
                    continue
                if parts[0].lower() in PROTECTED or parts[-1].lower().endswith((".part", ".pyc")):
                    continue
                files["/".join(parts)] = z.read(name)
        missing = [f for f in REQUIRED if f not in files]
        if missing:
            raise RuntimeError("W repozytorium brakuje plików: " + ", ".join(missing))
        changed = sorted(rel for rel, content in files.items() if _digest(content) != _local_digest(rel))
        if changed and os.path.isdir(os.path.join(fc.HERE, ".git")):
            # Folder, w którym powstaje kod (repozytorium git): nie nadpisuj zmian, które
            # mogły jeszcze nie trafić na GitHub. Aktualizacja idzie tu przez git.
            _pending.clear()
            state.update(status="dev", changed=changed)
            return False
        _pending.clear()
        _pending.update({rel: files[rel] for rel in changed})
        _pending["__sha__"] = sha.encode()
        if not changed:
            settings["app_commit"] = sha
            _pending.clear()
            state.update(status="current", changed=[], local=sha)
            return False
        state.update(status="ready", changed=changed)
        return True
    except urllib.error.HTTPError as e:
        msg = {409: "Repozytorium na GitHubie jest jeszcze puste.",
               404: "Nie znaleziono repozytorium %s (gałąź %s)." % (repo, branch),
               403: "GitHub chwilowo ogranicza liczbę zapytań – spróbuję później."}.get(e.code, str(e))
        state.update(status="error", error=msg, checked=time.time())
        return False
    except Exception as e:
        state.update(status="error", error="Nie udało się sprawdzić aktualizacji: %s" % e, checked=time.time())
        return False


def install(settings):
    """Podmienia zmienione pliki. Zwraca listę zmienionych plików (pusta = nic do zrobienia)."""
    if not _pending:
        return []
    sha = _pending.pop("__sha__").decode()
    done = []
    state["status"] = "installing"
    try:
        for rel, content in sorted(_pending.items()):
            dest = os.path.join(fc.HERE, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if rel == LAUNCHER_EXE and os.path.exists(dest):
                # Działającego .exe nie można nadpisać, ale można zmienić mu nazwę.
                old = dest + ".old"
                if os.path.exists(old):
                    try:
                        os.remove(old)
                    except OSError:
                        old = dest + ".%d.old" % int(time.time())
                os.replace(dest, old)
            tmp = dest + ".part"
            with open(tmp, "wb") as f:
                f.write(content)
            os.replace(tmp, dest)
            done.append(rel)
        settings["app_commit"] = sha
        _pending.clear()
        state.update(status="installed", local=sha, changed=done)
    except Exception as e:
        state.update(status="error", error="Instalacja aktualizacji nie powiodła się: %s" % e)
        _pending["__sha__"] = sha.encode()
        raise
    return done


def cleanup_old_files():
    for f in os.listdir(fc.HERE):
        if f.endswith(".old") or f.endswith(".part"):
            try:
                os.remove(os.path.join(fc.HERE, f))
            except OSError:
                pass   # stary .exe może jeszcze działać - usuniemy go następnym razem


def has_pending():
    return bool(_pending)
