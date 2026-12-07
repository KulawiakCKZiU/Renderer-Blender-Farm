"""Agent stanowiska - renderuje klatki zlecone przez komputer nauczyciela.

Instalowany przez install_agent.ps1 do C:\\ProgramData\\BlenderFarm i uruchamiany
przy starcie systemu (Harmonogram zadań, konto SYSTEM). Łączy się sam z serwerem,
pobiera z niego właściwą wersję Blendera, pliki .blend oraz nowe wersje samego siebie.

Ręczne uruchomienie (test):  python agent.py [--master http://ADRES:8765] [--token TOKEN]
"""
import argparse
import base64
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import farm_common as fc

BASE = fc.HERE
CONFIG_PATH = os.path.join(BASE, "agent.json")
BLENDER_DIR = os.path.join(BASE, "blender")
CACHE_DIR = os.path.join(BASE, "cache")
WORK_DIR = os.path.join(BASE, "work")
LOG_PATH = os.path.join(BASE, "agent.log")
INSTALL_DIR = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "BlenderFarm")   # jak w install_agent.ps1
TASK_NAME = "BlenderFarmAgent"
# Sprzątanie po odinstalowaniu (uruchamiane po zamknięciu agenta, konto SYSTEM).
UNINSTALL_SCRIPT = r"""
Start-Sleep -Seconds 3
$base = '__BASE__'
Unregister-ScheduledTask -TaskName '""" + TASK_NAME + r"""' -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process | Where-Object {
    ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($base, [StringComparison]::OrdinalIgnoreCase)) -or
    ($_.CommandLine -and $_.CommandLine.IndexOf($base + '\agent.py', [StringComparison]::OrdinalIgnoreCase) -ge 0)
} | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
for ($i = 0; $i -lt 15 -and (Test-Path $base); $i++) {
    Remove-Item -LiteralPath $base -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $base) { Start-Sleep -Seconds 2 }
}
"""
POLL_INTERVAL = 2.0
LOCK_PORT = 50507          # zajęty port = agent już działa (jedna instancja)
MAX_CACHED_BLENDS = 5

HOST = socket.gethostname()
PROGRESS_RES = [re.compile(r"Sample (\d+)/(\d+)"), re.compile(r"Rendering (\d+) / (\d+) samples"),
                re.compile(r"Rendered (\d+)/(\d+) Tiles")]


def setup_logging():
    """Przy pythonw.exe nie ma konsoli - wszystko trafia do agent.log (max ~2 MB)."""
    if sys.stdout is None or not sys.stdout.isatty():
        try:
            if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 2 * 1024 * 1024:
                os.replace(LOG_PATH, LOG_PATH + ".old")
            f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
            sys.stdout = sys.stderr = f
        except OSError:
            pass


def log(*args):
    fc.log(time.strftime("%Y-%m-%d %H:%M:%S"), *args)


def cpu_name():
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        return ""


def keep_awake(on):
    """Nie pozwala komputerowi zasnąć w trakcie renderowania."""
    if os.name == "nt":
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


class Agent:
    def __init__(self, master, token, threads):
        self.fixed_master = master
        self.master = master
        self.token = token
        self.threads = threads
        self.lock = threading.Lock()
        self.status = "idle"
        self.message = ""
        self.task = None
        self.progress = None
        self.device = ""
        self.proc = None
        self.cancelled = False
        self.versions = {}
        self.installing = None
        self.code_hash = fc.agent_code_hash()
        self.cpu = cpu_name()
        self.refresh_versions()

    # ----------------------------------------------------------- komunikacja
    def url(self, path, **params):
        u = self.master.rstrip("/") + path
        return u + ("?" + urllib.parse.urlencode(params) if params else "")

    def request(self, path, data=None, params=None, timeout=30, ctype="application/json"):
        headers = {"X-Farm-Token": self.token, "User-Agent": "BlenderFarmAgent/1"}
        if data is not None:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.url(path, **(params or {})), data=data, headers=headers)
        return urllib.request.urlopen(req, timeout=timeout)

    def post_json(self, path, obj, timeout=30):
        with self.request(path, json.dumps(obj).encode(), timeout=timeout) as r:
            return json.loads(r.read())

    def download(self, path, dest, params=None, progress_label=None):
        part = dest + ".part"
        with self.request(path, params=params, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            last = 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                done += len(b)
                if progress_label and total and time.time() - last > 1:
                    last = time.time()
                    self.message = "%s: %d%%" % (progress_label, done * 100 // total)
        os.replace(part, dest)

    def discover(self):
        """Szuka serwera nauczyciela rozgłoszeniem UDP w sieci lokalnej."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(2)
        try:
            for target in ("255.255.255.255", "127.0.0.1"):
                try:
                    s.sendto(fc.DISCOVERY_REQUEST, (target, fc.DISCOVERY_PORT))
                except OSError:
                    pass
            while True:
                data, addr = s.recvfrom(256)
                text = data.decode(errors="replace")
                if text.startswith(fc.DISCOVERY_REPLY_PREFIX):
                    return "http://%s:%s" % (addr[0], text.split()[1])
        except (socket.timeout, OSError, IndexError):
            return None
        finally:
            s.close()

    # ------------------------------------------------------------- Blender
    def refresh_versions(self):
        self.versions = fc.find_blenders(BLENDER_DIR)
        log("Dostępne wersje Blendera:", ", ".join(sorted(self.versions)) or "brak")

    def install_blender(self, version, sha):
        """Pobiera paczkę Blendera z komputera nauczyciela i rozpakowuje ją."""
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            os.makedirs(BLENDER_DIR, exist_ok=True)
            zpath = os.path.join(CACHE_DIR, "blender-%s.zip" % version)
            label = "Pobieranie Blendera %s" % version
            self.message = label
            log(label)
            self.download("/api/agent/blender_package", zpath, {"version": version}, label)
            self.message = "Sprawdzanie Blendera %s" % version
            if fc.sha256_file(zpath) != sha:
                raise RuntimeError("zła suma kontrolna paczki")
            self.message = "Rozpakowywanie Blendera %s" % version
            dest = os.path.join(BLENDER_DIR, version)
            tmp = dest + ".tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(dest, ignore_errors=True)
            with zipfile.ZipFile(zpath) as z:
                z.extractall(tmp)
            os.replace(tmp, dest)
            open(os.path.join(dest, ".complete"), "w").close()
            os.remove(zpath)
            log("Zainstalowano Blendera", version)
            self.message = ""
        except Exception as e:
            log("Błąd instalacji Blendera", version, repr(e))
            self.message = "Błąd instalacji Blendera %s: %s" % (version, e)
        finally:
            self.refresh_versions()
            self.installing = None

    def cleanup_blenders(self, needed):
        """Usuwa pobrane wersje, których serwer już nie potrzebuje."""
        if not os.path.isdir(BLENDER_DIR) or self.installing or self.task:
            return
        for v in os.listdir(BLENDER_DIR):
            if v not in needed:
                log("Usuwam niepotrzebnego Blendera", v)
                shutil.rmtree(os.path.join(BLENDER_DIR, v), ignore_errors=True)
                self.versions.pop(v, None)

    def handle_versions(self, reply):
        needed = reply.get("needed_versions") or []
        packages = reply.get("packages") or {}
        if self.installing:
            return
        for v in needed:
            if v not in self.versions and v in packages:
                self.installing = v
                threading.Thread(target=self.install_blender, args=(v, packages[v]), daemon=True).start()
                return
        if needed and all(v in self.versions for v in needed):
            self.cleanup_blenders(set(needed))

    # ------------------------------------------------------ samoaktualizacja
    def self_update(self, expected, files=None):
        # Lista plików przychodzi z serwera - nowa wersja może mieć pliki, których ta wersja nie zna.
        files = [f for f in (files or fc.AGENT_FILES)
                 if re.fullmatch(r"[A-Za-z0-9_\-]+\.(py|json|txt)", f)] or fc.AGENT_FILES
        log("Aktualizacja agenta do", expected)
        tmp = os.path.join(BASE, "update.tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        for name in files:
            self.download("/api/agent/file", os.path.join(tmp, name), {"name": name})
        import hashlib
        h = hashlib.sha256()
        for name in files:
            with open(os.path.join(tmp, name), "rb") as f:
                h.update(name.encode() + b"\0" + f.read())
        if h.hexdigest()[:16] != expected:
            raise RuntimeError("pobrane pliki agenta się nie zgadzają")
        for name in files:
            os.replace(os.path.join(tmp, name), os.path.join(BASE, name))
        shutil.rmtree(tmp, ignore_errors=True)
        log("Restart agenta po aktualizacji")
        subprocess.Popen([sys.executable] + sys.argv, cwd=BASE,
                         creationflags=fc.CREATE_NO_WINDOW | 0x00000008)  # DETACHED_PROCESS
        os._exit(0)

    # ------------------------------------------------------- odinstalowanie
    def uninstall(self):
        """Polecenie nauczyciela: usuń agenta z tego komputera (zadanie harmonogramu, pliki, Blendera).

        Działający proces nie skasuje własnego folderu, więc sprzątanie robi osobny PowerShell,
        uruchomiony już po zamknięciu agenta. Python zostaje - mógł być potrzebny do czegoś innego.
        """
        log("Odinstalowywanie agenta na polecenie nauczyciela")
        self.cancel_current()
        try:
            self.post_json("/api/agent/uninstalled", {"host": HOST}, timeout=10)
        except Exception as e:
            log("Nie udało się powiadomić serwera:", repr(e))

        installed = os.path.normcase(os.path.abspath(BASE)) == os.path.normcase(INSTALL_DIR)
        if not installed:
            # Agent uruchomiony ręcznie z innego folderu (np. folderu z kodem) - tylko się wyłącz, nic nie kasuj.
            log("Agent nie działa z %s - pomijam usuwanie plików" % INSTALL_DIR)
            os._exit(0)
        script = UNINSTALL_SCRIPT.replace("__BASE__", INSTALL_DIR.replace("'", "''"))
        subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()],
                         cwd=os.environ.get("SystemRoot", "C:\\Windows"),
                         creationflags=fc.CREATE_NO_WINDOW | 0x00000008 | 0x00000200)  # DETACHED, NEW_PROCESS_GROUP
        os._exit(0)

    # ------------------------------------------------------------ rendering
    def blend_path(self, task):
        os.makedirs(os.path.join(CACHE_DIR, "blends"), exist_ok=True)
        path = os.path.join(CACHE_DIR, "blends", task["blend_sha"] + ".blend")
        if not os.path.exists(path):
            self.status = "downloading"
            self.download("/api/agent/blend", path, {"job": task["job"]}, "Pobieranie pliku sceny")
            if fc.sha256_file(path) != task["blend_sha"]:
                os.remove(path)
                raise RuntimeError("Plik sceny uszkodzony podczas przesyłania")
            # Trzymaj tylko kilka ostatnich scen.
            files = sorted((os.path.join(CACHE_DIR, "blends", f) for f in os.listdir(os.path.join(CACHE_DIR, "blends"))),
                           key=os.path.getmtime, reverse=True)
            for old in files[MAX_CACHED_BLENDS:]:
                try:
                    os.remove(old)
                except OSError:
                    pass
        else:
            os.utime(path)
        return path

    def run_task(self, task):
        key = (task["job"], task.get("key"))
        what = ("kafelek %s" % task["key"]) if task.get("tile") else ("klatka %s" % task["frame"])
        log("Zadanie", task["name"], what)
        tail = []
        try:
            keep_awake(True)
            exe = self.versions.get(task["version"])
            if not exe:
                raise RuntimeError("Brak Blendera %s na stanowisku" % task["version"])
            blend = self.blend_path(task)
            if self.cancelled:
                return
            out_dir = os.path.join(WORK_DIR, "out")
            shutil.rmtree(out_dir, ignore_errors=True)
            os.makedirs(out_dir)
            self.status, self.progress, self.message = "rendering", 0, ""
            env = dict(os.environ, BF_USE_GPU="1" if task.get("use_gpu") else "0", BF_THREADS=str(self.threads))
            env.pop("BF_TILE", None)
            if task.get("tile"):
                env["BF_TILE"] = json.dumps(task["tile"])
            cmd = [exe, "-b", "--disable-autoexec", blend,
                   "--python", os.path.join(BASE, "render_setup.py"),
                   "-o", os.path.join(out_dir, "frame_#####"), "-F", task["format"], "-x", "1",
                   "-f", str(task["frame"])]
            t0 = time.time()
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                         cwd=WORK_DIR, text=True, errors="replace", bufsize=1,
                                         creationflags=fc.CREATE_NO_WINDOW | fc.BELOW_NORMAL_PRIORITY_CLASS)
            for line in self.proc.stdout:
                line = line.rstrip()
                tail.append(line)
                del tail[:-60]
                if line.startswith("BF_DEVICE"):
                    self.device = line[len("BF_DEVICE"):].strip()
                for rx in PROGRESS_RES:
                    m = rx.search(line)
                    if m and int(m.group(2)):
                        self.progress = min(99.0, int(m.group(1)) * 100.0 / int(m.group(2)))
                        break
            code = self.proc.wait()
            self.proc = None
            if self.cancelled:
                log("Klatka anulowana przez serwer")
                return
            outputs = [f for f in os.listdir(out_dir) if f.startswith("frame_")]
            if code != 0 or not outputs:
                raise RuntimeError("Blender zakończył się błędem (kod %s)" % code)
            out = os.path.join(out_dir, outputs[0])
            self.progress = 100
            with open(out, "rb") as f:
                data = f.read()
            with self.request("/api/agent/result", data, timeout=120, ctype="application/octet-stream",
                              params={"host": HOST, "job": task["job"], "key": task["key"], "frame": task["frame"],
                                      "device": self.device}) as r:
                r.read()
            log("%s gotowa w %.1f s" % (what.capitalize(), time.time() - t0))
        except Exception as e:
            if not self.cancelled:
                log("Błąd:", what, repr(e))
                try:
                    self.post_json("/api/agent/fail", {"host": HOST, "job": task["job"], "key": task["key"], "frame": task["frame"],
                                                       "error": str(e), "log": "\n".join(tail)})
                except Exception:
                    pass
        finally:
            keep_awake(False)
            with self.lock:
                if self.task and (self.task["job"], self.task.get("key")) == key:
                    self.task = None
                self.proc = None
                self.status, self.progress = "idle", None

    def cancel_current(self):
        with self.lock:
            self.cancelled = True
            if self.proc and self.proc.poll() is None:
                log("Przerywam renderowanie na polecenie serwera")
                try:
                    self.proc.kill()
                except OSError:
                    pass

    # -------------------------------------------------------------- pętla
    def poll_once(self):
        status = self.status
        if status == "idle" and not self.versions:
            status = "updating" if self.installing else "no_blender"
        msg = {"host": HOST, "status": status, "message": self.message,
               "task": {"job": self.task["job"], "key": self.task.get("key"), "frame": self.task["frame"]} if self.task else None,
               "progress": self.progress, "versions": sorted(self.versions, key=fc.version_key),
               "device": self.device, "cpu": self.cpu, "code_hash": self.code_hash,
               "protocol": fc.PROTOCOL_VERSION}
        sent_task = msg["task"]
        reply = self.post_json("/api/agent/poll", msg)
        if reply.get("uninstall"):
            self.uninstall()      # nie wraca

        if reply.get("cancel") and sent_task and self.task and \
                (self.task["job"], self.task.get("key")) == (sent_task["job"], sent_task["key"]):
            self.cancel_current()
        task = reply.get("task")
        if task:
            with self.lock:
                self.task = task
                self.cancelled = False
                self.status = "downloading"
                self.progress = None
            threading.Thread(target=self.run_task, args=(task,), daemon=True).start()
        self.handle_versions(reply)
        if reply.get("code_hash") and reply["code_hash"] != self.code_hash and not self.task and not self.installing:
            try:
                self.self_update(reply["code_hash"], reply.get("agent_files"))
            except Exception as e:
                log("Nie udało się zaktualizować agenta:", repr(e))

    def run(self):
        failures = 0
        while True:
            if not self.master:
                self.master = self.discover()
                if not self.master:
                    time.sleep(5)
                    continue
                log("Znaleziono serwer:", self.master)
            try:
                self.poll_once()
                if failures:
                    log("Połączono z serwerem", self.master)
                failures = 0
            except urllib.error.HTTPError as e:
                failures += 1
                if e.code == 403:
                    log("Serwer odrzucił token - sprawdź agent.json")
                    time.sleep(30)
            except Exception as e:
                failures += 1
                if failures in (1, 10) or failures % 100 == 0:
                    log("Brak połączenia z serwerem", self.master, repr(e))
                if failures % 5 == 0:
                    # Może serwer zmienił adres IP - poszukaj go w sieci.
                    found = self.discover()
                    if found and found != self.master:
                        log("Serwer znaleziony pod nowym adresem:", found)
                        self.master = found
                    elif not found and self.fixed_master:
                        self.master = self.fixed_master
            time.sleep(POLL_INTERVAL if failures == 0 else min(10, POLL_INTERVAL * (1 + failures)))


def main():
    p = argparse.ArgumentParser(description="Agent farmy renderującej Blender")
    p.add_argument("--master", help="adres serwera, np. http://192.168.1.10:8765 (domyślnie: wykrywanie w sieci)")
    p.add_argument("--token", help="token z panelu nauczyciela")
    p.add_argument("--threads", type=int, help="liczba wątków CPU (0 = wszystkie)")
    args = p.parse_args()

    setup_logging()
    # Jedna instancja na komputer.
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    for _ in range(20):
        try:
            guard.bind(("127.0.0.1", LOCK_PORT))
            break
        except OSError:
            time.sleep(1)
    else:
        log("Agent już działa na tym komputerze - kończę.")
        return

    cfg = fc.load_json(CONFIG_PATH, {})
    master = args.master or cfg.get("master") or None
    token = args.token or cfg.get("token")
    threads = args.threads if args.threads is not None else int(cfg.get("threads", 0))
    if not token:
        log("Brak tokenu - uruchom install_agent.ps1 albo podaj --token")
        return
    for d in (BLENDER_DIR, CACHE_DIR, WORK_DIR):
        os.makedirs(d, exist_ok=True)
    log("Agent uruchomiony na", HOST, "serwer:", master or "(wykrywanie)")
    Agent(master, token, threads).run()


if __name__ == "__main__":
    main()
