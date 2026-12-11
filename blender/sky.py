"""Sky: a 2K web copy of the Poly Haven HDRI, its sun direction and horizon colour.

    blender -b --factory-startup -P blender/sky.py

Writes assets/textures/sky.hdr and assets/textures/sky.json
(sun azimuth/elevation in the three.js equirect convention, horizon fog colour).
"""
import json
import math
import os
import sys

import bpy
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

NAME = "kloofendal_48d_partly_cloudy_puresky"
SRC = os.path.join(lib.ROOT, "sources", "polyhaven", "hdri", f"{NAME}_4k.hdr")


def run():
    img = bpy.data.images.load(SRC)
    w, h = img.size
    a = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(a)
    a = a.reshape(h, w, 4)  # row 0 = bottom of the panorama
    lum = a[..., 0] * 0.2126 + a[..., 1] * 0.7152 + a[..., 2] * 0.0722
    y, x = np.unravel_index(np.argmax(lum), lum.shape)
    # centroid of the sun disc for sub-pixel accuracy
    m = lum > lum.max() * 0.5
    ys, xs = np.nonzero(m)
    y, x = ys.mean(), xs.mean()
    u, v = x / w, y / h
    elevation = (v - 0.5) * 180.0
    # three.js equirect: u=0.5 looks down -Z; direction = (-sin(phi)?) computed in JS from u
    horizon = a[int(h * 0.5):int(h * 0.53), :, :3].reshape(-1, 3).mean(0)
    sun_rgb = a[ys, xs, :3].mean(0)
    img.scale(2048, 1024)
    out = os.path.join(lib.TEXTURES, "sky.hdr")
    img.filepath_raw = out
    img.file_format = "HDR"
    img.save()
    meta = dict(source=NAME, u=round(float(u), 5), v=round(float(v), 5), elevation_deg=round(float(elevation), 2),
                horizon=[round(float(c), 4) for c in horizon], sun_rgb=[round(float(c), 2) for c in sun_rgb])
    with open(os.path.join(lib.TEXTURES, "sky.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print("[sky]", meta, os.path.getsize(out) // 1024, "KB")


run()
