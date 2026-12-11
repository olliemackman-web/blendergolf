"""Download the CC0 Poly Haven source assets the Blender build uses into sources/polyhaven/.

    python3 tools/fetch_polyhaven.py

Models come as glTF (2k textures), textures as 2k JPG maps, the sky as HDR + tonemapped JPG.
"""
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "sources", "polyhaven")
UA = {"User-Agent": "blendergolf-asset-build"}

HDRIS = ["kloofendal_48d_partly_cloudy_puresky"]
MODELS = ["fir_tree_01", "pine_tree_01", "island_tree_01", "island_tree_02", "island_tree_03", "tree_small_02",
          "grass_medium_01", "grass_medium_02", "grass_bermuda_01",
          "fern_02", "dandelion_01", "rock_moss_set_01", "rock_moss_set_02", "boulder_01",
          "namaqualand_boulder_02", "tree_stump_01", "dead_tree_trunk", "nettle_plant", "weed_plant_02"]
TEXTURES = ["coast_sand_01", "sand_01", "leafy_grass", "sparse_grass", "brown_mud", "forest_ground_04", "pine_bark",
            "bark_brown_02"]
MAPS = ("Diffuse", "nor_gl", "Rough", "Displacement", "AO")


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
        return r.read()


def fetch(url, path):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = get(url)
    with open(path + ".part", "wb") as f:
        f.write(data)
    os.replace(path + ".part", path)
    print(f"  {os.path.relpath(path, OUT)}  {len(data) // 1024} KB", flush=True)


def files(asset):
    return json.loads(get(f"https://api.polyhaven.com/files/{asset}"))


def main(only=None):
    for a in HDRIS:
        if only and a not in only:
            continue
        print(a, flush=True)
        f = files(a)
        for res in ("2k", "4k"):
            fetch(f["hdri"][res]["hdr"]["url"], os.path.join(OUT, "hdri", f"{a}_{res}.hdr"))
        if "tonemapped" in f:
            fetch(f["tonemapped"]["url"], os.path.join(OUT, "hdri", f"{a}_tonemapped.jpg"))
    for a in MODELS:
        if only and a not in only:
            continue
        print(a, flush=True)
        g = files(a)["gltf"]["2k"]["gltf"]
        d = os.path.join(OUT, "models", a)
        fetch(g["url"], os.path.join(d, os.path.basename(g["url"])))
        for rel, inc in g.get("include", {}).items():
            fetch(inc["url"], os.path.join(d, rel))
    for a in TEXTURES:
        if only and a not in only:
            continue
        print(a, flush=True)
        f = files(a)
        for m in MAPS:
            if m in f and "2k" in f[m]:
                src = f[m]["2k"].get("jpg") or f[m]["2k"].get("png")
                fetch(src["url"], os.path.join(OUT, "textures", a, f"{a}_{m}{os.path.splitext(src['url'])[1]}"))


if __name__ == "__main__":
    main(set(sys.argv[1:]) or None)
