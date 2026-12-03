"""Skleja kafelki w jeden obraz. Uruchamiany przez serwer nauczyciela wewnątrz Blendera:

    blender -b --factory-startup --python stitch.py -- opis.json

opis.json: {"W", "H", "out", "format", "tiles": [{"path", "x0","y0","x1","y1", "px0","py0","px1","py1"}]}
Współrzędne w pikselach, początek w lewym dolnym rogu (jak w Blenderze).
x0..x1 / y0..y1 - część kafelka trafiająca do obrazu, px/py - obszar faktycznie wyrenderowany (z nakładką).
"""
import json
import sys

import bpy
import numpy as np

cfg = json.load(open(sys.argv[-1], encoding="utf-8"))
W, H = cfg["W"], cfg["H"]
canvas = np.zeros((H, W, 4), np.float32)
is_float = cfg["format"] in ("OPEN_EXR",)

for t in cfg["tiles"]:
    img = bpy.data.images.load(t["path"])
    w, h = img.size
    exp_w, exp_h = t["px1"] - t["px0"], t["py1"] - t["py0"]
    if (w, h) != (exp_w, exp_h):
        raise SystemExit("BF_STITCH_ERROR kafelek %s ma rozmiar %dx%d zamiast %dx%d" % (t["path"], w, h, exp_w, exp_h))
    is_float = is_float or img.is_float
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)
    ox, oy = t["x0"] - t["px0"], t["y0"] - t["py0"]
    canvas[t["y0"]:t["y1"], t["x0"]:t["x1"]] = px[oy:oy + t["y1"] - t["y0"], ox:ox + t["x1"] - t["x0"]]
    bpy.data.images.remove(img)

out = bpy.data.images.new("wynik", W, H, alpha=True, float_buffer=is_float)
if not is_float:
    out.colorspace_settings.name = "sRGB"
out.pixels.foreach_set(canvas.ravel())
out.filepath_raw = cfg["out"]
out.file_format = cfg["format"]
out.save()
print("BF_STITCH_OK", cfg["out"], flush=True)
