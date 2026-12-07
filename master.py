"""Serwer nauczyciela - zarządza stanowiskami, kolejką klatek i wersją Blendera.

Uruchomienie:  python master.py   (panel: http://localhost:8765)

Agenci łączą się DO serwera (odpytywanie co 2 s), więc wyjątek w zaporze
potrzebny jest tylko na komputerze nauczyciela (TCP 8765, UDP 50506).
Panel sterowania jest dostępny wyłącznie z komputera nauczyciela (localhost).
"""
import hmac
import html
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app_update
import farm_common as fc

DATA = os.path.join(fc.HERE, "data")
JOBS_DIR = os.path.join(DATA, "jobs")
UPLOADS_DIR = os.path.join(DATA, "uploads")
PACKAGES_DIR = os.path.join(DATA, "blender_packages")
SETTINGS_PATH = os.path.join(DATA, "settings.json")
for _d in (DATA, JOBS_DIR, UPLOADS_DIR, PACKAGES_DIR):
    os.makedirs(_d, exist_ok=True)

RELEASE_URL = "https://download.blender.org/release/"
# Python dla stanowisk: komputer nauczyciela pobiera instalator raz i rozdaje go w sieci szkolnej.
# Stanowisko sprawdza podpis cyfrowy Python Software Foundation przed uruchomieniem.
PYTHON_VERSION = "3.13.11"
PYTHON_URL = "https://www.python.org/ftp/python/%s/python-%s-amd64.exe" % (PYTHON_VERSION, PYTHON_VERSION)
PYTHON_LOCK = threading.Lock()
AGENT_TIMEOUT = 30          # s bez kontaktu -> stanowisko offline, klatki wracają do kolejki
MAX_ATTEMPTS = 3            # tyle prób na klatkę, potem "błąd"
UPDATE_CHECK_EVERY = 6 * 3600
APP_CHECK_EVERY = 3 * 3600
# Uruchomiony przez „Farma renderujaca.exe”, który po aktualizacji sam uruchomi serwer ponownie.
UNDER_LAUNCHER = os.environ.get("BF_LAUNCHER") == "1"
IMAGE_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "OPEN_EXR": ".exr", "TIFF": ".tif"}
DEFAULT_OVERLAP = 16        # px zapasu wokół kafelka - usuwa szwy po odszumianiu
MAX_TILES = 256
LAUNCHER_EXE = "Farma renderujaca.exe"
STATION_MARKER = b"BLENDERFARM" + b"_STATION_" + b"CONFIG:"   # musi zgadzać się z launcher\FarmaRenderujaca.cs

LOCK = threading.RLock()
MASTER_HOST = socket.gethostname()

settings = fc.load_json(SETTINGS_PATH, {})
settings.setdefault("token", secrets.token_urlsafe(12))
settings.setdefault("port", fc.DEFAULT_HTTP_PORT)
settings.setdefault("auto_update", True)
settings.setdefault("target_version", None)
settings.setdefault("stations", {})      # host -> {"label": "..."}
settings.setdefault("selected", [])
settings.setdefault("app_auto_update", True)       # aktualizacje aplikacji z GitHuba
settings.setdefault("app_repo", app_update.DEFAULT_REPO)
settings.setdefault("app_branch", app_update.DEFAULT_BRANCH)
fc.save_json(SETTINGS_PATH, settings)

agents = {}      # host -> stan zgłoszony przez agenta (tylko w pamięci)
jobs = {}        # id -> zadanie (zapisywane w data/jobs/<id>/job.json)
uploads = {}     # id -> informacje o przesłanym pliku .blend
package = {"version": None, "status": "none", "progress": 0, "error": None, "sha256": None}
update_info = {"latest": None, "checked": None, "error": None}


def save_settings():
    with LOCK:
        fc.save_json(SETTINGS_PATH, settings)


# --------------------------------------------------------------------- zadania

def job_dir(jid):
    return os.path.join(JOBS_DIR, jid)


def save_job(job):
    fc.save_json(os.path.join(job_dir(job["id"]), "job.json"), job)


def load_jobs():
    for jid in os.listdir(JOBS_DIR):
        job = fc.load_json(os.path.join(job_dir(jid), "job.json"), None)
        if not job:
            continue
        for fr in job["frames"].values():
            if fr["s"] == "rendering":          # serwer był wyłączony w trakcie
                fr["s"], fr["a"] = "pending", None
        jobs[jid] = job
        if job["status"] == "stitching":
            start_stitch(job)
        if job.get("video", {}).get("s") == "encoding":   # serwer wyłączony w trakcie składania filmu
            start_video(job, job["video"].get("fps"))


def finish_job_if_complete(job):
    if job["status"] != "running":
        return
    states = [f["s"] for f in job["frames"].values()]
    if all(s in ("done", "failed") for s in states):
        if job.get("kind") == "still" and "failed" not in states:
            start_stitch(job)
            return
        job["status"] = "failed" if "failed" in states else "done"
        job["finished"] = time.time()
        if job["status"] == "done" and job.get("make_video") and job.get("kind", "anim") == "anim":
            start_video(job)


# ---------------------------------------------------------------------- film

def video_path(job):
    safe = safe_filename(job["name"], "film")
    return os.path.join(job_dir(job["id"]), "video", safe + ".mp4")


def done_frame_files(job):
    ext = IMAGE_FORMATS[job["format"]]
    d = os.path.join(job_dir(job["id"]), "frames")
    files = [os.path.join(d, "frame_%05d%s" % (int(k), ext))
             for k, f in sorted(job["frames"].items(), key=lambda kv: int(kv[0])) if f["s"] == "done"]
    return [f for f in files if os.path.isfile(f)]


def start_video(job, fps=None):
    job["video"] = {"s": "encoding", "fps": fps or job.get("fps") or 24, "t0": time.time()}
    save_job(job)
    threading.Thread(target=encode_job, args=(job["id"],), daemon=True).start()


def encode_job(jid):
    """Składa gotowe klatki w film MP4 Blenderem na komputerze nauczyciela."""
    job = jobs.get(jid)
    if not job:
        return
    error, out = None, video_path(job)
    try:
        exe = local_blender_exe(job["version"])
        if not exe:
            raise RuntimeError("Do złożenia filmu potrzebny jest Blender na komputerze nauczyciela "
                               "(zainstaluj agenta także na tym komputerze).")
        files = done_frame_files(job)
        if len(files) < 2:
            raise RuntimeError("Za mało gotowych klatek, żeby złożyć film.")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out[:-4] + ".tmp.mp4"
        cfg_path = os.path.join(job_dir(jid), "video.json")
        fc.save_json(cfg_path, {"files": files, "out": tmp, "fps": job["video"]["fps"]})
        res = subprocess.run([exe, "-b", "--factory-startup", "--python", os.path.join(fc.HERE, "encode_video.py"),
                              "--", cfg_path], capture_output=True, text=True, errors="replace",
                             timeout=3600, creationflags=fc.CREATE_NO_WINDOW)
        if "BF_VIDEO_OK" not in res.stdout:
            msg = [ln for ln in res.stdout.splitlines() if "BF_VIDEO_ERROR" in ln or "Error" in ln]
            raise RuntimeError("Składanie filmu nie powiodło się: " +
                               (msg[-1].replace("BF_VIDEO_ERROR", "").strip() if msg else "kod %s" % res.returncode))
        os.replace(tmp, out)
    except Exception as e:
        error = str(e)
    with LOCK:
        v = job.setdefault("video", {})
        v.update(s="failed" if error else "done", error=error,
                 size=None if error else os.path.getsize(out), frames=None if error else len(files),
                 t=round(time.time() - v.get("t0", time.time()), 1))
        save_job(job)


# ------------------------------------------------------------------- kafelki

def tile_format(job):
    """Kafelki zawsze bezstratnie; dopiero gotowy obraz zapisujemy w formacie wybranym przez nauczyciela."""
    return "OPEN_EXR" if job["format"] == "OPEN_EXR" else "PNG"


def make_tiles(W, H, cols, rows, overlap):
    tiles = []
    for j in range(rows):            # od dołu (układ współrzędnych Blendera)
        for i in range(cols):
            x0, x1 = W * i // cols, W * (i + 1) // cols
            y0, y1 = H * j // rows, H * (j + 1) // rows
            tiles.append({"x0": x0, "x1": x1, "y0": y0, "y1": y1,
                          "px0": max(0, x0 - overlap), "px1": min(W, x1 + overlap),
                          "py0": max(0, y0 - overlap), "py1": min(H, y1 + overlap)})
    return tiles


def auto_grid(W, H, stations):
    """Ok. 3 kafelki na stanowisko (lepsze wyrównanie pracy), kafelki zbliżone do kwadratu."""
    n = max(4, min(64, stations * 3))
    cols = max(1, round((n * W / H) ** 0.5))
    rows = max(1, -(-n // cols))
    return min(cols, W // 16 or 1), min(rows, H // 16 or 1)


def tile_path(job, key):
    ext = IMAGE_FORMATS[tile_format(job)]
    return os.path.join(job_dir(job["id"]), "tiles", "tile_%03d%s" % (int(key), ext))


def final_path(job):
    return os.path.join(job_dir(job["id"]), "frames", "frame_%05d%s" % (job["frame"], IMAGE_FORMATS[job["format"]]))


def start_stitch(job):
    job["status"] = "stitching"
    save_job(job)
    threading.Thread(target=stitch_job, args=(job["id"],), daemon=True).start()


def stitch_job(jid):
    """Skleja kafelki w Blenderze na komputerze nauczyciela."""
    job = jobs.get(jid)
    if not job:
        return
    error = None
    try:
        exe = local_blender_exe(job["version"])
        if not exe:
            raise RuntimeError("Do sklejenia obrazu potrzebny jest Blender na komputerze nauczyciela "
                               "(zainstaluj agenta także na tym komputerze).")
        os.makedirs(os.path.dirname(final_path(job)), exist_ok=True)
        cfg = {"W": job["W"], "H": job["H"], "out": final_path(job), "format": job["format"],
               "tiles": [dict(t, path=tile_path(job, i)) for i, t in enumerate(job["tiles"])]}
        cfg_path = os.path.join(job_dir(jid), "stitch.json")
        fc.save_json(cfg_path, cfg)
        res = subprocess.run([exe, "-b", "--factory-startup", "--python", os.path.join(fc.HERE, "stitch.py"),
                              "--", cfg_path], capture_output=True, text=True, errors="replace",
                             timeout=900, creationflags=fc.CREATE_NO_WINDOW)
        if "BF_STITCH_OK" not in res.stdout:
            msg = [ln for ln in res.stdout.splitlines() if "BF_STITCH_ERROR" in ln or "Error" in ln]
            raise RuntimeError("Sklejanie nie powiodło się: " + (msg[-1] if msg else "kod %s" % res.returncode))
    except Exception as e:
        error = str(e)
    with LOCK:
        job["status"] = "failed" if error else "done"
        job["error"] = error
        job["finished"] = time.time()
        save_job(job)


def requeue_frames_of(host, reason):
    """Klatki przypisane do stanowiska wracają do kolejki."""
    for job in jobs.values():
        changed = False
        for fr in job["frames"].values():
            if fr["s"] == "rendering" and fr["a"] == host:
                fr["s"], fr["a"] = "pending", None
                fr["err"] = reason
                changed = True
        if changed:
            save_job(job)


def next_task_for(host, versions):
    """Wybiera następną klatkę dla bezczynnego stanowiska (najstarsze zadanie pierwsze)."""
    for job in sorted(jobs.values(), key=lambda j: j["created"]):
        if job["status"] != "running" or job["version"] not in versions:
            continue
        pending = [int(k) for k, f in job["frames"].items() if f["s"] == "pending"]
        if not pending:
            continue
        # Unikaj klatek, które temu stanowisku już się nie udały.
        pending.sort()
        key = next((n for n in pending if host not in job["frames"][str(n)].get("failed_on", [])),
                   pending[0])
        fr = job["frames"][str(key)]
        fr.update(s="rendering", a=host, t0=time.time(), n=fr["n"] + 1)
        save_job(job)
        task = {"job": job["id"], "key": str(key), "frame": key, "version": job["version"],
                "blend_sha": job["blend_sha"], "format": job["format"],
                "use_gpu": job["use_gpu"], "name": job["name"]}
        if job.get("kind") == "still":
            t = job["tiles"][key]
            task.update(frame=job["frame"], format=tile_format(job),
                        tile={"px0": t["px0"], "px1": t["px1"], "py0": t["py0"], "py1": t["py1"],
                              "W": job["W"], "H": job["H"]})
        return task
    return None


def needed_versions():
    vs = {j["version"] for j in jobs.values() if j["status"] == "running"}
    if settings.get("target_version"):
        vs.add(settings["target_version"])
    return sorted(vs, key=fc.version_key)


# ------------------------------------------------------------ wersje Blendera

def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "BlenderFarm/1"})
    return urllib.request.urlopen(req, timeout=timeout)


def check_latest_blender():
    """Najnowsza stabilna wersja dla Windows x64 z download.blender.org."""
    html = http_get(RELEASE_URL).read().decode("utf-8", "replace")
    series = sorted(set(re.findall(r'href="Blender(\d+\.\d+)/"', html)), key=fc.version_key, reverse=True)
    for s in series[:3]:
        page = http_get(RELEASE_URL + "Blender%s/" % s).read().decode("utf-8", "replace")
        vers = re.findall(r'href="blender-(\d+\.\d+\.\d+)-windows-x64\.zip"', page)
        if vers:
            v = max(vers, key=fc.version_key)
            return v, "%sBlender%s/" % (RELEASE_URL, s)
    raise RuntimeError("Nie znaleziono wersji Blendera dla Windows na blender.org")


def package_path(version):
    return os.path.join(PACKAGES_DIR, "blender-%s-windows-x64.zip" % version)


def available_packages():
    """Zweryfikowane paczki gotowe do wysłania agentom: {wersja: sha256}."""
    out = {}
    for f in os.listdir(PACKAGES_DIR):
        m = re.match(r"blender-(\d+\.\d+\.\d+)-windows-x64\.zip$", f)
        sha = os.path.join(PACKAGES_DIR, f + ".sha256")
        if m and os.path.exists(sha):
            with open(sha) as fh:
                out[m.group(1)] = fh.read().strip()
    return out


def ensure_package(version):
    """Pobiera oficjalną paczkę ZIP Blendera i weryfikuje sumę SHA-256."""
    path = package_path(version)
    sha_path = path + ".sha256"
    with LOCK:
        if package["version"] == version and package["status"] in ("downloading", "ready"):
            return
        if os.path.exists(path) and os.path.exists(sha_path):
            package.update(version=version, status="ready", progress=100, error=None,
                           sha256=open(sha_path).read().strip())
            return
        package.update(version=version, status="downloading", progress=0, error=None, sha256=None)
    try:
        series = ".".join(version.split(".")[:2])
        base = "%sBlender%s/" % (RELEASE_URL, series)
        sums = http_get(base + "blender-%s.sha256" % version).read().decode()
        fname = os.path.basename(path)
        expected = next((ln.split()[0] for ln in sums.splitlines() if ln.strip().endswith(fname)), None)
        if not expected:
            raise RuntimeError("Brak sumy kontrolnej dla " + fname)
        part = path + ".part"
        with http_get(base + fname, timeout=60) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                done += len(b)
                if total:
                    package["progress"] = int(done * 100 / total)
        if fc.sha256_file(part) != expected:
            os.remove(part)
            raise RuntimeError("Suma kontrolna pobranej paczki się nie zgadza")
        os.replace(part, path)
        with open(sha_path, "w") as f:
            f.write(expected)
        with LOCK:
            package.update(status="ready", progress=100, sha256=expected)
        # Usuń stare paczki, które nie są już potrzebne.
        keep = {package_path(v) for v in needed_versions()} | {path}
        for f in os.listdir(PACKAGES_DIR):
            p = os.path.join(PACKAGES_DIR, f)
            if p.endswith(".zip") and p not in keep:
                for q in (p, p + ".sha256"):
                    if os.path.exists(q):
                        os.remove(q)
    except Exception as e:
        with LOCK:
            package.update(status="error", error=str(e))


def python_installer_path():
    """Instalator Pythona dla stanowisk (pobierany z python.org przy pierwszej potrzebie)."""
    path = os.path.join(PACKAGES_DIR, os.path.basename(PYTHON_URL))
    with PYTHON_LOCK:
        if os.path.isfile(path):
            return path
        try:
            part = path + ".part"
            with http_get(PYTHON_URL, timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            with open(part, "rb") as f:
                if f.read(2) != b"MZ":
                    raise RuntimeError("to nie jest plik programu")
            os.replace(part, path)
            fc.log("Pobrano instalator Pythona", PYTHON_VERSION)
            return path
        except Exception as e:
            fc.log("Nie udało się pobrać instalatora Pythona:", e)
            return None


def check_updates(force_target=False):
    try:
        latest, _ = check_latest_blender()
        with LOCK:
            update_info.update(latest=latest, checked=time.time(), error=None)
            if settings["auto_update"] or force_target or not settings.get("target_version"):
                if settings.get("target_version") != latest:
                    settings["target_version"] = latest
                    save_settings()
    except Exception as e:
        with LOCK:
            update_info.update(checked=time.time(), error=str(e))
    if settings.get("target_version"):
        ensure_package(settings["target_version"])


def farm_busy():
    """Czy coś się renderuje, skleja albo składa - wtedy aktualizacja aplikacji czeka."""
    with LOCK:
        return any(j["status"] in ("running", "stitching") or (j.get("video") or {}).get("s") == "encoding"
                   for j in jobs.values())


def check_app_update():
    found = app_update.check(settings)
    with LOCK:
        save_settings()
    return found


def install_app_update():
    """Podmienia pliki i restartuje serwer (aplikacja nauczyciela uruchomi go ponownie)."""
    with LOCK:
        changed = app_update.install(settings)
        save_settings()
    if changed:
        fc.log("Zainstalowano aktualizację aplikacji:", ", ".join(changed))
        if UNDER_LAUNCHER:
            threading.Timer(1.5, lambda: os._exit(app_update.RESTART_EXIT_CODE)).start()
    return changed


def app_update_loop():
    time.sleep(5)
    last = 0
    while True:
        if settings.get("app_auto_update", True):
            if time.time() - last > APP_CHECK_EVERY:
                last = time.time()
                check_app_update()
            if UNDER_LAUNCHER and app_update.has_pending() and not farm_busy():
                try:
                    install_app_update()
                except Exception as e:
                    fc.log("Aktualizacja aplikacji nie powiodła się:", e)
        time.sleep(60)


def update_loop():
    while True:
        check_updates()
        time.sleep(UPDATE_CHECK_EVERY)


def local_blender_exe(preferred=None):
    """Blender na komputerze nauczyciela (do odczytu ustawień sceny z pliku)."""
    found = fc.find_blenders(os.path.join(fc.AGENT_HOME, "blender"))
    if not found:
        return None
    if preferred in found:
        return found[preferred]
    return found[max(found, key=fc.version_key)]


PROBE_EXPR = (
    "import bpy,json;s=bpy.context.scene;r=s.render;"
    "print('BF_PROBE'+json.dumps({'start':s.frame_start,'end':s.frame_end,'step':s.frame_step,"
    "'engine':r.engine,'res_x':r.resolution_x,'res_y':r.resolution_y,'res_pct':r.resolution_percentage,"
    "'fps':round(r.fps/r.fps_base,3),'format':r.image_settings.file_format,'camera':bool(s.camera),'current':s.frame_current,"
    "'version':'%d.%d'%tuple(bpy.data.version[:2])}))"
)


def probe_blend(path):
    exe = local_blender_exe(settings.get("target_version"))
    if not exe:
        return None, "Brak Blendera na komputerze nauczyciela - wpisz zakres klatek ręcznie."
    try:
        out = subprocess.run([exe, "-b", "--factory-startup", "--disable-autoexec", path,
                              "--python-expr", PROBE_EXPR],
                             capture_output=True, text=True, timeout=180, errors="replace",
                             creationflags=fc.CREATE_NO_WINDOW).stdout
    except subprocess.TimeoutExpired:
        return None, "Odczyt pliku trwał zbyt długo."
    for line in out.splitlines():
        if line.startswith("BF_PROBE"):
            return json.loads(line[len("BF_PROBE"):]), None
    return None, "Nie udało się odczytać pliku .blend (czy to na pewno plik Blendera?)."


# -------------------------------------------------------------- pomocnicze

def lan_addresses():
    ips = set()
    try:
        for ip in socket.gethostbyname_ex(MASTER_HOST)[2]:
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    try:  # adres karty używanej do wyjścia na świat (nic nie jest wysyłane)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips)


enroll = {"until": 0}   # do kiedy instalator można pobrać przez sieć (strona /stanowisko)


def enroll_open():
    return time.time() < enroll["until"]


def install_command_for(base_url):
    """Polecenie instalacji agenta, które działa zarówno w PowerShellu, jak i w Wierszu polecenia (cmd)."""
    return ("powershell -NoProfile -ExecutionPolicy Bypass -Command "
            "\"irm '%s/install.ps1?token=%s' | iex\"" % (base_url, settings["token"]))


def build_station_installer():
    """Aplikacja farmy z dopisanym adresem serwera i tokenem = „Instalator stanowiska.exe”."""
    src = os.path.join(fc.HERE, LAUNCHER_EXE)
    if not os.path.isfile(src):
        return None
    cfg = {"addresses": lan_addresses(), "port": settings["port"], "token": settings["token"]}
    with open(src, "rb") as f:
        return f.read() + STATION_MARKER + json.dumps(cfg).encode()


STATION_PAGE = """<!DOCTYPE html><html lang="pl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Farma renderująca – stanowisko</title>
<style>body{font-family:Segoe UI,system-ui,sans-serif;background:#f3f4f6;color:#1f2937;margin:0;padding:40px 16px}
main{max-width:560px;margin:auto;background:#fff;border-radius:12px;padding:28px 32px;box-shadow:0 2px 10px #0001}
h1{font-size:22px;margin:0 0 12px}.btn{display:inline-block;background:#ea7600;color:#fff;text-decoration:none;
padding:12px 22px;border-radius:8px;font-weight:600;font-size:16px;margin:8px 0 14px}.btn:hover{background:#c96500}
ol{padding-left:20px;line-height:1.6}.muted{color:#6b7280;font-size:14px}
h2{font-size:17px;margin:26px 0 6px;padding-top:18px;border-top:1px solid #e5e7eb}
textarea{width:100%;box-sizing:border-box;font-family:Consolas,monospace;font-size:13px;padding:8px;border:1px solid #d1d5db;border-radius:6px;resize:none}
.btn2{margin-top:6px;padding:8px 16px;border-radius:6px;border:1px solid #9ca3af;background:#fff;font-size:14px;cursor:pointer}
#ok{color:#15803d;font-size:14px}</style>
<script>function copyCmd(){var t=document.getElementById("cmd");t.select();
try{document.execCommand("copy");document.getElementById("ok").textContent="Skopiowano";}catch(e){}}</script></head>
<body><main><h1>Farma renderująca – dodawanie stanowiska</h1>__CONTENT__</main></body></html>"""


def safe_filename(name, default):
    """Nazwa pliku tylko z ASCII (nagłówek Content-Disposition nie przyjmie „ł”, „ż” itp.)."""
    name = unicodedata.normalize("NFKD", name.replace("ł", "l").replace("Ł", "L"))
    name = name.encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9\-]+", "_", name).strip("_") or default


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def station_label(host):
    st = settings["stations"].get(host)
    if st and st.get("label"):
        return st["label"]
    return "Komputer nauczyciela" if host.upper() == MASTER_HOST.upper() else host


def public_state():
    now = time.time()
    with LOCK:
        stations = []
        for host in settings["stations"]:
            a = agents.get(host, {})
            online = bool(a) and now - a.get("last_seen", 0) < AGENT_TIMEOUT
            stations.append({
                "host": host, "label": station_label(host),
                "selected": host in settings["selected"],
                "online": online,
                "is_master": host.upper() == MASTER_HOST.upper(),
                "status": a.get("status", "offline") if online else "offline",
                "message": a.get("message", ""),
                "task": a.get("task") if online else None,
                "progress": a.get("progress") if online else None,
                "versions": a.get("versions", []),
                "device": a.get("device", ""),
                "cpu": a.get("cpu", ""), "ip": a.get("ip", ""),
                "outdated_code": online and a.get("code_hash") != CODE_HASH,
                "frames_done": a.get("frames_done", 0),
                "uninstall": bool(settings["stations"][host].get("uninstall")),
            })
        stations.sort(key=lambda s: (not s["is_master"], natural_key(s["label"])))
        job_list = []
        for j in sorted(jobs.values(), key=lambda j: j["created"], reverse=True):
            counts = {"pending": 0, "rendering": 0, "done": 0, "failed": 0}
            times = []
            for f in j["frames"].values():
                counts[f["s"]] += 1
                if f["s"] == "done" and f.get("t"):
                    times.append(f["t"])
            job_list.append({
                "id": j["id"], "name": j["name"], "status": j["status"], "version": j["version"],
                "start": j["start"], "end": j["end"], "step": j["step"], "format": j["format"],
                "use_gpu": j["use_gpu"], "created": j["created"], "finished": j.get("finished"),
                "counts": counts, "total": len(j["frames"]),
                "avg_time": sum(times) / len(times) if times else None,
                "frames": {k: {"s": f["s"], "a": f.get("a"), "t": f.get("t"), "err": f.get("err")}
                           for k, f in j["frames"].items()},
                "ext": IMAGE_FORMATS.get(j["format"], ".png"),
                "kind": j.get("kind", "anim"), "error": j.get("error"),
                "fps": j.get("fps"), "make_video": j.get("make_video", False), "video": j.get("video"),
                **({"frame": j["frame"], "W": j["W"], "H": j["H"], "cols": j["cols"], "rows": j["rows"],
                    "overlap": j["overlap"], "tiles": j["tiles"], "tile_ext": IMAGE_FORMATS[tile_format(j)]}
                   if j.get("kind") == "still" else {}),
            })
        return {
            "master_host": MASTER_HOST, "addresses": lan_addresses(), "port": settings["port"],
            "token": settings["token"], "auto_update": settings["auto_update"],
            "target_version": settings.get("target_version"), "update": dict(update_info),
            "package": dict(package), "stations": stations, "jobs": job_list,
            "local_blenders": sorted(LOCAL_BLENDERS, key=fc.version_key, reverse=True),
            "enroll_until": enroll["until"] if enroll_open() else 0,
            "app": dict(app_update.state, auto=settings.get("app_auto_update", True), repo=settings.get("app_repo"),
                        commit=settings.get("app_commit"), launcher=UNDER_LAUNCHER),
        }


# --------------------------------------------------------------- serwer HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "BlenderFarm/1"

    def log_message(self, fmt, *args):
        pass  # bez zaśmiecania konsoli odpytywaniem agentów

    # --- odpowiedzi
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, code, msg):
        self.send_json({"error": msg}, code)

    def send_file(self, path, ctype="application/octet-stream", download_name=None):
        if not os.path.isfile(path):
            return self.send_error_json(404, "Nie ma takiego pliku")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(os.path.getsize(path)))
        if download_name:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % download_name)
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    # --- wejście
    def query(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def save_body(self, dest):
        n = int(self.headers.get("Content-Length") or 0)
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            while n > 0:
                b = self.rfile.read(min(n, 1 << 20))
                if not b:
                    break
                f.write(b)
                n -= len(b)
        if n:
            os.remove(tmp)
            raise IOError("Przerwane przesyłanie")
        os.replace(tmp, dest)

    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def token_ok(self, token=None):
        t = token or self.headers.get("X-Farm-Token") or ""
        return hmac.compare_digest(t.encode(), settings["token"].encode())

    # --- routing
    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path.startswith("/api/agent/"):
                if not self.token_ok():
                    return self.send_error_json(403, "Zły token")
                fn = getattr(self, "agent_" + path[len("/api/agent/"):], None)
            elif path == "/install.ps1":
                fn = self.install_script
            elif path in ("/stanowisko", "/stanowisko/") or (path == "/" and not self.is_local()):
                fn = self.station_page        # uczeń wpisuje w przeglądarce sam adres komputera nauczyciela
            elif path == "/stanowisko/Instalator-stanowiska.exe":
                fn = self.station_download
            else:
                if not self.is_local():
                    return self.send_error_json(403, "Panel dostępny tylko z komputera nauczyciela")
                if path in ("/", "/index.html"):
                    return self.send_file(os.path.join(fc.HERE, "web", "index.html"), "text/html; charset=utf-8")
                fn = getattr(self, "ui_" + path.strip("/").replace("api/", "").replace("/", "_"), None)
            if fn is None:
                return self.send_error_json(404, "Nieznany adres")
            fn()
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as e:  # pokaż błąd w panelu zamiast wyłączać serwer
            fc.log("Błąd obsługi", path, repr(e))
            try:
                self.send_error_json(500, str(e))
            except OSError:
                pass

    # ============================================================ API agenta
    def agent_poll(self):
        msg = self.read_json()
        host = msg["host"]
        now = time.time()
        reply = {"code_hash": CODE_HASH, "agent_files": fc.AGENT_FILES, "needed_versions": needed_versions(),
                 "target_version": settings.get("target_version"),
                 "packages": available_packages()}
        with LOCK:
            if host not in settings["stations"]:
                settings["stations"][host] = {"label": ""}
                save_settings()
            prev = agents.get(host, {})
            if prev and now - prev.get("last_seen", 0) >= AGENT_TIMEOUT:
                prev = {}
            a = agents.setdefault(host, {})
            a.update(msg)
            a["last_seen"] = now
            a["ip"] = self.client_address[0]
            a.setdefault("frames_done", prev.get("frames_done", 0))
            uninstall = bool(settings["stations"][host].get("uninstall"))
            if uninstall:
                # Nauczyciel kazał odinstalować agenta. Agent ze starym kodem najpierw się zaktualizuje
                # (code_hash niżej), a dopiero nowa wersja zrozumie to polecenie.
                reply["uninstall"] = True
            task = msg.get("task")
            if task:
                job = jobs.get(task["job"])
                fr = job and job["frames"].get(str(task.get("key", task["frame"])))
                if not fr or fr["s"] != "rendering" or fr["a"] != host or job["status"] != "running":
                    reply["cancel"] = True
            else:
                # Agent nic nie renderuje - jeśli coś mu przypisaliśmy (np. po restarcie), wraca do kolejki.
                requeue_frames_of(host, "Stanowisko przerwało pracę")
                # Agent ze starym kodem najpierw się zaktualizuje, dopiero potem dostanie pracę.
                if (host in settings["selected"] and msg.get("status") == "idle"
                        and msg.get("code_hash") == CODE_HASH and not uninstall):
                    t = next_task_for(host, set(msg.get("versions", [])))
                    if t:
                        reply["task"] = t
                        a["task"] = {"job": t["job"], "key": t["key"], "frame": t["frame"]}
                        a["status"] = "rendering"
                        a["progress"] = None
        self.send_json(reply)

    def agent_uninstalled(self):
        """Agent potwierdza, że się odinstalowuje - stanowisko znika z listy."""
        host = self.read_json()["host"]
        with LOCK:
            settings["stations"].pop(host, None)
            if host in settings["selected"]:
                settings["selected"].remove(host)
            agents.pop(host, None)
            requeue_frames_of(host, "Agent odinstalowany")
            save_settings()
        fc.log("Odinstalowano agenta ze stanowiska", host)
        self.send_json({"ok": True})

    def agent_blend(self):
        q = self.query()
        job = jobs.get(q.get("job", ""))
        if not job:
            return self.send_error_json(404, "Brak zadania")
        self.send_file(os.path.join(job_dir(job["id"]), "scene.blend"))

    def agent_result(self):
        q = self.query()
        host, jid, key = q["host"], q["job"], q.get("key", q.get("frame"))
        with LOCK:
            job = jobs.get(jid)
            fr = job and job["frames"].get(key)
            if not fr or fr["s"] != "rendering" or fr["a"] != host:
                # Klatka już przydzielona komuś innemu / anulowana - wynik niepotrzebny.
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return self.send_json({"ok": False, "reason": "stale"})
        if job.get("kind") == "still":
            dest = tile_path(job, key)
        else:
            dest = os.path.join(job_dir(jid), "frames", "frame_%05d%s" % (int(key), IMAGE_FORMATS[job["format"]]))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        self.save_body(dest)
        with LOCK:
            if fr["s"] == "rendering" and fr["a"] == host:
                fr.update(s="done", t=round(time.time() - fr["t0"], 1), err=None,
                          device=q.get("device", ""))
                if host in agents:
                    agents[host]["frames_done"] = agents[host].get("frames_done", 0) + 1
                finish_job_if_complete(job)
                save_job(job)
        self.send_json({"ok": True})

    def agent_fail(self):
        msg = self.read_json()
        with LOCK:
            job = jobs.get(msg["job"])
            key = str(msg.get("key", msg["frame"]))
            fr = job and job["frames"].get(key)
            if fr and fr["s"] == "rendering" and fr["a"] == msg["host"]:
                fr["err"] = "%s: %s" % (station_label(msg["host"]), msg.get("error", "błąd"))
                fr.setdefault("failed_on", []).append(msg["host"])
                fr["s"] = "failed" if fr["n"] >= MAX_ATTEMPTS else "pending"
                fr["a"] = None if fr["s"] == "pending" else fr["a"]
                if msg.get("log"):
                    what = "kafelek %s" % key if job.get("kind") == "still" else "klatka %s" % key
                    with open(os.path.join(job_dir(job["id"]), "errors.log"), "a", encoding="utf-8") as f:
                        f.write("=== %s, %s ===\n%s\n\n" % (what, msg["host"], msg["log"]))
                finish_job_if_complete(job)
                save_job(job)
        self.send_json({"ok": True})

    def agent_python_installer(self):
        path = python_installer_path()
        if not path:
            return self.send_error_json(503, "Komputer nauczyciela nie pobrał instalatora Pythona (brak internetu?)")
        self.send_file(path, "application/octet-stream")

    def agent_blender_package(self):
        v = self.query().get("version")
        if v not in available_packages():
            return self.send_error_json(404, "Paczka niegotowa")
        self.send_file(package_path(v), "application/zip")

    def agent_file(self):
        name = self.query().get("name")
        if name not in fc.AGENT_FILES:
            return self.send_error_json(404, "Brak pliku")
        self.send_file(os.path.join(fc.HERE, name), "text/plain; charset=utf-8")

    # ====================================================== instalacja agenta
    def install_script(self):
        q = self.query()
        if not self.token_ok(q.get("token")):
            return self.send_error_json(403, "Zły token")
        host = self.safe_host()
        with open(os.path.join(fc.HERE, "install_agent.ps1"), encoding="utf-8") as f:
            script = f.read()
        script = (script.replace("__MASTER_URL__", "http://" + host).replace("__TOKEN__", settings["token"])
                  .replace("__AGENT_FILES__", ", ".join("'%s'" % f for f in fc.AGENT_FILES))
                  .replace("__PYTHON_URL__", PYTHON_URL))
        body = script.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ============================================================ API panelu
    def ui_state(self):
        self.send_json(public_state())

    def ui_select(self):
        msg = self.read_json()
        with LOCK:
            sel = set(settings["selected"])
            hosts = list(settings["stations"]) if msg.get("all") else msg.get("hosts", [])
            if msg["selected"]:
                sel.update(hosts)
            else:
                sel.difference_update(hosts)
            settings["selected"] = sorted(sel)
            save_settings()
        self.send_json({"ok": True})

    def ui_station_rename(self):
        msg = self.read_json()
        with LOCK:
            if msg["host"] in settings["stations"]:
                settings["stations"][msg["host"]]["label"] = msg.get("label", "").strip()[:40]
                save_settings()
        self.send_json({"ok": True})

    def ui_station_remove(self):
        msg = self.read_json()
        with LOCK:
            settings["stations"].pop(msg["host"], None)
            if msg["host"] in settings["selected"]:
                settings["selected"].remove(msg["host"])
            agents.pop(msg["host"], None)
            requeue_frames_of(msg["host"], "Stanowisko usunięte")
            save_settings()
        self.send_json({"ok": True})

    def ui_station_uninstall(self):
        """Zleca odinstalowanie agenta (wykona się, gdy stanowisko połączy się z serwerem) albo je anuluje."""
        msg = self.read_json()
        host = msg["host"]
        with LOCK:
            st = settings["stations"].get(host)
            if st is None:
                return self.send_error_json(404, "Nie ma takiego stanowiska")
            if msg.get("cancel"):
                st.pop("uninstall", None)
            else:
                st["uninstall"] = True
                if host in settings["selected"]:
                    settings["selected"].remove(host)
                requeue_frames_of(host, "Odinstalowywanie agenta")
            save_settings()
        self.send_json({"ok": True})

    def ui_upload(self):
        name = urllib.parse.unquote(self.headers.get("X-Filename", "scena.blend"))
        uid = uuid.uuid4().hex[:12]
        path = os.path.join(UPLOADS_DIR, uid + ".blend")
        self.save_body(path)
        with open(path, "rb") as f:
            magic = f.read(7)
        if magic not in (b"BLENDER",) and not magic.startswith(b"\x1f\x8b") and not magic.startswith(b"\x28\xb5\x2f\xfd"):
            os.remove(path)
            return self.send_error_json(400, "To nie jest plik .blend")
        info, warn = probe_blend(path)
        uploads[uid] = {"path": path, "name": os.path.splitext(os.path.basename(name))[0], "info": info}
        self.send_json({"upload_id": uid, "name": uploads[uid]["name"], "info": info, "warning": warn})

    def ui_job_create(self):
        msg = self.read_json()
        up = uploads.get(msg["upload_id"])
        if not up:
            return self.send_error_json(400, "Najpierw prześlij plik .blend")
        version = settings.get("target_version")
        if not version:
            return self.send_error_json(400, "Nie ustalono wersji Blendera (brak internetu?) - wybierz ją w ustawieniach.")
        fmt = msg.get("format", "PNG")
        if fmt not in IMAGE_FORMATS:
            fmt = "PNG"
        kind = "still" if msg.get("kind") == "still" else "anim"
        extra = {}
        if kind == "anim":
            start, end, step = int(msg["start"]), int(msg["end"]), max(1, int(msg.get("step", 1)))
            if end < start:
                return self.send_error_json(400, "Klatka końcowa jest mniejsza niż początkowa")
            keys = range(start, end + 1, step)
            info = up.get("info") or {}
            try:
                fps = float(msg.get("fps") or info.get("fps") or 24)
            except (TypeError, ValueError):
                fps = 24.0
            extra = {"make_video": bool(msg.get("make_video")), "fps": max(1.0, min(240.0, fps))}
        else:
            info = up.get("info")
            if not info:
                return self.send_error_json(400, "Nie udało się odczytać rozdzielczości sceny - podział na kafelki niemożliwy.")
            W = info["res_x"] * info["res_pct"] // 100
            H = info["res_y"] * info["res_pct"] // 100
            if msg.get("cols") and msg.get("rows"):
                cols, rows = max(1, int(msg["cols"])), max(1, int(msg["rows"]))
            else:
                with LOCK:
                    n = sum(1 for h in settings["selected"]
                            if time.time() - agents.get(h, {}).get("last_seen", 0) < AGENT_TIMEOUT)
                cols, rows = auto_grid(W, H, max(1, n))
            if cols * rows > MAX_TILES or cols > W // 8 or rows > H // 8:
                return self.send_error_json(400, "Za dużo kafelków dla tej rozdzielczości")
            overlap = max(0, min(128, int(msg.get("overlap", DEFAULT_OVERLAP))))
            start = end = int(msg.get("frame", info.get("current", 1)))
            step = 1
            extra = {"frame": start, "W": W, "H": H, "cols": cols, "rows": rows, "overlap": overlap,
                     "tiles": make_tiles(W, H, cols, rows, overlap)}
            keys = range(cols * rows)
        uploads.pop(msg["upload_id"], None)
        jid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        os.makedirs(job_dir(jid))
        dest = os.path.join(job_dir(jid), "scene.blend")
        shutil.move(up["path"], dest)
        job = {
            "id": jid, "kind": kind, "name": (msg.get("name") or up["name"])[:60], "created": time.time(),
            "status": "running", "version": version, "start": start, "end": end, "step": step,
            "format": fmt, "use_gpu": bool(msg.get("use_gpu")), "blend_sha": fc.sha256_file(dest),
            "frames": {str(n): {"s": "pending", "a": None, "n": 0} for n in keys},
        }
        job.update(extra)
        with LOCK:
            jobs[jid] = job
            save_job(job)
        self.send_json({"ok": True, "id": jid})

    def ui_job_cancel(self):
        jid = self.read_json()["id"]
        with LOCK:
            job = jobs.get(jid)
            if job and job["status"] == "running":
                job["status"] = "cancelled"
                job["finished"] = time.time()
                for fr in job["frames"].values():
                    if fr["s"] == "rendering":
                        fr["s"], fr["a"] = "pending", None
                save_job(job)
        self.send_json({"ok": True})

    def ui_job_resume(self):
        """Wznawia anulowane zadanie albo ponawia klatki z błędem."""
        jid = self.read_json()["id"]
        with LOCK:
            job = jobs.get(jid)
            if job and job["status"] != "stitching":
                for fr in job["frames"].values():
                    if fr["s"] == "failed":
                        fr.update(s="pending", a=None, n=0, failed_on=[])
                job.pop("error", None)
                if any(f["s"] == "pending" for f in job["frames"].values()):
                    job["status"] = "running"
                    job.pop("finished", None)
                elif job.get("kind") == "still":   # wszystkie kafelki są - ponów samo sklejanie
                    start_stitch(job)
                save_job(job)
        self.send_json({"ok": True})

    def ui_job_video(self):
        """Składa (ponownie) film z gotowych klatek, np. z inną liczbą klatek na sekundę."""
        msg = self.read_json()
        with LOCK:
            job = jobs.get(msg["id"])
            if not job or job.get("kind", "anim") != "anim":
                return self.send_error_json(404, "Brak zadania")
            if job["status"] == "running":
                return self.send_error_json(400, "Poczekaj, aż renderowanie się skończy (albo je anuluj).")
            if job.get("video", {}).get("s") == "encoding":
                return self.send_error_json(400, "Film jest właśnie składany.")
            try:
                fps = max(1.0, min(240.0, float(msg.get("fps") or job.get("fps") or 24)))
            except (TypeError, ValueError):
                return self.send_error_json(400, "Nieprawidłowa liczba klatek na sekundę")
            job["fps"] = fps
            start_video(job, fps)
        self.send_json({"ok": True})

    def ui_job_video_file(self):
        q = self.query()
        job = jobs.get(q.get("id", ""))
        if not job or job.get("video", {}).get("s") != "done":
            return self.send_error_json(404, "Brak filmu")
        path = video_path(job)
        self.send_file(path, "video/mp4", os.path.basename(path) if q.get("download") else None)

    def ui_job_delete(self):
        jid = self.read_json()["id"]
        with LOCK:
            job = jobs.get(jid)
            if job and job.get("video", {}).get("s") == "encoding":
                return self.send_error_json(400, "Poczekaj, aż film zostanie złożony.")
            job = jobs.pop(jid, None)
        if job:
            shutil.rmtree(job_dir(jid), ignore_errors=True)
        self.send_json({"ok": True})

    def ui_job_frame(self):
        q = self.query()
        job = jobs.get(q.get("id", ""))
        if not job:
            return self.send_error_json(404, "Brak zadania")
        ext = IMAGE_FORMATS.get(job["format"], ".png")
        ctype = {".png": "image/png", ".jpg": "image/jpeg"}.get(ext, "application/octet-stream")
        self.send_file(os.path.join(job_dir(job["id"]), "frames", "frame_%05d%s" % (int(q["frame"]), ext)), ctype)

    def ui_job_tile(self):
        q = self.query()
        job = jobs.get(q.get("id", ""))
        if not job or job.get("kind") != "still":
            return self.send_error_json(404, "Brak zadania")
        self.send_file(tile_path(job, int(q["key"])), "image/png")

    def ui_job_zip(self):
        job = jobs.get(self.query().get("id", ""))
        if not job:
            return self.send_error_json(404, "Brak zadania")
        frames_dir = os.path.join(job_dir(job["id"]), "frames")
        safe = safe_filename(job["name"], "render")
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="%s.zip"' % safe)
        self.send_header("Connection", "close")
        self.end_headers()
        with zipfile.ZipFile(self.wfile, "w", zipfile.ZIP_STORED) as z:
            if os.path.isdir(frames_dir):
                for f in sorted(os.listdir(frames_dir)):
                    z.write(os.path.join(frames_dir, f), "%s/%s" % (safe, f))
        self.close_connection = True

    def ui_job_open_folder(self):
        job = jobs.get(self.read_json()["id"])
        if job:
            d = os.path.join(job_dir(job["id"]), "frames")
            os.makedirs(d, exist_ok=True)
            os.startfile(d)
        self.send_json({"ok": True})

    def ui_station_installer(self):
        """Tworzy „Instalator stanowiska.exe”: aplikacja farmy z dopisanym adresem serwera i tokenem.
        Plik zapisujemy na dysku i pokazujemy w Eksploratorze (pobrany przez przeglądarkę byłby
        blokowany przez SmartScreen jako plik z internetu)."""
        data = build_station_installer()
        if data is None:
            return self.send_error_json(404, "Brak pliku %s w folderze farmy" % LAUNCHER_EXE)
        out_dir = os.path.join(fc.HERE, "Instalator stanowiska")
        os.makedirs(out_dir, exist_ok=True)
        dest = os.path.join(out_dir, "Instalator stanowiska.exe")
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        if self.read_json().get("show", True):
            subprocess.Popen(["explorer.exe", "/select,", dest])
        self.send_json({"ok": True, "path": dest})

    def ui_enroll(self):
        """Włącza (na podaną liczbę minut) albo wyłącza pobieranie instalatora przez sieć."""
        minutes = max(0, min(240, int(self.read_json().get("minutes", 0))))
        with LOCK:
            enroll["until"] = time.time() + minutes * 60 if minutes else 0
        self.send_json({"ok": True})

    # ============================================ strona dla stanowisk (z sieci)
    def station_page(self):
        open_ = enroll_open()
        left = int((enroll["until"] - time.time()) // 60) + 1 if open_ else 0
        body = STATION_PAGE.replace("__CONTENT__", (
            '<p>Kliknij, pobierz plik i uruchom go. Gdy Windows zapyta o zgodę, wybierz <b>Tak</b>.</p>'
            '<a class="btn" href="/stanowisko/Instalator-stanowiska.exe">Pobierz instalator stanowiska</a>'
            '<ol><li>Jeśli przeglądarka ostrzeże, że plik jest rzadko pobierany, wybierz <b>Zachowaj</b>.</li>'
            '<li>Jeśli pojawi się „System Windows ochronił komputer”, kliknij <b>Więcej informacji → Uruchom mimo to</b>.</li>'
            '<li>Po instalacji stanowisko pojawi się w panelu nauczyciela. Plik można potem usunąć.</li></ol>'
            '<h2>Windows zablokował instalator?</h2>'
            '<p>Komunikat „Funkcja Inteligentna kontrola aplikacji zablokowała aplikację” oznacza, że ten komputer '
            'nie uruchamia programów bez płatnego podpisu wydawcy. Zainstaluj stanowisko poleceniem:</p>'
            '<ol><li>Kliknij <b>prawym przyciskiem</b> przycisk Start i wybierz <b>Terminal (administrator)</b>. '
            'Może to być też Windows PowerShell albo Wiersz polecenia uruchomiony jako administrator – '
            'polecenie działa w każdym z nich. Zgódź się na zmiany (<b>Tak</b>).</li>'
            '<li>Kliknij <b>Kopiuj polecenie</b> poniżej.</li>'
            '<li>W oknie terminala kliknij <b>prawym przyciskiem myszy</b> (wkleja polecenie) i naciśnij <b>Enter</b>.</li>'
            '<li>Poczekaj na napis <b>Gotowe!</b> i zamknij okno.</li></ol>'
            '<textarea id="cmd" readonly rows="2">%s</textarea>'
            '<button class="btn2" onclick="copyCmd()">Kopiuj polecenie</button> <span id="ok"></span>'
            '<p class="muted">Pobieranie będzie dostępne jeszcze przez ok. %d min.</p>'
            % (html.escape(self.install_command()), left)) if open_ else (
            '<p><b>Pobieranie instalatora jest teraz wyłączone.</b></p>'
            '<p>Nauczyciel może je włączyć w panelu farmy: <i>Ustawienia i instalacja → Pobieranie przez sieć</i>. '
            'Potem odśwież tę stronę.</p>'))
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def safe_host(self):
        """Adres serwera, pod którym klient nas widzi (nagłówek Host - tylko bezpieczne znaki)."""
        host = self.headers.get("Host") or ""
        if not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", host):
            host = "%s:%d" % ((lan_addresses() or ["127.0.0.1"])[0], settings["port"])
        return host

    def install_command(self):
        host = self.safe_host()
        return install_command_for("http://%s" % host)

    def station_download(self):
        if not enroll_open():
            return self.send_error_json(403, "Pobieranie instalatora jest wyłączone – włącz je w panelu nauczyciela.")
        data = build_station_installer()
        if data is None:
            return self.send_error_json(404, "Brak instalatora")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="Instalator stanowiska.exe"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        fc.log("Pobrano instalator stanowiska:", self.client_address[0])

    def ui_settings(self):
        msg = self.read_json()
        with LOCK:
            if "auto_update" in msg:
                settings["auto_update"] = bool(msg["auto_update"])
            if msg.get("target_version"):
                settings["target_version"] = msg["target_version"]
            save_settings()
        if settings.get("target_version"):
            threading.Thread(target=ensure_package, args=(settings["target_version"],), daemon=True).start()
        self.send_json({"ok": True})

    def ui_app_update(self):
        msg = self.read_json()
        if "auto" in msg:
            with LOCK:
                settings["app_auto_update"] = bool(msg["auto"])
                save_settings()
        action = msg.get("action")
        if action == "check":
            threading.Thread(target=check_app_update, daemon=True).start()
        elif action == "install":
            if not app_update.has_pending():
                return self.send_error_json(400, "Brak pobranej aktualizacji - najpierw sprawdź aktualizacje.")
            if farm_busy():
                return self.send_error_json(400, "Farma właśnie pracuje. Aktualizacja zainstaluje się sama po zakończeniu zadań.")
            changed = install_app_update()
            return self.send_json({"ok": True, "changed": changed, "restart": UNDER_LAUNCHER})
        self.send_json({"ok": True})

    def ui_check_updates(self):
        threading.Thread(target=check_updates, daemon=True).start()
        self.send_json({"ok": True})


# ------------------------------------------------------- wykrywanie serwera

def discovery_loop():
    """Odpowiada agentom szukającym serwera rozgłoszeniem UDP."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", fc.DISCOVERY_PORT))
    except OSError as e:
        fc.log("Wykrywanie UDP niedostępne:", e)
        return
    while True:
        try:
            data, addr = s.recvfrom(256)
            if data.startswith(fc.DISCOVERY_REQUEST):
                s.sendto(("%s %d" % (fc.DISCOVERY_REPLY_PREFIX, settings["port"])).encode(), addr)
        except OSError:
            time.sleep(1)


def watchdog_loop():
    """Stanowiska, które zamilkły, oddają swoje klatki do kolejki."""
    while True:
        time.sleep(5)
        now = time.time()
        with LOCK:
            for host, a in list(agents.items()):
                if now - a.get("last_seen", 0) > AGENT_TIMEOUT and a.get("status") != "offline":
                    a["status"] = "offline"
                    requeue_frames_of(host, "Utracono połączenie ze stanowiskiem")
            for uid, up in list(uploads.items()):   # porzucone przesłane pliki
                p = up["path"]
                if os.path.exists(p) and now - os.path.getmtime(p) > 24 * 3600:
                    os.remove(p)
                    uploads.pop(uid, None)


class ExclusiveServer(ThreadingHTTPServer):
    """Na Windows SO_REUSEADDR pozwala dwóm programom słuchać na tym samym porcie - wtedy panel
    trafiałby losowo do innego programu. Wymagamy wyłączności portu."""
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


CODE_HASH = fc.agent_code_hash()
LOCAL_BLENDERS = []


def main():
    load_jobs()
    for f in os.listdir(UPLOADS_DIR):   # pliki przesłane przed restartem serwera
        try:
            os.remove(os.path.join(UPLOADS_DIR, f))
        except OSError:
            pass
    LOCAL_BLENDERS.extend(fc.find_blenders(os.path.join(fc.AGENT_HOME, "blender")).keys())
    if not settings.get("target_version") and LOCAL_BLENDERS:
        settings["target_version"] = max(LOCAL_BLENDERS, key=fc.version_key)
        save_settings()
    app_update.cleanup_old_files()
    for fn in (update_loop, app_update_loop, discovery_loop, watchdog_loop):
        threading.Thread(target=fn, daemon=True).start()
    port = settings["port"]
    try:
        # Windows pozwala dwóm programom „słuchać” na jednym porcie, jeśli tamten użył SO_REUSEADDR,
        # dlatego najpierw sprawdzamy, czy ktoś już odbiera połączenia na tym porcie.
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise OSError("port zajęty")
        server = ExclusiveServer(("0.0.0.0", port), Handler)
    except OSError:
        fc.log("BŁĄD: port %d jest zajęty przez inny program (albo serwer farmy już działa). "
               "Zamknij go albo zmień \"port\" w data\\settings.json." % port)
        try:  # okno z start_master.bat nie zamknie się, zanim nauczyciel przeczyta komunikat
            input("Naciśnij Enter, aby zamknąć…")
        except (EOFError, OSError, RuntimeError):
            pass
        raise SystemExit(1)
    server.daemon_threads = True
    fc.log("Farma renderująca działa. Panel: http://localhost:%d" % port)
    fc.log("Adresy w sieci:", ", ".join(lan_addresses()) or "(brak)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
