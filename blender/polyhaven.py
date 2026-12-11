"""Turn Poly Haven photoscans (sources/polyhaven, see tools/fetch_polyhaven.py) into game-ready assets.

    blender -b --factory-startup -P blender/polyhaven.py -- [kind ...]

Trees: foliage cards thinned (kept cards are scaled up to keep the canopy full), trunks decimated,
textures reduced to 1K, plus an 8-angle impostor sprite sheet rendered in Cycles for distant trees.
Plants and rocks: one object picked from the set, decimated, re-centred, textures reduced.
Writes assets/models/<kind>.glb, assets/textures/impostor_<kind>.png and assets/models/impostors.json.
"""
import glob
import json
import math
import os
import random
import sys

import bpy
import numpy as np
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

SRC = os.path.join(lib.ROOT, "sources", "polyhaven", "models")

# kind (name used by the course) -> source asset and processing options
SPECS = {
    "tree_oak_a": dict(src="island_tree_01", keep=0.045, trunk=0.05, height=(10, 14)),
    "tree_oak_b": dict(src="island_tree_02", keep=0.045, trunk=0.05, height=(9, 12)),
    "tree_birch_a": dict(src="tree_small_02", keep=0.03, trunk=0.05, height=(8, 11)),
    "tree_pine_a": dict(src="fir_tree_01", pick="fir_tree_01_c", keep=0.12, maxscale=2.9, trunk=0.08, height=(14, 18)),
    "tree_pine_b": dict(src="fir_tree_01", pick="fir_tree_01_b", keep=0.03, maxscale=5.8, trunk=0.06, height=(12, 15)),
    "bush_a": dict(src="island_tree_03", keep=0.012, maxscale=5.0, trunk=0.03, height=(2.2, 2.8), impostor=True),
    "bush_b": dict(src="island_tree_02", keep=0.02, maxscale=4.5, trunk=0.03, height=(1.6, 2.0), impostor=True),
    "grass_tuft": dict(src="grass_medium_01", keep=0.6, trunk=1.0, impostor=False, largest=True),
    "fern": dict(src="fern_02", keep=0.6, trunk=0.5, impostor=False, largest=True),
    "flowers": dict(src="dandelion_01", keep=1.0, trunk=0.5, impostor=False, largest=True),
    "rock_a": dict(src="rock_moss_set_01", rock=0.12, largest=True),
    "rock_b": dict(src="boulder_01", rock=0.05, largest=True),
    "rock_c": dict(src="rock_moss_set_02", rock=0.12, largest=True),
}

FOLIAGE_WORDS = ("twig", "leaf", "leaves", "foliage", "needle", "grass", "fern", "flower", "petal", "dandelion", "shrub")


def is_foliage(mat):
    if mat is None:
        return False
    n = mat.name.lower()
    if any(w in n for w in ("bark", "trunk", "branch", "wood", "stem")) and "twig" not in n:
        return False
    if any(w in n for w in FOLIAGE_WORDS):
        return True
    # anything whose alpha is driven by a texture is a card material
    b = next((x for x in mat.node_tree.nodes if x.type == "BSDF_PRINCIPLED"), None) if mat.use_nodes else None
    return bool(b and b.inputs["Alpha"].is_linked)


def import_source(spec):
    path = glob.glob(os.path.join(SRC, spec["src"], "*.gltf"))[0]
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    objs = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    if spec.get("pick"):
        objs = [o for o in objs if o.name.startswith(spec["pick"])]
    elif spec.get("largest"):
        objs = [max(objs, key=lambda o: o.dimensions.length)]
    for o in list(bpy.data.objects):
        if o.type == "MESH" and o not in objs:
            bpy.data.objects.remove(o, do_unlink=True)
    for o in list(bpy.data.objects):
        if o.type != "MESH":
            # keep transforms of the picked meshes when deleting their empties
            pass
    for o in objs:
        mw = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = mw
    for o in list(bpy.data.objects):
        if o.type != "MESH":
            bpy.data.objects.remove(o, do_unlink=True)
    for o in objs:
        lib.apply_transform(o)
    obj = lib.join(objs, "src") if len(objs) > 1 else objs[0]
    if len(objs) > 1:
        obj.name = "src"
    return obj


def components(me, face_mask):
    """Connected-component label per face (faces restricted by mask), via label propagation."""
    nv = len(me.vertices)
    lt = np.zeros(len(me.polygons), np.int32)
    ls = np.zeros(len(me.polygons), np.int32)
    me.polygons.foreach_get("loop_total", lt)
    me.polygons.foreach_get("loop_start", ls)
    lv = np.zeros(len(me.loops), np.int32)
    me.loops.foreach_get("vertex_index", lv)
    fidx = np.nonzero(face_mask)[0]
    face_of_loop = np.repeat(fidx, lt[fidx])
    loops = np.concatenate([np.arange(ls[f], ls[f] + lt[f]) for f in fidx]) if len(fidx) else np.zeros(0, np.int64)
    verts = lv[loops]
    label = np.arange(nv)
    for _ in range(200):
        fmin = np.full(len(me.polygons), nv, np.int64)
        np.minimum.at(fmin, face_of_loop, label[verts])
        new = label.copy()
        np.minimum.at(new, verts, fmin[face_of_loop])
        if np.array_equal(new, label):
            break
        label = new
    face_label = np.full(len(me.polygons), -1, np.int64)
    first = ls[fidx]
    face_label[fidx] = label[lv[first]]
    return face_label, lv, ls, lt


def thin_foliage(obj, keep, seed=1, maxscale=3.2):
    """Delete a random (1-keep) of the foliage cards, scale the survivors up around their centre."""
    me = obj.data
    fol = np.array([is_foliage(m) for m in me.materials] or [False])
    mi = np.zeros(len(me.polygons), np.int32)
    me.polygons.foreach_get("material_index", mi)
    mask = fol[mi] if len(fol) else np.zeros(len(mi), bool)
    if keep >= 0.999 or not mask.any():
        return mask
    face_label, lv, ls, lt = components(me, mask)
    labels = np.unique(face_label[mask])
    rng = np.random.RandomState(seed)
    kept = labels[rng.rand(len(labels)) < keep]
    keep_face = np.isin(face_label, kept)
    co = np.zeros(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    # per-component centre, then scale its vertices
    vlabel = np.full(len(me.vertices), -1, np.int64)
    for f in np.nonzero(keep_face)[0][:0]:
        pass
    fl = np.nonzero(keep_face)[0]
    loops = np.concatenate([np.arange(ls[f], ls[f] + lt[f]) for f in fl]) if len(fl) else np.zeros(0, np.int64)
    vv = lv[loops]
    vlabel[vv] = np.repeat(face_label[fl], lt[fl])
    sel = vlabel >= 0
    uniq, inv = np.unique(vlabel[sel], return_inverse=True)
    sums = np.zeros((len(uniq), 3))
    np.add.at(sums, inv, co[sel])
    cnt = np.bincount(inv)
    centre = sums / cnt[:, None]
    s = min(maxscale, 1.0 / math.sqrt(keep))
    co[sel] = centre[inv] + (co[sel] - centre[inv]) * s
    me.vertices.foreach_set("co", co.ravel())
    # delete the culled cards
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    dead = [bm.faces[i] for i in np.nonzero(mask & ~keep_face)[0]]
    bmesh.ops.delete(bm, geom=dead, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(me)
    bm.free()
    me.update()
    return None


def decimate_non_foliage(obj, ratio):
    """Collapse-decimate only the trunk/bark part by splitting it off and joining it back."""
    if ratio >= 0.999:
        return obj
    me = obj.data
    fol_idx = [i for i, m in enumerate(me.materials) if is_foliage(m)]
    if all(p.material_index in fol_idx for p in me.polygons):
        return obj
    if not fol_idx:
        decimate_all(obj, ratio)
        return obj
    lib.select_only([obj])
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="DESELECT")
    bpy.ops.object.mode_set(mode="OBJECT")
    for p in me.polygons:
        p.select = p.material_index not in fol_idx
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.separate(type="SELECTED")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o != obj]
    for t in parts:
        d = t.modifiers.new("dec", "DECIMATE")
        d.ratio = ratio
        d.use_collapse_triangulate = True
        lib.apply_modifiers(t)
    return lib.join([obj] + parts, obj.name)


def decimate_all(obj, ratio):
    d = obj.modifiers.new("dec", "DECIMATE")
    d.ratio = ratio
    lib.apply_modifiers(obj)


def shrink_textures(maxsize=1024):
    for img in bpy.data.images:
        if img.size[0] > maxsize or img.size[1] > maxsize:
            k = maxsize / max(img.size)
            img.scale(int(img.size[0] * k), int(img.size[1] * k))


def base_at_origin(obj, height=None):
    vs = np.zeros(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", vs)
    vs = vs.reshape(-1, 3)
    # centre on the trunk base: the mean of the lowest 2% of vertices
    low = vs[vs[:, 2] <= np.percentile(vs[:, 2], 2)]
    off = np.array([low[:, 0].mean(), low[:, 1].mean(), vs[:, 2].min()])
    vs -= off
    if height:
        h = vs[:, 2].max()
        target = sum(height) / 2
        if h > 0 and not (height[0] <= h <= height[1]):
            vs *= target / h
    obj.data.vertices.foreach_set("co", vs.ravel())
    obj.data.update()


def dilate_rgb(arr, iters=12):
    """Bleed opaque colours into transparent pixels so mipmaps don't get dark halos."""
    rgb, a = arr[..., :3].copy(), arr[..., 3]
    filled = a > 0.5
    for _ in range(iters):
        acc = np.zeros_like(rgb)
        n = np.zeros(a.shape)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            m = np.roll(filled, (dy, dx), (0, 1))
            acc += np.roll(rgb, (dy, dx), (0, 1)) * m[..., None]
            n += m
        grow = (~filled) & (n > 0)
        rgb[grow] = acc[grow] / n[grow][:, None]
        filled = filled | grow
    out = arr.copy()
    out[..., :3] = rgb
    return out


def render_impostor(obj, kind, frames=8, fw=256, fh=512):
    """Orthographic Cycles renders from `frames` azimuths, tiled horizontally into one RGBA sheet."""
    sc = bpy.context.scene
    bpy.context.view_layer.update()
    co = np.zeros(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    h = float(co[:, 2].max())
    # width: twice the largest horizontal reach from the trunk axis, so every azimuth fits
    w = float(np.sqrt(co[:, 0] ** 2 + co[:, 1] ** 2).max()) * 2.05
    fh = int(fw * max(1.0, h / w))
    fh = min(1024, int(round(fh / 64)) * 64)
    cd = bpy.data.cameras.new("icam")
    cd.type = "ORTHO"
    cd.sensor_fit = "HORIZONTAL"  # ortho_scale spans the frame width, even for tall frames
    cam = lib.link(bpy.data.objects.new("icam", cd))
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = fw, fh
    cd.ortho_scale = max(w, h * fw / fh)
    sc.render.film_transparent = True
    sc.view_settings.view_transform = "Standard"
    wd = bpy.data.worlds.new("iw")
    wd.use_nodes = True
    bg = next(n for n in wd.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (0.85, 0.9, 1.0, 1)
    bg.inputs[1].default_value = 0.9
    sc.world = wd
    ld = bpy.data.lights.new("isun", "SUN")
    ld.energy = 2.2
    ld.angle = math.radians(15)
    sun = lib.link(bpy.data.objects.new("isun", ld))
    sc.cycles.samples = 48
    tiles = []
    cz = h * 0.5
    for i in range(frames):
        a = 2 * math.pi * i / frames
        # camera looks toward the tree; frame i is seen from azimuth a (game convention: around +Y up)
        d = Vector((math.sin(a), -math.cos(a), 0))
        cam.location = Vector((0, 0, cz)) + d * 60
        cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
        sun.rotation_euler = (math.radians(40), 0, a + math.radians(35))
        p = os.path.join(lib.TEXTURES, f"_imp_{kind}_{i}.png")
        sc.render.filepath = p
        sc.render.image_settings.file_format = "PNG"
        sc.render.image_settings.color_mode = "RGBA"
        bpy.ops.render.render(write_still=True)
        img = bpy.data.images.load(p)
        tiles.append(lib.image_to_array(img).copy())
        bpy.data.images.remove(img)
        os.remove(p)
    sheet = np.concatenate(tiles, axis=1)
    sheet = dilate_rgb(sheet)
    out = os.path.join(lib.TEXTURES, f"impostor_{kind}.png")
    lib.write_png(out, sheet)
    bpy.data.objects.remove(cam, do_unlink=True)
    bpy.data.objects.remove(sun, do_unlink=True)
    return dict(texture=f"assets/textures/impostor_{kind}.png", width=cd.ortho_scale, height=cd.ortho_scale * fh / fw,
                frames=frames)


def tri_count(obj):
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def build(kind, spec):
    lib.reset()
    obj = import_source(spec)
    before = tri_count(obj)
    if "rock" in spec:
        decimate_all(obj, spec["rock"])
    else:
        thin_foliage(obj, spec.get("keep", 1.0), seed=sum(map(ord, kind)), maxscale=spec.get("maxscale", 3.2))
        obj = decimate_non_foliage(obj, spec.get("trunk", 1.0))
    base_at_origin(obj, spec.get("height"))
    obj.name = kind
    obj.data.name = kind
    shrink_textures(1024)
    bpy.context.view_layer.update()
    print(f"[polyhaven] {kind} <- {spec['src']}: {before} -> {tri_count(obj)} tris, size "
          f"{tuple(round(v, 1) for v in obj.dimensions)}")
    lib.preview([obj], kind, elev=8, azim=30)
    lib.export_glb([obj], kind)
    if spec.get("impostor", "rock" not in spec and spec.get("height")):
        return render_impostor(obj, kind)
    return None


def impostor_only(kind):
    """Re-render the impostor sheet from the already exported GLB (fast)."""
    lib.reset()
    bpy.ops.import_scene.gltf(filepath=os.path.join(lib.MODELS, kind + ".glb"))
    objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    for o in objs:
        mw = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = mw
        lib.apply_transform(o)
    obj = lib.join(objs, kind) if len(objs) > 1 else objs[0]
    return render_impostor(obj, kind)


def main():
    kinds = lib.args() or list(SPECS) + ["ground"]
    if kinds and kinds[0] == "impostors":
        meta_path = os.path.join(lib.MODELS, "impostors.json")
        meta = json.load(open(meta_path))
        for k in kinds[1:] or [k for k, v in SPECS.items() if v.get("impostor", "rock" not in v and v.get("height"))]:
            meta[k] = impostor_only(k)
            print("[impostor]", k, meta[k])
            with open(meta_path, "w") as f:
                json.dump(meta, f, indent=1)
        return
    if "ground" in kinds:
        ground_textures()
        kinds = [k for k in kinds if k != "ground"]
    meta_path = os.path.join(lib.MODELS, "impostors.json")
    meta = json.load(open(meta_path)) if os.path.exists(meta_path) else {}
    for k in kinds:
        print("=====", k)
        info = build(k, SPECS[k])
        if info:
            meta[k] = info
        with open(meta_path, "w") as f:
            json.dump(meta, f, indent=1)


# --------------------------------------------------------------------------- photoscanned ground textures

TEX_SRC = os.path.join(lib.ROOT, "sources", "polyhaven", "textures")
# game name -> (poly haven texture, size)
GROUND = {"ps_sand": ("coast_sand_01", 1024), "ps_mud": ("brown_mud", 1024), "ps_leafy": ("leafy_grass", 1024),
          "ps_forest": ("forest_ground_04", 1024)}


def ground_textures():
    for name, (src, size) in GROUND.items():
        for m, suffix in (("Diffuse", "color"), ("nor_gl", "normal"), ("Rough", "rough")):
            p = glob.glob(os.path.join(TEX_SRC, src, f"{src}_{m}.*"))
            if not p:
                continue
            img = bpy.data.images.load(p[0])
            _ = img.pixels[0]
            img.scale(size, size)
            out = os.path.join(lib.TEXTURES, f"{name}_{suffix}.jpg")
            bpy.context.scene.render.image_settings.quality = 90
            img.filepath_raw = out
            img.file_format = "JPEG"
            img.save()
            print("[ground]", out, os.path.getsize(out) // 1024, "KB")


if __name__ == "__main__":
    main()
