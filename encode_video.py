"""Składa klatki animacji w film MP4 (H.264). Uruchamiany WEWNĄTRZ Blendera na komputerze nauczyciela:

    blender -b --factory-startup --python encode_video.py -- video.json

video.json: {"files": [ścieżki klatek w kolejności], "out": "film.mp4", "fps": 24, "quality": "HIGH"}
Używa edytora wideo Blendera (VSE) i wbudowanego FFmpeg, więc nie trzeba niczego doinstalowywać.
"""
import json
import os
import sys

import bpy


def fail(msg):
    print("BF_VIDEO_ERROR", msg, flush=True)
    sys.exit(1)


cfg = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
files = cfg["files"]
if len(files) < 2:
    fail("Do złożenia filmu potrzebne są co najmniej 2 klatki.")
folder = os.path.dirname(files[0])
if any(os.path.dirname(f) != folder for f in files):
    fail("Klatki muszą leżeć w jednym folderze.")

first = bpy.data.images.load(files[0])
W, H = first.size
if not W or not H:
    fail("Nie udało się odczytać klatki " + files[0])

scene = bpy.context.scene
r = scene.render
# H.264 wymaga parzystych wymiarów - w razie potrzeby obraz traci 1 px (pasek jest dopasowywany).
r.resolution_x, r.resolution_y, r.resolution_percentage = W - W % 2, H - H % 2, 100
fps = float(cfg.get("fps") or 24)
r.fps = max(1, round(fps))
r.fps_base = r.fps / fps
scene.frame_start, scene.frame_end = 1, len(files)

ed = scene.sequence_editor_create()
coll = ed.strips if hasattr(ed, "strips") else ed.sequences      # Blender 4.4+ / starsze
strip = coll.new_image(name="klatki", filepath=files[0], channel=1, frame_start=1)
for f in files[1:]:
    strip.elements.append(os.path.basename(f))
# Klatki z alfą (przezroczyste tło) -> czarne tło zamiast „poszarpanego” obrazu.
try:
    strip.alpha_mode = "STRAIGHT"
except (AttributeError, TypeError):
    pass

img = r.image_settings
if hasattr(img, "media_type"):          # Blender 5.0+
    img.media_type = "VIDEO"
img.file_format = "FFMPEG"
ff = r.ffmpeg
ff.format = "MPEG4"
ff.codec = "H264"
ff.constant_rate_factor = cfg.get("quality", "HIGH")
ff.ffmpeg_preset = "GOOD"
ff.audio_codec = "NONE"
r.use_file_extension = False
r.filepath = cfg["out"]

bpy.ops.render.render(animation=True)
if not os.path.isfile(cfg["out"]) or os.path.getsize(cfg["out"]) == 0:
    fail("Blender nie utworzył pliku filmu.")
print("BF_VIDEO_OK", W, H, len(files), flush=True)
