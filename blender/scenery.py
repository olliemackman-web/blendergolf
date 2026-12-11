"""Course scenery: rendered texture atlases, trees, bushes, rocks, reeds, grass tufts.

    blender -b --factory-startup -P blender/scenery.py -- [step ...]

Steps: textures (leaf/needle/grass-card atlases + bark), trees, rocks, plants.
"""
import math
import os
import random
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector, Matrix, Euler, noise

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402
from lib import pbr, srgb, node  # noqa: E402

T = lib.TEXTURES


# =========================================================================== atlas rendering

def ortho_scene(size, scale, transparent=True, light=1.0, sun=0.0):
    sc = bpy.context.scene
    cd = bpy.data.cameras.new("acam")
    cd.type = "ORTHO"
    cd.ortho_scale = scale
    cam = lib.link(bpy.data.objects.new("acam", cd))
    cam.location = (0, 0, 10)
    sc.camera = cam
    sc.render.resolution_x = sc.render.resolution_y = size
    sc.render.film_transparent = transparent
    w = bpy.data.worlds.new("aw")
    w.use_nodes = True
    bg = next(n for n in w.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (1, 1, 1, 1)
    bg.inputs[1].default_value = light
    sc.world = w
    if sun:
        ld = bpy.data.lights.new("asun", "SUN")
        ld.energy = sun
        ld.angle = math.radians(20)
        s = lib.link(bpy.data.objects.new("asun", ld))
        s.rotation_euler = (math.radians(25), math.radians(15), 0)
    sc.view_settings.view_transform = "Standard"
    sc.view_settings.look = "None"
    return cam


def render_to(path, samples=64, rgba=True):
    sc = bpy.context.scene
    sc.cycles.samples = samples
    st = sc.render.image_settings
    st.file_format = "PNG"
    st.color_mode = "RGBA" if rgba else "RGB"
    st.color_depth = "8"
    sc.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print("[render]", path)


def normal_override(objs):
    """Swap every material for one that emits the world normal (for a top-down normal map)."""
    m = bpy.data.materials.new("__normal")
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = node(nt, "ShaderNodeOutputMaterial", (400, 0))
    geo = node(nt, "ShaderNodeNewGeometry", (-600, 0))
    vm = node(nt, "ShaderNodeVectorMath", (-300, 0), operation="MULTIPLY_ADD")
    vm.inputs[1].default_value = (0.5, 0.5, 0.5)
    vm.inputs[2].default_value = (0.5, 0.5, 0.5)
    nt.links.new(geo.outputs["Normal"], vm.inputs[0])
    em = node(nt, "ShaderNodeEmission", (0, 0))
    nt.links.new(vm.outputs[0], em.inputs["Color"])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    for o in objs:
        o.data.materials.clear()
        o.data.materials.append(m)


def random_color_material(name, colors, rough=0.6, translucency=0.0, alpha_from=None):
    """Material picking a colour per object/attribute via Object Info random."""
    m = pbr(name, colors[0], rough)
    nt = m.node_tree
    b = lib.principled(m)
    oi = node(nt, "ShaderNodeObjectInfo", (-900, 200))
    attr = node(nt, "ShaderNodeAttribute", (-900, 0), attribute_name="rnd")
    mx = node(nt, "ShaderNodeMath", (-700, 100), operation="ADD")
    nt.links.new(oi.outputs["Random"], mx.inputs[0])
    nt.links.new(attr.outputs["Fac"], mx.inputs[1])
    fr = node(nt, "ShaderNodeMath", (-550, 100), operation="FRACT")
    nt.links.new(mx.outputs[0], fr.inputs[0])
    ramp = node(nt, "ShaderNodeValToRGB", (-400, 100))
    cr = ramp.color_ramp
    cr.interpolation = "LINEAR"
    for i, c in enumerate(colors):
        pos = i / max(1, len(colors) - 1)
        if i < len(cr.elements):
            cr.elements[i].position = pos
            cr.elements[i].color = (*c, 1)
        else:
            e = cr.elements.new(pos)
            e.color = (*c, 1)
    nt.links.new(fr.outputs[0], ramp.inputs[0])
    # darken towards the leaf base / blade root via the "shade" attribute
    sh = node(nt, "ShaderNodeAttribute", (-400, -200), attribute_name="shade")
    mul = node(nt, "ShaderNodeMix", (-150, 50))
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs[0].default_value = 1.0
    nt.links.new(ramp.outputs[0], mul.inputs[6])
    nt.links.new(sh.outputs["Color"], mul.inputs[7])
    nt.links.new(mul.outputs[2], b.inputs["Base Color"])
    return m


def add_attr(me, name, values, domain="POINT", kind="FLOAT"):
    a = me.attributes.new(name, kind, domain)
    if kind == "FLOAT":
        a.data.foreach_set("value", values)
    else:
        a.data.foreach_set("color", values)


def leaf_mesh(verts, faces, shade, rnd):
    """Build mesh with per-vertex 'shade' colour and 'rnd' value."""
    me = bpy.data.meshes.new("leaves")
    me.from_pydata(verts, [], faces)
    add_attr(me, "rnd", np.repeat(rnd, 1).astype(np.float32))
    cols = np.repeat(np.array(shade, np.float32)[:, None], 4, axis=1)
    cols[:, 3] = 1
    add_attr(me, "shade", cols.ravel(), kind="FLOAT_COLOR")
    me.update()
    return me


def leaf_shape(length, width, n=7, lobes=0):
    """Outline of one leaf along +Y; returns (verts, faces, shade) with a centre rib fold."""
    left, right = [], []
    for i in range(n + 1):
        t = i / n
        w = width * (math.sin(math.pi * t) ** 0.75) * (1 - 0.25 * t)
        if lobes:
            w *= 0.75 + 0.25 * abs(math.sin(t * math.pi * lobes))
        left.append((-w, t * length))
        right.append((w, t * length))
    verts, shade = [], []
    for i in range(n + 1):
        t = i / n
        fold = 0.18 * width
        verts += [(left[i][0], left[i][1], fold * 0.0), (0.0, left[i][1], fold), (right[i][0], right[i][1], 0.0)]
        s = 0.55 + 0.45 * t
        shade += [s * 0.9, s, s * 0.9]
    faces = []
    for i in range(n):
        a = i * 3
        faces += [(a, a + 1, a + 4, a + 3), (a + 1, a + 2, a + 5, a + 4)]
    return verts, faces, shade


def build_leaf_atlas(path, kind, size=1024, seed=1):
    """Render a leafy twig cluster top-down into an RGBA texture filling the frame."""
    lib.reset()
    lib.rng(seed)
    ortho_scene(size, 1.0, light=0.9, sun=2.2)
    verts, faces, shade, rnd = [], [], [], []
    if kind == "oak":
        cols = [srgb("#2f4a1b"), srgb("#3f5f22"), srgb("#4f7027"), srgb("#5d7a2c"), srgb("#3a5520")]
        count, L, W, lobes = 120, 0.15, 0.058, 3
    elif kind == "birch":
        cols = [srgb("#56782a"), srgb("#6b8c30"), srgb("#7f9c38"), srgb("#a1a842"), srgb("#4b6d25")]
        count, L, W, lobes = 190, 0.095, 0.042, 0
    elif kind == "bush":
        cols = [srgb("#26401a"), srgb("#355a22"), srgb("#44692a"), srgb("#2c4a1d")]
        count, L, W, lobes = 260, 0.075, 0.035, 0
    else:  # pine needles: many thin long blades radiating from twigs
        cols = [srgb("#2c4a22"), srgb("#38592a"), srgb("#456a30"), srgb("#30502a")]
        count, L, W, lobes = 0, 0, 0, 0

    def add(vs, fs, sh, r, mat):
        base = len(verts)
        for v in vs:
            verts.append(tuple(mat @ Vector(v)))
        for f in fs:
            faces.append(tuple(base + i for i in f))
        shade.extend(sh)
        rnd.extend([r] * len(vs))

    twig_pts = []
    if kind != "pine":
        # a few twigs from the centre-bottom; leaves along them, cluster stays inside the circle
        for b in range(5):
            ang = math.radians(-60 + b * 30 + random.uniform(-10, 10))
            d = Vector((math.sin(ang), math.cos(ang), 0))
            start = Vector((0, -0.42, 0))
            for k in range(12):
                twig_pts.append(start + d * (k / 11) * 0.8)
        ctr = Vector((0, 0.04, 0))
        for i in range(count):
            r = 0.41 * math.sqrt(random.random())
            a = random.uniform(0, 2 * math.pi)
            p = ctr + Vector((math.cos(a) * r, math.sin(a) * r, 0))
            s = random.uniform(0.75, 1.25) * (1.1 - 0.3 * r / 0.41)
            vs, fs, sh = leaf_shape(L * s, W * s, 7, lobes)
            out_ang = math.atan2(p.x - ctr.x, p.y - ctr.y)  # leaves point away from the centre
            rot = Euler((random.uniform(-0.5, 0.5), random.uniform(-0.5, 0.5),
                         -out_ang + random.gauss(0, 0.6)))
            m = Matrix.Translation((p.x, p.y, 0.1 - r * 0.15 + random.uniform(0, 0.04))) @ rot.to_matrix().to_4x4()
            add(vs, fs, sh, random.random(), m)
    else:
        for b in range(9):
            ang = math.radians(-70 + b * 17.5)
            d = Vector((math.sin(ang), math.cos(ang), 0))
            start = Vector((0, -0.45, 0))
            ln = random.uniform(0.55, 0.85)
            for k in range(40):
                t = k / 39
                p = start + d * t * ln
                for side in range(6):
                    a = ang + random.choice((-1, 1)) * random.uniform(0.4, 1.2)
                    nd = Vector((math.sin(a), math.cos(a), 0))
                    nl = random.uniform(0.07, 0.11) * (1.1 - 0.4 * t)
                    w = 0.0035
                    perp = Vector((-nd.y, nd.x, 0)) * w
                    tip = p + nd * nl
                    vs = [tuple(p - perp), tuple(p + perp), tuple(tip + perp * 0.2), tuple(tip - perp * 0.2)]
                    zl = random.uniform(0, 0.05)
                    vs = [(v[0], v[1], v[2] + zl) for v in vs]
                    add(vs, [(0, 1, 2, 3)], [0.6, 0.6, 1.0, 1.0], random.random(), Matrix())
        cols = cols
    me = leaf_mesh(verts, faces, shade, np.array(rnd, np.float32))
    o = lib.link(bpy.data.objects.new("leaves", me))
    m = random_color_material("leafmat", cols, 0.6)
    lib.assign(o, m)
    # twigs
    tw = pbr("twig", srgb("#3b2b1d"), 0.8)
    if twig_pts:
        for i in range(0, len(twig_pts), 12):
            seg = twig_pts[i:i + 12]
            c = bpy.data.curves.new("twig", "CURVE")
            c.dimensions = "3D"
            c.bevel_depth = 0.006
            sp = c.splines.new("POLY")
            sp.points.add(len(seg) - 1)
            for j, pt in enumerate(seg):
                sp.points[j].co = (pt.x, pt.y, -0.01, 1)
                sp.points[j].radius = 1.0 - 0.7 * j / len(seg)
            co = lib.link(bpy.data.objects.new("twig", c))
            co.data.materials.append(tw)
    render_to(path + "_color_a.png")
    normal_override([o])
    bpy.context.scene.render.film_transparent = True
    render_to(path + "_normal_a.png", samples=4)


def build_grass_card_atlas(path, size=1024, seed=3):
    """Side-on grass clump (for crossed-card tufts in the rough)."""
    lib.reset()
    lib.rng(seed)
    cam = ortho_scene(size, 1.0, light=0.9, sun=2.0)
    cam.location = (0, -10, 0.5)
    cam.rotation_euler = (math.radians(90), 0, 0)
    verts, faces, shade, rnd = [], [], [], []
    for i in range(260):
        x = random.gauss(0, 0.16)
        h = random.uniform(0.45, 0.95) * (1 - min(abs(x) * 1.6, 0.6))
        lean = random.gauss(0, 0.25) + x * 0.8
        w = random.uniform(0.006, 0.011)
        seg = 6
        base = len(verts)
        for s in range(seg + 1):
            t = s / seg
            cx = x + lean * t * t * 0.35
            cz = t * h
            ww = w * (1 - t) ** 0.7
            verts += [(cx - ww, random.uniform(-0.05, 0.05) * 0, cz), (cx + ww, 0.0, cz)]
            shade += [0.35 + 0.65 * t] * 2
        for s in range(seg):
            a = base + s * 2
            faces.append((a, a + 1, a + 3, a + 2))
        rnd += [random.random()] * (2 * seg + 2)
    me = leaf_mesh(verts, faces, shade, np.array(rnd, np.float32))
    o = lib.link(bpy.data.objects.new("grass", me))
    o.location.z = -0.5
    cols = [srgb("#4a6a26"), srgb("#5f7f2e"), srgb("#7a8f3a"), srgb("#9a9a52"), srgb("#3c5a20")]
    lib.assign(o, random_color_material("grasscard", cols, 0.7))
    render_to(path + "_color_a.png")


def tile_render(path, builder, size=1024, world=1.0, seed=5, normal=True, sun=2.6):
    """Top-down render of a seamless 1x1 m patch (builder must wrap geometry across edges)."""
    lib.reset()
    lib.rng(seed)
    ortho_scene(size, 1.0, transparent=False, light=world, sun=sun)
    objs = builder()
    render_to(path + "_color.png", samples=48, rgba=False)
    if normal:
        normal_override(objs)
        bpy.context.scene.world.node_tree.nodes["Background"].inputs[1].default_value = 0.0
        for o in bpy.context.scene.objects:
            if o.type == "LIGHT":
                o.data.energy = 0
        render_to(path + "_normal.png", samples=8, rgba=False)


def turf_builder(count, h_range, colors, width=(0.0012, 0.0022), lean=0.35, soil="#3a3020"):
    def build():
        verts, faces, shade, rnd = [], [], [], []
        for i in range(count):
            x, y = random.random(), random.random()
            h = random.uniform(*h_range)
            ang = random.uniform(0, 2 * math.pi)
            d = Vector((math.cos(ang), math.sin(ang), 0))
            ln = random.uniform(0.2, 1.0) * lean
            w = random.uniform(*width)
            perp = Vector((-d.y, d.x, 0)) * w
            seg = 3
            blade = []
            for s in range(seg + 1):
                t = s / seg
                c = Vector((x, y, 0)) + d * (ln * h * t * t * 2.5) + Vector((0, 0, h * t))
                ww = 1 - t * 0.9
                blade += [c - perp * ww, c + perp * ww]
            sh = []
            for s in range(seg + 1):
                sh += [0.45 + 0.55 * (s / seg)] * 2
            r = random.random()
            for ox in (-1, 0, 1):  # wrap copies so the patch tiles
                for oy in (-1, 0, 1):
                    if (ox and not (x < 0.08 or x > 0.92)) or (oy and not (y < 0.08 or y > 0.92)):
                        continue
                    base = len(verts)
                    off = Vector((ox, oy, 0)) - Vector((0.5, 0.5, 0))
                    verts += [tuple(v + off) for v in blade]
                    shade += sh
                    rnd += [r] * len(blade)
                    for s in range(seg):
                        a = base + s * 2
                        faces.append((a, a + 1, a + 3, a + 2))
        me = leaf_mesh(verts, faces, shade, np.array(rnd, np.float32))
        o = lib.link(bpy.data.objects.new("turf", me))
        lib.assign(o, random_color_material("turf", colors, 0.65))
        bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0, 0, 0.0005))
        g = bpy.context.active_object
        lib.assign(g, pbr("soil", srgb(soil), 0.95))
        return [o, g]
    return build


def sand_builder():
    bpy.ops.mesh.primitive_plane_add(size=1.0)
    p = bpy.context.active_object
    m = pbr("sand", srgb("#d9c79c"), 0.95)
    nt = m.node_tree
    b = lib.principled(m)
    tc = node(nt, "ShaderNodeTexCoord", (-1200, 0))
    # periodic coordinates: 4D noise on a torus would be ideal; we wrap via sin/cos of x/y
    sep = node(nt, "ShaderNodeSeparateXYZ", (-1050, 0))
    nt.links.new(tc.outputs["Generated"], sep.inputs[0])

    def torus(axis_out):
        pass
    n1 = node(nt, "ShaderNodeTexNoise", (-800, 200), Scale=120.0, Detail=10.0, Roughness=0.7)
    n2 = node(nt, "ShaderNodeTexVoronoi", (-800, -100), Scale=420.0)
    n3 = node(nt, "ShaderNodeTexNoise", (-800, -400), Scale=9.0, Detail=4.0)
    for n in (n1, n2, n3):
        nt.links.new(tc.outputs["Generated"], n.inputs["Vector"])
    ramp = node(nt, "ShaderNodeValToRGB", (-500, 300))
    ramp.color_ramp.elements[0].color = (*srgb("#b39d6e"), 1)
    ramp.color_ramp.elements[1].color = (*srgb("#d8c9a0"), 1)
    nt.links.new(n1.outputs["Fac"], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], b.inputs["Base Color"])
    add = node(nt, "ShaderNodeMath", (-500, -200), operation="ADD")
    nt.links.new(n2.outputs["Distance"], add.inputs[0])
    nt.links.new(n3.outputs["Fac"], add.inputs[1])
    bump = node(nt, "ShaderNodeBump", (-250, -200), Strength=0.6, Distance=0.002)
    nt.links.new(add.outputs[0], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    lib.assign(p, m)
    # pebbles
    objs = [p]
    pm = random_color_material("pebble", [srgb("#9b8b6e"), srgb("#c4b393"), srgb("#776a55")], 0.8)
    verts, faces, shade, rnd = [], [], [], []
    for i in range(260):
        x, y = random.uniform(-0.48, 0.48), random.uniform(-0.48, 0.48)
        r = random.uniform(0.002, 0.006)
        base = len(verts)
        for k in range(6):
            a = 2 * math.pi * k / 6
            verts.append((x + math.cos(a) * r, y + math.sin(a) * r * 0.8, r * 0.2))
        verts.append((x, y, r * 0.7))
        for k in range(6):
            faces.append((base + k, base + (k + 1) % 6, base + 6))
        shade += [0.8] * 6 + [1.0]
        rnd += [random.random()] * 7
    me = leaf_mesh(verts, faces, shade, np.array(rnd, np.float32))
    o = lib.link(bpy.data.objects.new("pebbles", me))
    lib.assign(o, pm)
    objs.append(o)
    return objs


def fix_tiling(path_base, suffixes=("_color", "_normal")):
    """Cross-fade images that were not generated seamlessly."""
    for s in suffixes:
        p = path_base + s + ".png"
        img = bpy.data.images.load(p)
        arr = lib.image_to_array(img)
        arr = lib.make_tileable(arr, 0.3)
        out = lib.array_to_image(arr, "tiled")
        lib.save_image(out, p)


def bark_texture(name, base, dark, scale=(3.0, 12.0), stretch=6.0, light=None, birch=False):
    """Bake a bark texture onto a 1x1 plane and make it seamless. 1 tile = 1 m around x 1 m up."""
    lib.reset()
    bpy.ops.mesh.primitive_plane_add(size=1.0)
    p = bpy.context.active_object
    m = pbr(name, srgb(base), 0.9)
    nt = m.node_tree
    b = lib.principled(m)
    tc = node(nt, "ShaderNodeTexCoord", (-1500, 0))
    mp = node(nt, "ShaderNodeMapping", (-1300, 0))
    mp.inputs["Scale"].default_value = (scale[0], scale[1] / stretch, 1)
    nt.links.new(tc.outputs["Object"], mp.inputs[0])
    vor = node(nt, "ShaderNodeTexVoronoi", (-1000, 200), Scale=4.0)
    try:
        vor.feature = "DISTANCE_TO_EDGE"
    except Exception:
        pass
    nt.links.new(mp.outputs[0], vor.inputs["Vector"])
    nz = node(nt, "ShaderNodeTexNoise", (-1000, -200), Scale=30.0, Detail=10.0, Roughness=0.65)
    nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
    ramp = node(nt, "ShaderNodeValToRGB", (-700, 200))
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[1].position = 0.12
    ramp.color_ramp.elements[0].color = (*srgb(dark), 1)
    ramp.color_ramp.elements[1].color = (*srgb(base), 1)
    nt.links.new(vor.outputs["Distance"], ramp.inputs[0])
    if birch:
        # white bark with horizontal lenticels and dark patches
        ramp.color_ramp.elements[1].position = 0.04
        mp.inputs["Scale"].default_value = (2.0, 18.0, 1)
    mixn = node(nt, "ShaderNodeMix", (-400, 200))
    mixn.data_type = "RGBA"
    mixn.blend_type = "OVERLAY"
    mixn.inputs[0].default_value = 0.6
    nt.links.new(ramp.outputs[0], mixn.inputs[6])
    nt.links.new(nz.outputs["Color"], mixn.inputs[7])
    nt.links.new(mixn.outputs[2], b.inputs["Base Color"])
    hm = node(nt, "ShaderNodeMath", (-600, -300), operation="MULTIPLY_ADD")
    nt.links.new(vor.outputs["Distance"], hm.inputs[0])
    hm.inputs[1].default_value = 3.0
    nt.links.new(nz.outputs["Fac"], hm.inputs[2])
    bump = node(nt, "ShaderNodeBump", (-300, -300), Strength=1.0, Distance=0.02)
    nt.links.new(hm.outputs[0], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    lib.assign(p, m)
    paths = {}
    for k in ("color", "normal"):
        img = lib.bake(p, k, 1024, samples=4)
        arr = lib.make_tileable(lib.image_to_array(img), 0.3)
        out = lib.array_to_image(arr, f"{name}_{k}_t", data=(k == "normal"))
        paths[k] = lib.save_image(out, os.path.join(T, f"{name}_{k}.{'jpg' if k == 'color' else 'png'}"))
    return paths


def build_textures():
    lib.reset()
    build_leaf_atlas(os.path.join(T, "leaves_oak"), "oak", seed=11)
    build_leaf_atlas(os.path.join(T, "leaves_birch"), "birch", seed=12)
    build_leaf_atlas(os.path.join(T, "leaves_bush"), "bush", seed=13)
    build_leaf_atlas(os.path.join(T, "needles_pine"), "pine", seed=14)
    build_grass_card_atlas(os.path.join(T, "grass_card"))
    # turf tiles: 1 tile = 1 m in the game unless noted in the shader
    tile_render(os.path.join(T, "turf_green"), turf_builder(
        90000, (0.004, 0.008), [srgb("#3e7a2a"), srgb("#4a8a30"), srgb("#57963a"), srgb("#3a6e27")],
        width=(0.0006, 0.0011), lean=0.6, soil="#2f3d1c"), size=1024, seed=21)
    tile_render(os.path.join(T, "turf_fairway"), turf_builder(
        60000, (0.008, 0.018), [srgb("#4a7d2b"), srgb("#5a8d32"), srgb("#68983a"), srgb("#4a742a")],
        width=(0.0009, 0.0016), lean=0.5, soil="#33401f"), size=1024, seed=22)
    tile_render(os.path.join(T, "turf_rough"), turf_builder(
        30000, (0.03, 0.07), [srgb("#3c6522"), srgb("#4d7529"), srgb("#5f7f30"), srgb("#7a8a40"),
                              srgb("#355a1f")], width=(0.0012, 0.0024), lean=0.8, soil="#3a3a20"),
        size=1024, seed=23)
    tile_render(os.path.join(T, "sand"), sand_builder, size=1024, seed=24, world=0.55, sun=1.4)
    fix_tiling(os.path.join(T, "sand"))
    for n in ("turf_green", "turf_fairway", "turf_rough", "sand"):
        for k in ("color", "normal"):
            lib.png_to_jpg(os.path.join(T, f"{n}_{k}.png"), 92 if k == "normal" else 88)
    bark_texture("bark_oak", "#6b5a48", "#2a2118", scale=(9.0, 6.0))
    bark_texture("bark_pine", "#7a4f36", "#33231a", scale=(5.0, 6.0), stretch=3.0)
    bark_texture("bark_birch", "#e6e2d8", "#2b2724", scale=(1.5, 30.0), stretch=10.0, birch=True)
    water_normal()


def water_normal():
    """Seamless water ripple normal map from periodic sine waves (numpy)."""
    lib.rng(31)
    n = 512
    y, x = np.mgrid[0:n, 0:n] / n
    h = np.zeros((n, n), np.float32)
    for i in range(40):
        kx, ky = np.random.randint(-12, 13), np.random.randint(-12, 13)
        if kx == 0 and ky == 0:
            continue
        amp = 1.0 / math.hypot(kx, ky) ** 1.3
        h += amp * np.sin(2 * math.pi * (kx * x + ky * y) + np.random.uniform(0, 6.28))
    gx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * 2.0
    gy = (np.roll(h, -1, 0) - np.roll(h, 1, 0)) * 2.0
    nrm = np.stack([-gx, -gy, np.ones_like(h)], -1)
    nrm /= np.linalg.norm(nrm, axis=-1, keepdims=True)
    img = lib.array_to_image((nrm * 0.5 + 0.5).astype(np.float32), "water_n", data=True)
    lib.save_image(img, os.path.join(T, "water_normal.png"))
    lib.png_to_jpg(os.path.join(T, "water_normal.png"), 92)


# =========================================================================== trees

class Branch:
    def __init__(self, pts, radii):
        self.pts = pts
        self.radii = radii


def grow(start, direction, length, radius, depth, kind, out, leaves, rng_seed=0):
    """Recursive branch growth. Appends Branch objects to `out`, leaf anchor points to `leaves`."""
    segs = max(4, int(length * 6))
    pts, radii = [start.copy()], [radius]
    d = direction.normalized()
    p = start.copy()
    for i in range(1, segs + 1):
        t = i / segs
        # gentle wander + phototropism
        wob = Vector((noise.noise(p * 0.7 + Vector((rng_seed, 0, 0))),
                      noise.noise(p * 0.7 + Vector((0, rng_seed, 0))), 0)) * 0.35
        up = 0.12 if kind != "pine" else 0.0
        if kind == "pine" and depth >= 1:
            up = -0.06  # drooping pine boughs
        d = (d + wob * (1.0 / segs) * 3 + Vector((0, 0, up / segs * 3))).normalized()
        p = p + d * (length / segs)
        pts.append(p.copy())
        radii.append(radius * (1 - t * 0.82))
    out.append(Branch(pts, radii))
    max_depth = {"oak": 3, "birch": 3, "pine": 1, "bush": 2}[kind]
    if depth >= max_depth:
        for q in pts[len(pts) // 3:]:
            leaves.append((q, d))
        return
    if kind == "pine" and depth == 0:
        # whorls of horizontal boughs up the straight trunk
        n = int(length * 1.7)
        for i in range(n):
            t = 0.18 + 0.8 * i / n
            idx = min(len(pts) - 1, int(t * segs))
            q = pts[idx]
            bl = (1 - t) ** 0.9 * length * 0.36 + 0.5
            for k in range(random.randint(3, 5)):
                a = random.uniform(0, 2 * math.pi)
                bd = Vector((math.cos(a), math.sin(a), random.uniform(-0.15, 0.25)))
                grow(q, bd, bl * random.uniform(0.8, 1.1), radii[idx] * 0.35, depth + 1, kind, out, leaves,
                     rng_seed + i * 7 + k)
        leaves.append((pts[-1], d))
        return
    n_children = {"oak": (4, 6), "birch": (5, 8), "bush": (4, 6), "pine": (6, 10)}[kind]
    n = random.randint(*n_children)
    start_t = {"oak": 0.3, "birch": 0.35, "bush": 0.0, "pine": 0.2}[kind] if depth == 0 else 0.25
    for k in range(n):
        t = random.uniform(start_t, 0.95)
        idx = min(len(pts) - 1, max(1, int(t * segs)))
        q = pts[idx]
        a = random.uniform(0, 2 * math.pi)
        side = Vector((math.cos(a), math.sin(a), 0))
        spread = {"oak": 0.95, "birch": 0.45, "bush": 0.9, "pine": 1.0}[kind]
        bd = (d * (1 - spread) + side * spread + Vector((0, 0, 0.35 if kind != "birch" else 0.6))).normalized()
        if kind == "birch" and depth >= 1:
            bd = (bd + Vector((0, 0, -0.6))).normalized()  # hanging twigs
        bl = length * random.uniform(0.55, 0.8) * (1 - t * 0.3)
        grow(q, bd, bl, radii[idx] * 0.62, depth + 1, kind, out, leaves, rng_seed + k * 13 + depth * 101)


def branches_to_mesh(branches, ring=8, tile=1.0):
    """Tube mesh for all branches with cylindrical UVs (u around, v = metres along / tile)."""
    bm = bmesh.new()
    uvl = bm.loops.layers.uv.new("UVMap")
    for bi, br in enumerate(branches):
        if br.radii[0] < 0.012:
            continue  # twigs are hidden inside the foliage
        if bi > 0 and len(br.pts) > 4:  # branches: fewer rings than the trunk
            keep = list(range(0, len(br.pts), 4 if br.radii[0] < 0.25 else 2))
            if keep[-1] != len(br.pts) - 1:
                keep.append(len(br.pts) - 1)
            br = Branch([br.pts[i] for i in keep], [br.radii[i] for i in keep])
        rings = []
        vlen = 0.0
        prev = None
        n = br.pts[1] - br.pts[0]
        ref = Vector((0, 0, 1)) if abs(n.normalized().z) < 0.9 else Vector((1, 0, 0))
        for i, (p, r) in enumerate(zip(br.pts, br.radii)):
            if i < len(br.pts) - 1:
                t = (br.pts[i + 1] - p).normalized()
            if prev is not None:
                vlen += (p - prev).length
            prev = p
            side = t.cross(ref).normalized()
            up = side.cross(t).normalized()
            nseg = ring if bi == 0 else (6 if r > 0.12 else 4)
            if rings and len(rings[-1][0]) != nseg:
                nseg = len(rings[-1][0])
            rr = []
            for k in range(nseg):
                a = 2 * math.pi * k / nseg
                rr.append(bm.verts.new(p + (side * math.cos(a) + up * math.sin(a)) * r))
            rings.append((rr, vlen))
        circ = max(0.05, 2 * math.pi * br.radii[0])
        for (a, va), (b, vb) in zip(rings, rings[1:]):
            m = len(a)
            for k in range(m):
                k2 = (k + 1) % m
                f = bm.faces.new((a[k], a[k2], b[k2], b[k]))
                us = (k / m, (k + 1) / m, (k + 1) / m, k / m)
                vs = (va, va, vb, vb)
                for loop, u, v in zip(f.loops, us, vs):
                    loop[uvl].uv = (u * circ / tile * 1.0, v / tile)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def leaf_cards(leaves, center, size_range, density=1.0, flat=False, crown_scale=(1, 1, 1)):
    """Quads at leaf anchors with normals pointing out from the crown centre (soft volume shading)."""
    verts, faces, uvs, normals = [], [], [], []
    for (p, d) in leaves:
        if random.random() > density:
            continue
        s = random.uniform(*size_range)
        if flat:
            nrm = Vector((random.gauss(0, 0.25), random.gauss(0, 0.25), 1)).normalized()
        else:
            nrm = Vector((random.gauss(0, 1), random.gauss(0, 1), random.gauss(0, 1) + 0.4)).normalized()
        dd = d.copy()
        dd -= nrm * dd.dot(nrm)
        if dd.length < 1e-3:
            dd = nrm.orthogonal()
        dd.normalize()
        side = nrm.cross(dd).normalized()
        c = p + dd * s * 0.35
        quad = [c - side * s / 2 - dd * s / 2, c + side * s / 2 - dd * s / 2,
                c + side * s / 2 + dd * s / 2, c - side * s / 2 + dd * s / 2]
        base = len(verts)
        verts += [tuple(q) for q in quad]
        faces.append((base, base + 1, base + 2, base + 3))
        uvs += [(0, 0), (1, 0), (1, 1), (0, 1)]
        for q in quad:
            rel = Vector(((q.x - center.x) / crown_scale[0], (q.y - center.y) / crown_scale[1],
                          (q.z - center.z) / crown_scale[2]))
            normals.append((rel.normalized() * 0.8 + Vector((0, 0, 0.35))).normalized())
    me = bpy.data.meshes.new("leafcards")
    me.from_pydata(verts, [], faces)
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li in poly.loop_indices:
            uv.data[li].uv = uvs[me.loops[li].vertex_index]
    me.update()
    loop_normals = [normals[me.loops[i].vertex_index] for i in range(len(me.loops))]
    for p in me.polygons:
        p.use_smooth = True
    try:
        me.normals_split_custom_set(loop_normals)
    except Exception as e:
        print("custom normals failed", e)
    return lib.link(bpy.data.objects.new("leaves", me))


def foliage_material(name, atlas):
    col = lib.load_image(os.path.join(T, atlas + "_color_a.png"))
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = lib.principled(m)
    t = node(nt, "ShaderNodeTexImage", (-700, 200), image=col)
    nt.links.new(t.outputs["Color"], b.inputs["Base Color"])
    # alpha through a Round node => glTF alphaMode MASK
    rnd = node(nt, "ShaderNodeMath", (-400, 0), operation="ROUND")
    nt.links.new(t.outputs["Alpha"], rnd.inputs[0])
    nt.links.new(rnd.outputs[0], b.inputs["Alpha"])
    b.inputs["Roughness"].default_value = 0.75
    try:
        m.use_backface_culling = False
    except Exception:
        pass
    return m


def bark_material(name):
    c = lib.load_image(os.path.join(T, name + "_color.jpg"))
    n = lib.load_image(os.path.join(T, name + "_normal.png"), True)
    return lib.baked_material(name, color_img=c, normal_img=n, rough=0.9)


def build_tree(kind, name, seed, height, leaf_size, card_density=1.0):
    lib.reset()
    lib.rng(seed)
    out, leaves = [], []
    trunk_r = {"oak": 0.034, "birch": 0.02, "pine": 0.024, "bush": 0.012}[kind] * height
    lean_amt = 0.02 if kind == "pine" else 0.06
    lean = Vector((random.gauss(0, lean_amt), random.gauss(0, lean_amt), 1))
    trunk_len = height * {"oak": 0.55, "birch": 0.85, "pine": 0.97, "bush": 0.25}[kind]
    if kind == "bush":
        for k in range(5):
            a = random.uniform(0, 2 * math.pi)
            grow(Vector((math.cos(a) * 0.05, math.sin(a) * 0.05, 0)),
                 Vector((math.cos(a) * 0.6, math.sin(a) * 0.6, 1)), height * 0.6, trunk_r, 1, kind, out, leaves,
                 seed + k)
    else:
        grow(Vector((0, 0, -0.15)), lean, trunk_len, trunk_r, 0, kind, out, leaves, seed)
    # root flare for the trunk
    tr = out[0]
    for i in range(min(3, len(tr.radii))):
        tr.radii[i] *= 1.6 - i * 0.2
    bm = branches_to_mesh(out, ring=10 if kind != "bush" else 6)
    wood = lib.mesh_obj(name + "_wood", bm)
    lib.shade_smooth(wood, 80)
    bark = {"oak": "bark_oak", "birch": "bark_birch", "pine": "bark_pine", "bush": "bark_oak"}[kind]
    lib.assign(wood, bark_material(bark))
    pts = [p for p, _ in leaves] or [Vector((0, 0, height))]
    center = sum(pts, Vector()) / len(pts)
    ext = Vector((max(abs(p.x - center.x) for p in pts) + 0.1, max(abs(p.y - center.y) for p in pts) + 0.1,
                  max(abs(p.z - center.z) for p in pts) + 0.1))
    atlas = {"oak": "leaves_oak", "birch": "leaves_birch", "pine": "needles_pine", "bush": "leaves_bush"}[kind]
    cards = leaf_cards(leaves, center, leaf_size, card_density, flat=False, crown_scale=ext)
    cards.name = name + "_leaves"
    lib.assign(cards, foliage_material(atlas + "_mat", atlas))
    tris = sum(len(p.vertices) - 2 for o in (wood, cards) for p in o.data.polygons)
    print(f"[tree] {name}: {len(out)} branches, {len(cards.data.polygons)} cards, {tris} tris")
    lib.preview([wood, cards], name, elev=8, azim=30)
    lib.export_glb([wood, cards], name)


def build_trees():
    build_tree("oak", "tree_oak_a", 101, 11.0, (1.2, 1.9), 0.6)
    build_tree("oak", "tree_oak_b", 202, 9.0, (1.1, 1.7), 0.65)
    build_tree("pine", "tree_pine_a", 303, 16.0, (1.6, 2.4), 0.55)
    build_tree("pine", "tree_pine_b", 404, 12.0, (1.4, 2.1), 0.6)
    build_tree("birch", "tree_birch_a", 505, 10.0, (0.7, 1.1), 0.6)
    build_tree("bush", "bush_a", 606, 1.6, (0.45, 0.7), 1.0)
    build_tree("bush", "bush_b", 707, 1.1, (0.35, 0.55), 1.0)


# =========================================================================== rocks & plants

def build_rock(name, seed, size):
    lib.reset()
    lib.rng(seed)
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=6, radius=1.0)
    hi = bpy.context.active_object
    hi.name = name + "_hi"
    off = Vector((seed * 1.3, seed * 0.7, seed * 0.2))
    sx, sy, sz = random.uniform(0.9, 1.4), random.uniform(0.7, 1.0), random.uniform(0.45, 0.7)
    planes = [Vector((random.gauss(0, 1), random.gauss(0, 1), random.gauss(0, 1))).normalized() for _ in range(7)]
    for v in hi.data.vertices:
        p = v.co.copy()
        d = 1 + 0.35 * noise.fractal(p * 1.2 + off, 0.6, 2.0, 4) + 0.06 * noise.fractal(p * 6 + off, 0.5, 2.0, 4)
        p *= d
        for pl in planes:  # chiselled facets
            k = p.dot(pl) - 0.78
            if k > 0:
                p -= pl * k * 0.85
        v.co = Vector((p.x * sx, p.y * sy, max(p.z * sz, -0.15)))
    lib.shade_smooth(hi, 180)
    lo = hi.copy()
    lo.data = hi.data.copy()
    lib.link(lo)
    lo.name = name
    dec = lo.modifiers.new("dec", "DECIMATE")
    dec.ratio = 0.025
    lib.apply_modifiers(lo)
    lib.shade_smooth(lo, 180)
    lib.smart_uv(lo, 0.01)
    m = pbr("rock_mat", srgb("#77746c"), 0.85)
    nt = m.node_tree
    b = lib.principled(m)
    tc = node(nt, "ShaderNodeTexCoord", (-1200, 0))
    n1 = node(nt, "ShaderNodeTexNoise", (-900, 200), Scale=3.0, Detail=12.0, Roughness=0.65)
    n2 = node(nt, "ShaderNodeTexVoronoi", (-900, -200), Scale=10.0)
    for n in (n1, n2):
        nt.links.new(tc.outputs["Object"], n.inputs["Vector"])
    ramp = node(nt, "ShaderNodeValToRGB", (-600, 200))
    ramp.color_ramp.elements[0].color = (*srgb("#4a4741"), 1)
    ramp.color_ramp.elements[1].color = (*srgb("#a29d92"), 1)
    nt.links.new(n1.outputs["Fac"], ramp.inputs[0])
    # moss on top faces
    geo = node(nt, "ShaderNodeNewGeometry", (-900, 500))
    sepn = node(nt, "ShaderNodeSeparateXYZ", (-700, 500))
    nt.links.new(geo.outputs["Normal"], sepn.inputs[0])
    mr = node(nt, "ShaderNodeMapRange", (-500, 500))
    mr.inputs["From Min"].default_value = 0.8
    mr.inputs["From Max"].default_value = 0.97
    nt.links.new(sepn.outputs["Z"], mr.inputs["Value"])
    mul = node(nt, "ShaderNodeMath", (-350, 500), operation="MULTIPLY")
    nt.links.new(mr.outputs[0], mul.inputs[0])
    nt.links.new(n1.outputs["Fac"], mul.inputs[1])
    mix = node(nt, "ShaderNodeMix", (-200, 300))
    mix.data_type = "RGBA"
    nt.links.new(mul.outputs[0], mix.inputs[0])
    nt.links.new(ramp.outputs[0], mix.inputs[6])
    mix.inputs[7].default_value = (*srgb("#4d5e2a"), 1)
    nt.links.new(mix.outputs[2], b.inputs["Base Color"])
    bump = node(nt, "ShaderNodeBump", (-300, -200), Strength=0.4)
    nt.links.new(n2.outputs["Distance"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    lib.assign(hi, m)
    lib.assign(lo, m)
    # colour from the high-poly material onto the low poly; normal from high to low
    paths = {}
    for k in ("color", "normal"):
        img = lib.bake(lo, k, 1024, high=hi, samples=4, extrusion=0.08)
        paths[k] = lib.save_image(img, os.path.join(T, f"{name}_{k}.{'jpg' if k == 'color' else 'png'}"))
    bpy.data.objects.remove(hi, do_unlink=True)
    lib.assign(lo, lib.baked_material(name, color_img=lib.load_image(paths["color"]),
                                      normal_img=lib.load_image(paths["normal"], True), rough=0.85))
    lo.scale = (size,) * 3
    lib.apply_transform(lo)
    print(f"[rock] {name}: {len(lo.data.polygons)} faces")
    lib.preview([lo], name, elev=20)
    lib.export_glb([lo], name)


def card_clump(name, atlas, count, h_range, w_range, radius, cols=None):
    """Crossed vertical cards (grass tufts, reeds)."""
    verts, faces, uvs = [], [], []
    for i in range(count):
        a = random.uniform(0, math.pi)
        r = random.uniform(0, radius)
        b = random.uniform(0, 2 * math.pi)
        c = Vector((math.cos(b) * r, math.sin(b) * r, 0))
        h, w = random.uniform(*h_range), random.uniform(*w_range)
        d = Vector((math.cos(a), math.sin(a), 0)) * w / 2
        tilt = Vector((random.gauss(0, 0.08), random.gauss(0, 0.08), 0)) * h
        base = len(verts)
        verts += [tuple(c - d), tuple(c + d), tuple(c + d + tilt + Vector((0, 0, h))),
                  tuple(c - d + tilt + Vector((0, 0, h)))]
        faces.append((base, base + 1, base + 2, base + 3))
        uvs += [(0, 0), (1, 0), (1, 1), (0, 1)]
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li in poly.loop_indices:
            uv.data[li].uv = uvs[me.loops[li].vertex_index]
    me.update()
    # up-facing normals so the clump shades like the ground it grows from
    for p in me.polygons:
        p.use_smooth = True
    me.normals_split_custom_set([(0.0, 0.0, 1.0)] * len(me.loops))
    o = lib.link(bpy.data.objects.new(name, me))
    lib.assign(o, foliage_material(name + "_mat", atlas))
    return o


def build_reed_atlas():
    lib.reset()
    lib.rng(41)
    cam = ortho_scene(512, 1.0, light=0.9, sun=2.0)
    cam.location = (0, -10, 0.5)
    cam.rotation_euler = (math.radians(90), 0, 0)
    verts, faces, shade, rnd = [], [], [], []
    for i in range(45):
        x = random.gauss(0, 0.12)
        h = random.uniform(0.7, 0.98)
        lean = random.gauss(0, 0.15)
        w = random.uniform(0.007, 0.012)
        base = len(verts)
        seg = 8
        for s in range(seg + 1):
            t = s / seg
            cx = x + lean * t * t * 0.4
            ww = w * (1 - t) ** 0.5
            verts += [(cx - ww, 0, t * h), (cx + ww, 0, t * h)]
            shade += [0.4 + 0.6 * t] * 2
        for s in range(seg):
            a = base + s * 2
            faces.append((a, a + 1, a + 3, a + 2))
        rnd += [random.random()] * (2 * seg + 2)
    me = leaf_mesh(verts, faces, shade, np.array(rnd, np.float32))
    o = lib.link(bpy.data.objects.new("reeds", me))
    o.location.z = -0.5
    lib.assign(o, random_color_material("reedmat", [srgb("#5c6e2e"), srgb("#7b8a3c"), srgb("#a29a58"),
                                                    srgb("#4a5e26")], 0.7))
    # cattail heads
    for i in range(6):
        x = random.uniform(-0.2, 0.2)
        bpy.ops.mesh.primitive_cylinder_add(radius=0.014, depth=0.09, location=(x, -0.05, 0.38 + random.uniform(0, 0.1)))
        c = bpy.context.active_object
        lib.assign(c, pbr("cattail", srgb("#4a2f1c"), 0.9))
        bpy.ops.mesh.primitive_cylinder_add(radius=0.002, depth=0.4, location=(x, -0.04, 0.2))
        lib.assign(bpy.context.active_object, pbr("stalk", srgb("#6f7a3a"), 0.8))
    render_to(os.path.join(T, "reeds_color_a.png"))


def build_plants():
    build_reed_atlas()
    lib.reset()
    lib.rng(51)
    o = card_clump("grass_tuft", "grass_card", 4, (0.25, 0.4), (0.3, 0.45), 0.08)
    lib.export_glb([o], "grass_tuft")
    lib.reset()
    lib.rng(52)
    o = card_clump("reeds", "reeds", 7, (1.1, 1.6), (0.7, 1.0), 0.35)
    # reeds atlas is named reeds_color_a.png -> card_clump expects <atlas>_color_a.png
    lib.export_glb([o], "reeds")
    lib.preview([o], "reeds")


def build_rocks():
    build_rock("rock_a", 1, 0.8)
    build_rock("rock_b", 2, 1.4)
    build_rock("rock_c", 3, 0.45)


STEPS = {"textures": build_textures, "trees": build_trees, "rocks": build_rocks, "plants": build_plants}

if __name__ == "__main__":
    for s in lib.args() or list(STEPS):
        print("=====", s)
        STEPS[s]()
