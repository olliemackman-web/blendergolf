"""Shared helpers for the BlenderGolf asset build scripts.

Every script runs headless:  blender -b --factory-startup -P blender/<script>.py
Paths are resolved relative to the repository root.
"""
import math
import os
import random
import sys

import bpy
import bmesh
import numpy as np
from mathutils import Vector, Matrix

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "assets", "models")
TEXTURES = os.path.join(ROOT, "assets", "textures")
HOLES = os.path.join(ROOT, "assets", "holes")
for _d in (MODELS, TEXTURES, HOLES):
    os.makedirs(_d, exist_ok=True)


def args():
    """Arguments after `--` on the blender command line."""
    return sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


# --------------------------------------------------------------------------- scene

def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    set_engine("CYCLES")
    sc.cycles.samples = 64
    sc.cycles.use_denoising = True
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        for d in prefs.devices:
            d.use = True
        sc.cycles.device = "GPU"
    except Exception as e:  # CPU fallback
        print("GPU unavailable:", e)
    sc.unit_settings.system = "METRIC"
    return sc


def set_engine(name):
    try:
        bpy.context.scene.render.engine = name
    except TypeError as e:
        print("engine", name, "unavailable:", e)


def link(obj, coll=None):
    (coll or bpy.context.scene.collection).objects.link(obj)
    return obj


def mesh_obj(name, bm_or_mesh):
    if isinstance(bm_or_mesh, bmesh.types.BMesh):
        me = bpy.data.meshes.new(name)
        bm_or_mesh.to_mesh(me)
        bm_or_mesh.free()
    else:
        me = bm_or_mesh
    return link(bpy.data.objects.new(name, me))


def select_only(objs, active=None):
    bpy.context.view_layer.update()
    for o in bpy.context.scene.objects:
        if o is not None:
            o.select_set(False)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = active or (objs[0] if objs else None)


def apply_modifiers(obj):
    select_only([obj])
    dg = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    me = bpy.data.meshes.new_from_object(ev, depsgraph=dg)
    obj.modifiers.clear()
    old = obj.data
    obj.data = me
    if old.users == 0:
        bpy.data.meshes.remove(old)
    return obj


def apply_transform(obj):
    select_only([obj])
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def shade_smooth(obj, angle=40):
    for p in obj.data.polygons:
        p.use_smooth = True
    try:
        select_only([obj])
        bpy.ops.object.shade_auto_smooth(angle=math.radians(angle))
    except Exception:
        try:
            bpy.ops.object.shade_smooth_by_angle(angle=math.radians(angle))
        except Exception as e:
            print("auto smooth unavailable", e)


def join(objs, name):
    select_only(objs, objs[0])
    bpy.ops.object.join()
    o = bpy.context.view_layer.objects.active
    o.name = name
    o.data.name = name
    return o


def smart_uv(obj, margin=0.02, angle=66):
    select_only([obj])
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(angle), island_margin=margin)
    bpy.ops.object.mode_set(mode="OBJECT")


def set_origin_bottom(obj):
    """Move origin to bottom-centre of the bounding box."""
    vs = [v.co for v in obj.data.vertices]
    minz = min(v.z for v in vs)
    cx = (min(v.x for v in vs) + max(v.x for v in vs)) / 2
    cy = (min(v.y for v in vs) + max(v.y for v in vs)) / 2
    off = Vector((cx, cy, minz))
    for v in obj.data.vertices:
        v.co -= off
    obj.location = (0, 0, 0)


# --------------------------------------------------------------------------- materials

def principled(mat):
    return next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")


def pbr(name, color=(0.8, 0.8, 0.8), rough=0.5, metal=0.0, **extra):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    b = principled(m)
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    for k, v in extra.items():
        key = k.replace("_", " ").title()
        if key in b.inputs:
            b.inputs[key].default_value = v
    return m


def node(nt, kind, loc=(0, 0), **props):
    n = nt.nodes.new(kind)
    n.location = loc
    for k, v in props.items():
        if k in n.inputs:
            n.inputs[k].default_value = v
        else:
            setattr(n, k, v)
    return n


def assign(obj, mat):
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def srgb(hexstr):
    """'#rrggbb' -> linear RGB tuple."""
    h = hexstr.lstrip("#")
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


# --------------------------------------------------------------------------- baking

def new_image(name, size, alpha=False, data=False):
    if name in bpy.data.images:
        bpy.data.images.remove(bpy.data.images[name])
    img = bpy.data.images.new(name, size, size, alpha=alpha, float_buffer=data)
    if data:
        img.colorspace_settings.name = "Non-Color"
    return img


def _set_bake_target(obj, img):
    for slot in obj.material_slots:
        nt = slot.material.node_tree
        n = nt.nodes.get("__bake__") or nt.nodes.new("ShaderNodeTexImage")
        n.name = "__bake__"
        n.image = img
        nt.nodes.active = n


def _clear_bake_target(obj):
    for slot in obj.material_slots:
        nt = slot.material.node_tree
        n = nt.nodes.get("__bake__")
        if n:
            nt.nodes.remove(n)


def bake(obj, kind, size=1024, high=None, samples=16, margin=8, extrusion=0.02):
    """Bake one map for `obj`. kind: color|rough|normal|ao|emit. Returns the image."""
    sc = bpy.context.scene
    sc.cycles.samples = samples
    data = kind in ("rough", "normal", "ao")
    img = new_image(f"{obj.name}_{kind}", size, data=data)
    _set_bake_target(obj, img)
    if high:
        select_only([high, obj], obj)
    else:
        select_only([obj])
    bs = sc.render.bake
    bs.margin = margin
    bs.use_selected_to_active = bool(high)
    bs.cage_extrusion = extrusion
    kw = {}
    if kind == "color":
        kw = dict(type="DIFFUSE", pass_filter={"COLOR"})
    elif kind == "rough":
        kw = dict(type="ROUGHNESS")
    elif kind == "normal":
        kw = dict(type="NORMAL", normal_space="TANGENT")
    elif kind == "ao":
        kw = dict(type="AO")
    elif kind == "emit":
        kw = dict(type="EMIT")
    bpy.ops.object.bake(use_selected_to_active=bool(high), cage_extrusion=extrusion, margin=margin, **kw)
    _clear_bake_target(obj)
    return img


def save_image(img, path, quality=88):
    """Save an image as PNG/JPEG depending on the extension."""
    sc = bpy.context.scene
    st = sc.render.image_settings
    ext = os.path.splitext(path)[1].lower()
    st.file_format = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
    st.color_mode = "RGBA" if (st.file_format == "PNG" and img.alpha_mode != "NONE" and path.endswith("_a.png")) else "RGB"
    if st.file_format == "JPEG":
        st.quality = quality
    else:
        st.color_depth = "8"
        st.compression = 90
    try:
        st.color_management = "OVERRIDE"
        st.view_settings.view_transform = "Standard"
    except Exception:
        pass
    img.save_render(path, scene=sc)
    return path


def baked_material(name, color_img=None, rough_img=None, normal_img=None, metal=0.0,
                   rough=0.5, normal_strength=1.0, alpha_img=None, uv_scale=None):
    """Image-texture principled material that the glTF exporter understands."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = principled(m)
    b.inputs["Metallic"].default_value = metal
    b.inputs["Roughness"].default_value = rough
    if color_img:
        t = node(nt, "ShaderNodeTexImage", (-600, 300), image=color_img)
        nt.links.new(t.outputs["Color"], b.inputs["Base Color"])
        if alpha_img is True:
            nt.links.new(t.outputs["Alpha"], b.inputs["Alpha"])
            m.blend_method = "CLIP" if hasattr(m, "blend_method") else None
    if rough_img:
        t = node(nt, "ShaderNodeTexImage", (-600, 0), image=rough_img)
        t.image.colorspace_settings.name = "Non-Color"
        sep = node(nt, "ShaderNodeSeparateColor", (-300, 0))
        nt.links.new(t.outputs["Color"], sep.inputs[0])
        nt.links.new(sep.outputs[1], b.inputs["Roughness"])  # glTF reads G
    if normal_img:
        t = node(nt, "ShaderNodeTexImage", (-600, -300), image=normal_img)
        t.image.colorspace_settings.name = "Non-Color"
        nm = node(nt, "ShaderNodeNormalMap", (-300, -300))
        nm.inputs["Strength"].default_value = normal_strength
        nt.links.new(t.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], b.inputs["Normal"])
    return m


def load_image(path, data=False):
    img = bpy.data.images.load(path, check_existing=True)
    if data:
        img.colorspace_settings.name = "Non-Color"
    return img


def bake_and_save(obj, prefix, size=1024, maps=("color", "rough", "normal"), high=None,
                  metal=0.0, samples=16, extrusion=0.02, jpg=True):
    """Bake maps, save them to assets/textures, swap obj onto an image material."""
    paths = {}
    for k in maps:
        img = bake(obj, k, size, high=high, samples=samples, extrusion=extrusion)
        ext = ".jpg" if (jpg and k == "color") else ".png"
        p = os.path.join(TEXTURES, f"{prefix}_{k}{ext}")
        save_image(img, p)
        paths[k] = p
    mat = baked_material(
        prefix,
        color_img=load_image(paths["color"]) if "color" in paths else None,
        rough_img=load_image(paths["rough"], True) if "rough" in paths else None,
        normal_img=load_image(paths["normal"], True) if "normal" in paths else None,
        metal=metal,
    )
    assign(obj, mat)
    return mat


# --------------------------------------------------------------------------- export

def export_glb(objs, name, extra_export=None):
    path = os.path.join(MODELS, name + ".glb")
    select_only(objs)
    kw = dict(
        filepath=path,
        export_format="GLB",
        use_selection=True,
        export_apply=True,
        export_yup=True,
        export_texcoords=True,
        export_normals=True,
        export_tangents=False,
        export_materials="EXPORT",
        export_image_format="WEBP",
        export_draco_mesh_compression_enable=False,
    )
    if extra_export:
        kw.update(extra_export)
    try:
        bpy.ops.export_scene.gltf(**kw)
    except TypeError as e:
        # drop options this Blender does not know about
        print("export option issue:", e)
        for k in ("export_image_format", "export_draco_mesh_compression_enable", "export_tangents"):
            kw.pop(k, None)
        bpy.ops.export_scene.gltf(**kw)
    print(f"[export] {path}  {os.path.getsize(path) / 1024:.0f} KB")
    return path


# --------------------------------------------------------------------------- tiling

def make_tileable(arr, blend=0.25):
    """Cross-fade an HxWxC float array so it wraps seamlessly."""
    h, w = arr.shape[:2]
    out = arr.copy()
    for axis, n in ((1, w), (0, h)):
        b = int(n * blend)
        shifted = np.roll(out, n // 2, axis=axis)
        ramp = np.ones(n)
        t = np.linspace(0, 1, b)
        t = t * t * (3 - 2 * t)
        ramp[:b] = t
        ramp[-b:] = t[::-1]
        shape = [1, 1, 1]
        shape[axis] = n
        r = ramp.reshape(shape)
        out = out * r + shifted * (1 - r)
    return out


def image_to_array(img):
    w, h = img.size
    a = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    return a.reshape(h, w, 4)


def array_to_image(arr, name, data=False):
    h, w = arr.shape[:2]
    if name in bpy.data.images:
        bpy.data.images.remove(bpy.data.images[name])
    img = bpy.data.images.new(name, w, h, alpha=True, float_buffer=data)
    if data:
        img.colorspace_settings.name = "Non-Color"
    if arr.shape[2] == 3:
        arr = np.concatenate([arr, np.ones((h, w, 1), np.float32)], axis=2)
    img.pixels.foreach_set(arr.astype(np.float32).ravel())
    return img


def rng(seed):
    random.seed(seed)
    np.random.seed(seed)


# --------------------------------------------------------------------------- previews

PREVIEW_DIR = os.environ.get("BG_PREVIEW", "")


def preview(objs, name, size=640, elev=18, azim=35, samples=48, ground=True, sun=True, bounds=None):
    """Studio render of `objs` to $BG_PREVIEW/<name>.png (skipped when unset)."""
    if not PREVIEW_DIR:
        return
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    sc = bpy.context.scene
    pts = []
    for o in objs:
        pts += [o.matrix_world @ Vector(c) for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    if bounds:
        lo, hi = Vector(bounds[0]), Vector(bounds[1])
    c = (lo + hi) / 2
    r = max((hi - lo).length / 2, 1e-3)
    temp = []
    cam_d = bpy.data.cameras.new("pcam")
    cam_d.lens = 70
    cam = link(bpy.data.objects.new("pcam", cam_d))
    temp.append(cam)
    d = r / math.tan(cam_d.angle / 2) * 1.08
    e, a = math.radians(elev), math.radians(azim)
    cam.location = c + Vector((math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e))) * d
    cam.rotation_euler = (c - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam_d.clip_start = d / 100
    cam_d.clip_end = d * 10
    sc.camera = cam
    if sun:
        ld = bpy.data.lights.new("psun", "SUN")
        ld.energy = 3.5
        ld.angle = math.radians(3)
        s = link(bpy.data.objects.new("psun", ld))
        s.rotation_euler = (math.radians(50), math.radians(10), math.radians(-40))
        temp.append(s)
    if ground:
        bpy.ops.mesh.primitive_plane_add(size=r * 40, location=(c.x, c.y, lo.z))
        g = bpy.context.active_object
        assign(g, pbr("__pground", (0.35, 0.36, 0.33), 0.8))
        temp.append(g)
    w = bpy.data.worlds.new("pworld")
    w.use_nodes = True
    bg = next(n for n in w.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (0.55, 0.62, 0.75, 1)
    bg.inputs[1].default_value = 0.6
    old_world = sc.world
    sc.world = w
    sc.render.resolution_x = sc.render.resolution_y = size
    sc.cycles.samples = samples
    try:
        sc.view_settings.view_transform = "AgX"
    except Exception:
        pass
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = os.path.join(PREVIEW_DIR, name + ".png")
    bpy.ops.render.render(write_still=True)
    for o in temp:
        bpy.data.objects.remove(o, do_unlink=True)
    sc.world = old_world
    print("[preview]", sc.render.filepath)


def write_png(path, arr):
    """Write an HxWx(3|4) float [0,1] array as an 8-bit PNG, straight alpha, top row first."""
    import struct
    import zlib
    a = np.clip(np.asarray(arr) * 255 + 0.5, 0, 255).astype(np.uint8)[::-1]  # Blender rows are bottom-up
    h, w, c = a.shape
    raw = b"".join(b"\x00" + a[y].tobytes() for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6 if c == 4 else 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return path


def png_to_jpg(png_path, quality=90, remove=True):
    """Re-encode an image file as JPEG (raw pixels, no view transform). Returns the new path."""
    img = bpy.data.images.load(png_path)
    _ = img.pixels[0]  # force the pixels into memory before re-pointing the file path
    out = os.path.splitext(png_path)[0] + ".jpg"
    bpy.context.scene.render.image_settings.quality = quality
    img.filepath_raw = out
    img.file_format = "JPEG"
    img.save()
    bpy.data.images.remove(img)
    if remove and os.path.abspath(out) != os.path.abspath(png_path) and os.path.exists(png_path):
        os.remove(png_path)
    print("[jpg]", out, os.path.getsize(out) // 1024, "KB")
    return out
