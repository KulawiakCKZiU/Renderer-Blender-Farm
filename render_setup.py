"""Skrypt uruchamiany WEWNĄTRZ Blendera przez agenta (blender -b plik.blend --python render_setup.py ...).

Ustawienia przekazywane są przez zmienne środowiskowe:
  BF_USE_GPU  = "1" -> spróbuj renderować Cycles na GPU (OptiX/CUDA/HIP/oneAPI/Metal)
  BF_THREADS  = liczba wątków CPU (0 = automatycznie)
  BF_TILE     = JSON {"px0","px1","py0","py1","W","H"} -> renderuj tylko ten fragment obrazu
                (piksele, początek w lewym dolnym rogu), przycięty do jego rozmiaru
"""
import json
import os

import bpy

scene = bpy.context.scene
render = scene.render

# Zawsze nadpisuj i nie twórz plików zastępczych - agent sam zarządza wynikiem.
render.use_overwrite = True
render.use_placeholder = False

threads = int(os.environ.get("BF_THREADS", "0") or 0)
if threads > 0:
    render.threads_mode = "FIXED"
    render.threads = threads
else:
    render.threads_mode = "AUTO"

tile = os.environ.get("BF_TILE")
if tile:
    t = json.loads(tile)
    W, H = t["W"], t["H"]
    real_w = render.resolution_x * render.resolution_percentage // 100
    real_h = render.resolution_y * render.resolution_percentage // 100
    if (real_w, real_h) != (W, H):
        raise SystemExit("BF_TILE_ERROR rozdzielczość sceny %dx%d zamiast %dx%d" % (real_w, real_h, W, H))
    render.use_border = True
    render.use_crop_to_border = True
    # +0,25 px: Blender zaokrągla brzegi regionu w dół - bez tego kafelek bywa o 1 px za mały.
    render.border_min_x = (t["px0"] + 0.25) / W
    render.border_max_x = min(1.0, (t["px1"] + 0.25) / W)
    render.border_min_y = (t["py0"] + 0.25) / H
    render.border_max_y = min(1.0, (t["py1"] + 0.25) / H)
    print("BF_TILE", t["px0"], t["py0"], t["px1"], t["py1"], flush=True)

if scene.render.engine == "CYCLES":
    use_gpu = os.environ.get("BF_USE_GPU") == "1"
    device_used = "CPU"
    if use_gpu:
        try:
            prefs = bpy.context.preferences.addons["cycles"].preferences
            for backend in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
                try:
                    prefs.compute_device_type = backend
                except TypeError:
                    continue
                prefs.refresh_devices()
                gpus = [d for d in prefs.devices if d.type == backend]
                if gpus:
                    for d in prefs.devices:
                        d.use = d.type == backend
                    scene.cycles.device = "GPU"
                    device_used = backend + ": " + ", ".join(d.name for d in gpus)
                    break
        except Exception as e:  # brak GPU / sterowników -> zostaje CPU
            print("BF_GPU_ERROR", e)
    if device_used == "CPU":
        scene.cycles.device = "CPU"
    print("BF_DEVICE", device_used, flush=True)
else:
    print("BF_DEVICE", scene.render.engine, flush=True)
