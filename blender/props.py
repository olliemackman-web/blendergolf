"""Golf equipment and course furniture.

    blender -b --factory-startup -P blender/props.py -- [asset ...]

With no asset names every prop is built. Output: assets/models/<name>.glb
"""
import math
import os
import random
import sys

import bmesh
import bpy
import numpy as np
from mathutils import Vector, Matrix, kdtree, noise

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402
from lib import pbr, srgb, node  # noqa: E402

BALL_R = 0.02135  # regulation radius (m)


# =========================================================================== helpers

def fib_sphere(n):
    """n roughly even points on the unit sphere."""
    pts = []
    g = math.pi * (3 - math.sqrt(5))
    for i in range(n):
        y = 1 - (i / (n - 1)) * 2
        r = math.sqrt(1 - y * y)
        pts.append(Vector((math.cos(g * i) * r, y, math.sin(g * i) * r)))
    return pts


def lathe(name, profile, segs=48, cap_top=False, cap_bottom=False):
    """Revolve [(radius, z), ...] around Z."""
    bm = bmesh.new()
    rings = []
    for r, z in profile:
        ring = [bm.verts.new((r * math.cos(2 * math.pi * i / segs), r * math.sin(2 * math.pi * i / segs), z))
                for i in range(segs)]
        rings.append(ring)
    for a, b in zip(rings, rings[1:]):
        for i in range(segs):
            j = (i + 1) % segs
            bm.faces.new((a[i], a[j], b[j], b[i]))
    if cap_bottom:
        bm.faces.new(list(reversed(rings[0])))
    if cap_top:
        bm.faces.new(rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return lib.mesh_obj(name, bm)


def tube_uv(obj, segs, rings, v_scale=1.0):
    """Cylindrical UVs for a lathe mesh (u around, v along)."""
    me = obj.data
    uv = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li in poly.loop_indices:
            v = me.vertices[me.loops[li].vertex_index].co
            u = (math.atan2(v.y, v.x) / (2 * math.pi)) % 1.0
            uv.data[li].uv = (u, v.z * v_scale)
    # fix seam wrap
    for poly in me.polygons:
        us = [uv.data[li].uv.x for li in poly.loop_indices]
        if max(us) - min(us) > 0.5:
            for li in poly.loop_indices:
                if uv.data[li].uv.x < 0.5:
                    uv.data[li].uv.x += 1.0


def bevel_mod(obj, width, segments=3, angle=35):
    m = obj.modifiers.new("bevel", "BEVEL")
    m.width = width
    m.segments = segments
    m.limit_method = "ANGLE"
    m.angle_limit = math.radians(angle)
    m.harden_normals = False
    return m


def subsurf(obj, levels=2):
    m = obj.modifiers.new("sub", "SUBSURF")
    m.levels = levels
    m.render_levels = levels
    return m


def box(name, size, loc=(0, 0, 0), bevel=0.0, segs=2, mat=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.scale = size
    lib.apply_transform(o)
    if bevel:
        bevel_mod(o, bevel, segs)
        lib.apply_modifiers(o)
    if mat:
        lib.assign(o, mat)
    return o


def cyl(name, r, h, loc=(0, 0, 0), segs=24, mat=None, rot=None, bevel=0.0):
    bpy.ops.mesh.primitive_cylinder_add(radius=r, depth=h, vertices=segs, location=loc)
    o = bpy.context.active_object
    o.name = name
    if rot:
        o.rotation_euler = rot
    lib.apply_transform(o)
    if bevel:
        bevel_mod(o, bevel, 2)
        lib.apply_modifiers(o)
    if mat:
        lib.assign(o, mat)
    lib.shade_smooth(o, 35)
    return o


def noise_bump_material(name, color, rough, metal=0.0, scale=60.0, strength=0.3, detail=6.0,
                        kind="noise", color2=None, mix_scale=None, coat=0.0):
    """Procedural PBR material (for baking or direct export of constants)."""
    m = pbr(name, color, rough, metal)
    nt = m.node_tree
    b = lib.principled(m)
    if coat and "Coat Weight" in b.inputs:
        b.inputs["Coat Weight"].default_value = coat
        b.inputs["Coat Roughness"].default_value = 0.05
    tc = node(nt, "ShaderNodeTexCoord", (-1200, 0))
    if kind == "noise":
        tx = node(nt, "ShaderNodeTexNoise", (-900, -200), Scale=scale, Detail=detail)
    elif kind == "voronoi":
        tx = node(nt, "ShaderNodeTexVoronoi", (-900, -200), Scale=scale)
    else:
        tx = node(nt, "ShaderNodeTexWave", (-900, -200), Scale=scale)
    nt.links.new(tc.outputs["Object"], tx.inputs["Vector"])
    bump = node(nt, "ShaderNodeBump", (-400, -300), Strength=strength)
    out = tx.outputs["Distance"] if kind == "voronoi" else tx.outputs[0 if kind != "noise" else "Fac"]
    nt.links.new(out, bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    if color2:
        n2 = node(nt, "ShaderNodeTexNoise", (-900, 300), Scale=mix_scale or scale / 6, Detail=4.0)
        nt.links.new(tc.outputs["Object"], n2.inputs["Vector"])
        mix = node(nt, "ShaderNodeMix", (-400, 300))
        mix.data_type = "RGBA"
        nt.links.new(n2.outputs["Fac"], mix.inputs[0])
        mix.inputs[6].default_value = (*color, 1)
        mix.inputs[7].default_value = (*color2, 1)
        nt.links.new(mix.outputs[2], b.inputs["Base Color"])
    return m


# =========================================================================== ball

def build_ball():
    """Low-poly sphere with a normal map baked from a 160k-vertex dimpled sphere."""
    centers = fib_sphere(336)  # regulation-ish dimple count
    kd = kdtree.KDTree(len(centers))
    for i, c in enumerate(centers):
        kd.insert(c, i)
    kd.balance()
    dimple_r = 0.088  # angular radius (rad)
    depth = 0.016

    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=7, radius=1.0)
    hi = bpy.context.active_object
    hi.name = "ball_high"
    for v in hi.data.vertices:
        n = v.co.normalized()
        co, _, _ = kd.find(n)
        ang = n.angle(co)
        d = 0.0
        if ang < dimple_r:
            t = ang / dimple_r
            d = depth * (1 - t * t) ** 1.2
        v.co = n * (1 - d)
    lib.shade_smooth(hi, 180)

    bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32, radius=1.0)
    lo = bpy.context.active_object
    lo.name = "GolfBall"
    lib.shade_smooth(lo, 180)
    mat = pbr("ball_bake", srgb("#f4f3ee"), 0.3)
    lib.assign(lo, mat)
    lib.assign(hi, mat)
    nrm = lib.bake(lo, "normal", 1024, high=hi, samples=4, extrusion=0.03)
    p = os.path.join(lib.TEXTURES, "ball_normal.png")
    lib.save_image(nrm, p)
    bpy.data.objects.remove(hi, do_unlink=True)

    final = lib.baked_material("GolfBall", normal_img=lib.load_image(p, True), rough=0.28)
    b = lib.principled(final)
    b.inputs["Base Color"].default_value = (*srgb("#f6f5f0"), 1)
    if "Coat Weight" in b.inputs:
        b.inputs["Coat Weight"].default_value = 0.6
        b.inputs["Coat Roughness"].default_value = 0.08
    lib.assign(lo, final)
    lo.scale = (BALL_R,) * 3
    lib.apply_transform(lo)
    lib.preview([lo], "ball", elev=25)
    lib.export_glb([lo], "golf_ball")


# =========================================================================== clubs

def shaft_and_grip(length, tip_r=0.0045, butt_r=0.0075, graphite=False):
    """Shaft from z=0 (hosel) to z=length plus a grip on the top 27cm."""
    steel = pbr("steel_chrome", (0.9, 0.9, 0.9), 0.12, 1.0)
    carbon = pbr("shaft_graphite", srgb("#1a1c20"), 0.25, 0.3, coat_weight=0.8)
    rubber = noise_bump_material("grip_rubber", srgb("#16171a"), 0.75, scale=400, strength=0.6,
                                 kind="voronoi")
    grip_len = 0.27
    prof = []
    n = 24
    for i in range(n + 1):
        t = i / n
        z = t * (length - grip_len + 0.01)
        r = tip_r + (butt_r - tip_r) * t
        if not graphite:  # step-down ridges on steel shafts
            r += 0.00035 * (math.sin(t * 40) > 0.9)
        prof.append((r, z))
    shaft = lathe("shaft", prof, 20, cap_bottom=True)
    lib.assign(shaft, carbon if graphite else steel)
    lib.shade_smooth(shaft, 60)
    g0 = length - grip_len
    gp = [(butt_r + 0.0008, g0), (butt_r + 0.0035, g0 + 0.02)]
    for i in range(1, 11):
        t = i / 10
        gp.append((butt_r + 0.0035 + 0.0035 * t, g0 + 0.02 + t * (grip_len - 0.035)))
    gp += [(butt_r + 0.0075, length - 0.004), (butt_r + 0.0065, length), (0.0, length + 0.0005)]
    grip = lathe("grip", gp, 28, cap_bottom=True)
    lib.assign(grip, rubber)
    lib.shade_smooth(grip, 50)
    tube_uv(grip, 28, len(gp), 8)
    return shaft, grip


def driver_head():
    """Sculpted from a subdivided cube: flat face, domed crown, flat sole."""
    bpy.ops.mesh.primitive_cube_add(size=2)
    o = bpy.context.active_object
    o.name = "driver_head"
    subsurf(o, 3)
    lib.apply_modifiers(o)
    cast = o.modifiers.new("cast", "CAST")
    cast.factor = 1.0
    lib.apply_modifiers(o)
    W, D, H = 0.118, 0.112, 0.062  # toe-heel, face-back, height
    for v in o.data.vertices:
        x, y, z = v.co.normalized()
        # pear shape: wider at back, narrower at heel
        back = (y + 1) / 2  # 0 at face, 1 at back
        x *= W / 2 * (0.82 + 0.2 * back - 0.05 * max(0.0, -x))
        yy = y * D / 2
        if y < -0.55:  # flat-ish face with gentle bulge
            yy = -D / 2 * (0.55 + 0.45 * (1 - (1 - (-y - 0.55) / 0.45) ** 2) * 0.93)
        zz = z * H / 2 * (1.0 - 0.25 * back)
        if z < -0.3:  # flat sole
            zz = -H / 2 * (0.3 + (abs(z) - 0.3) * 0.35) * (1.0 - 0.25 * back)
        zz += 0.012 * back * (z > 0) * z  # taller crown towards the middle
        v.co = Vector((x, yy, zz + H / 2))
    lib.shade_smooth(o, 180)
    return o


def build_driver():
    crown = pbr("driver_crown", srgb("#0d0f13"), 0.18, 0.2, coat_weight=1.0)
    face = noise_bump_material("driver_face", srgb("#8b8e93"), 0.35, 1.0, scale=900, strength=0.15)
    sole = pbr("driver_sole", srgb("#6f7378"), 0.3, 1.0)
    accent = pbr("driver_accent", srgb("#d62b1e"), 0.35, 0.1)
    head = driver_head()
    me = head.data
    me.materials.append(crown)
    me.materials.append(face)
    me.materials.append(sole)
    me.materials.append(accent)
    ys = [v.co.y for v in me.vertices]
    face_y = min(ys)
    for p in me.polygons:
        c, n = p.center, p.normal
        if c.y < face_y + 0.006 and n.y < -0.5 and 0.008 < c.z < 0.056:
            p.material_index = 1
        elif c.z < 0.012:
            p.material_index = 3 if (abs(c.x) < 0.01 and c.y > 0.01) else 2
        else:
            p.material_index = 0
    # hosel sits on the heel/front/top of the head; the shaft leans toward the heel (lie ~58 deg)
    heel = max(me.vertices, key=lambda v: -v.co.x * 1.0 - v.co.y * 0.6 + v.co.z * 0.5).co.copy()
    base = Vector((heel.x + 0.006, heel.y + 0.006, heel.z - 0.012))
    lie = math.radians(90 - 58)
    axis = Vector((-math.sin(lie), 0, math.cos(lie)))
    hosel = lathe("hosel", [(0.0085, 0.0), (0.0078, 0.03), (0.0062, 0.06)], 20, cap_top=True)
    lib.assign(hosel, sole)
    lib.shade_smooth(hosel, 50)
    shaft, grip = shaft_and_grip(1.10, graphite=True)
    for o in (hosel, shaft, grip):
        o.rotation_euler = (0, -lie, 0)
        o.location = base + (axis * 0.05 if o is not hosel else Vector())
        lib.apply_transform(o)
    obj = lib.join([head, hosel, shaft, grip], "Driver")
    lib.preview([obj], "driver", elev=15, azim=-30)
    lib.preview([obj], "driver_head", elev=30, azim=-20, bounds=((-0.08, -0.07, 0), (0.07, 0.07, 0.08)))
    lib.export_glb([obj], "club_driver")


def iron_outline():
    """Blade outline in the face plane (x = toe/heel, z = height) metres."""
    pts = [(-0.032, 0.0), (0.040, 0.0), (0.046, 0.004), (0.048, 0.016), (0.046, 0.034),
           (0.040, 0.047), (0.030, 0.052), (0.0, 0.046), (-0.030, 0.034), (-0.036, 0.026),
           (-0.040, 0.012), (-0.038, 0.002)]
    return pts


def build_iron():
    chrome = pbr("iron_chrome", (0.92, 0.92, 0.93), 0.14, 1.0)
    satin = noise_bump_material("iron_face", (0.72, 0.73, 0.75), 0.42, 1.0, scale=1400, strength=0.1)
    bm = bmesh.new()
    verts = [bm.verts.new((x, 0.0, z)) for x, z in iron_outline()]
    f = bm.faces.new(verts)
    ret = bmesh.ops.extrude_face_region(bm, geom=[f])
    ev = [e for e in ret["geom"] if isinstance(e, bmesh.types.BMVert)]
    for v in ev:
        # thicker at the sole (cavity back look)
        v.co.y += 0.006 + 0.016 * max(0.0, 1 - v.co.z / 0.03)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    head = lib.mesh_obj("iron_head", bm)
    bevel_mod(head, 0.0018, 3, 30)
    lib.apply_modifiers(head)
    lib.shade_smooth(head, 35)
    head.data.materials.append(chrome)
    head.data.materials.append(satin)
    for p in head.data.polygons:
        p.material_index = 1 if p.normal.y < -0.9 else 0
    # score lines in the face plane (face normal is -Y), then loft the whole blade 30 deg
    groove_mat = pbr("iron_groove", (0.15, 0.15, 0.16), 0.5, 1.0)
    grooves = [box(f"groove{i}", (0.05, 0.0008, 0.0009), (0.006, -0.0002, 0.008 + i * 0.0045), mat=groove_mat)
               for i in range(9)]
    head = lib.join([head] + grooves, "iron_head")
    head.rotation_euler = (math.radians(-30), 0, 0)
    lib.apply_transform(head)
    hosel = lathe("iron_hosel", [(0.0072, 0.0), (0.0068, 0.03), (0.0058, 0.065), (0.005, 0.072)], 20,
                  cap_top=True)
    lib.assign(hosel, chrome)
    lib.shade_smooth(hosel, 50)
    lie = math.radians(90 - 62)
    hosel.rotation_euler = (0, -lie, 0)
    hosel.location = (-0.040, 0.004, 0.012)
    lib.apply_transform(hosel)
    shaft, grip = shaft_and_grip(0.90, graphite=False)
    for o in (shaft, grip):
        o.rotation_euler = (0, -lie, 0)
        o.location = (-0.040 - math.sin(lie) * 0.07, 0.004, 0.012 + math.cos(lie) * 0.07)
        lib.apply_transform(o)
    obj = lib.join([head, hosel, shaft, grip], "Iron")
    lib.preview([obj], "iron", elev=10, azim=-25)
    lib.preview([obj], "iron_head", elev=12, azim=-20, bounds=((-0.06, -0.04, 0), (0.06, 0.04, 0.07)))
    lib.export_glb([obj], "club_iron")


def build_putter():
    milled = noise_bump_material("putter_steel", (0.78, 0.79, 0.8), 0.32, 1.0, scale=2500, strength=0.08)
    black = pbr("putter_black", srgb("#121316"), 0.45, 0.6)
    white = pbr("putter_line", (0.95, 0.95, 0.95), 0.4)
    body = box("putter_body", (0.105, 0.024, 0.021), (0, 0.004, 0.0105), bevel=0.0025, segs=3)
    flange = box("putter_flange", (0.09, 0.03, 0.006), (0, 0.025, 0.003), bevel=0.002, segs=3)
    cavity = box("putter_cavity", (0.075, 0.016, 0.012), (0, 0.012, 0.015), bevel=0.0015, segs=2)
    for o in (body, flange):
        lib.assign(o, milled)
    lib.assign(cavity, black)
    sight = box("putter_sight", (0.002, 0.026, 0.0004), (0, 0.025, 0.0062), mat=white)
    # plumber's neck
    neck = box("putter_neck", (0.007, 0.007, 0.02), (-0.03, 0.0, 0.031), bevel=0.0015, segs=2, mat=milled)
    neck2 = box("putter_neck2", (0.014, 0.007, 0.007), (-0.034, 0.0, 0.041), bevel=0.0015, segs=2, mat=milled)
    lie = math.radians(90 - 71)
    shaft, grip = shaft_and_grip(0.86, tip_r=0.0048, butt_r=0.0085, graphite=False)
    for o in (shaft, grip):
        o.rotation_euler = (math.radians(-3), -lie, 0)
        o.location = (-0.040, 0.0, 0.043)
        lib.apply_transform(o)
    obj = lib.join([body, flange, cavity, sight, neck, neck2, shaft, grip], "Putter")
    lib.preview([obj], "putter", elev=25, azim=-25)
    lib.preview([obj], "putter_head", elev=35, azim=-30, bounds=((-0.06, -0.03, 0), (0.06, 0.05, 0.06)))
    lib.export_glb([obj], "club_putter")


# =========================================================================== hole furniture

def build_flagstick():
    """Pole 2.3m + separate 'Flag' cloth mesh (the game waves it in a vertex shader)."""
    pole_mat = pbr("flag_pole", srgb("#f2c230"), 0.25, 0.0, coat_weight=0.7)
    stripe = pbr("flag_pole_stripe", srgb("#f6f6f2"), 0.3)
    ferrule = pbr("ferrule", (0.85, 0.85, 0.86), 0.2, 1.0)
    H = 2.3
    pole = cyl("pole", 0.0075, H - 0.06, (0, 0, (H - 0.06) / 2 + 0.06), 20, pole_mat)
    me = pole.data
    me.materials.append(stripe)
    # white bands
    bands = []
    for i in range(5):
        z0 = 0.35 + i * 0.36
        b = cyl(f"band{i}", 0.0077, 0.12, (0, 0, z0), 20, stripe)
        bands.append(b)
    tip = cyl("ferrule", 0.0055, 0.06, (0, 0, 0.03), 16, ferrule)
    cap = lathe("cap", [(0.0078, H), (0.009, H + 0.006), (0.006, H + 0.014), (0.0, H + 0.016)], 20)
    lib.assign(cap, ferrule)
    lib.shade_smooth(cap, 60)
    stick = lib.join([pole, tip, cap] + bands, "Pole")

    # cloth flag: 0.5 x 0.36 m, subdivided, attached along the pole
    fw, fh, nx, ny = 0.52, 0.36, 26, 18
    bm = bmesh.new()
    grid = []
    for j in range(ny + 1):
        row = []
        for i in range(nx + 1):
            u, v = i / nx, j / ny
            x = 0.008 + u * fw
            y = 0.012 * math.sin(u * 5.5) * u
            z = H - 0.02 - fh + v * fh - 0.02 * u * u
            row.append(bm.verts.new((x, y, z)))
        grid.append(row)
    uvl = bm.loops.layers.uv.new("UVMap")
    for j in range(ny):
        for i in range(nx):
            f = bm.faces.new((grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i]))
            for loop, (a, b) in zip(f.loops, ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))):
                loop[uvl].uv = (a / nx, b / ny)
    flag = lib.mesh_obj("Flag", bm)
    lib.shade_smooth(flag, 180)
    # red flag with woven fabric normal, baked
    fab = noise_bump_material("flag_fabric", srgb("#c8161d"), 0.85, scale=0.0, strength=0.25, kind="wave")
    nt = fab.node_tree
    wave = next(n for n in nt.nodes if n.type == "TEX_WAVE")
    uvn = node(nt, "ShaderNodeUVMap", (-1200, -300))
    mapn = node(nt, "ShaderNodeMapping", (-1050, -300))
    mapn.inputs["Scale"].default_value = (140, 100, 1)
    nt.links.new(uvn.outputs[0], mapn.inputs[0])
    nt.links.new(mapn.outputs[0], wave.inputs["Vector"])
    wave.inputs["Scale"].default_value = 1.0
    wave.inputs["Distortion"].default_value = 0.0
    lib.assign(flag, fab)
    nrm = lib.bake(flag, "normal", 512, samples=4)
    p = os.path.join(lib.TEXTURES, "flag_normal.png")
    lib.save_image(nrm, p)
    fm = lib.baked_material("flag_cloth", normal_img=lib.load_image(p, True), rough=0.88, normal_strength=0.6)
    lib.principled(fm).inputs["Base Color"].default_value = (*srgb("#c8161d"), 1)
    lib.assign(flag, fm)
    lib.preview([stick, flag], "flagstick", elev=8, azim=20)
    lib.export_glb([stick, flag], "flagstick")


def build_cup():
    """Hole liner: open-top white cylinder seen from inside, top 2.5cm below the surface."""
    liner = noise_bump_material("cup_liner", srgb("#e9e8e2"), 0.5, scale=300, strength=0.05)
    soil = noise_bump_material("cup_soil", srgb("#3b2a1c"), 0.95, scale=120, strength=0.6,
                               color2=srgb("#5a4330"), mix_scale=40)
    R = 0.054
    # soil wall from surface to liner top, liner inside
    soil_wall = lathe("soil", [(R + 0.002, -0.026), (R + 0.002, 0.0)], 40)
    lib.assign(soil_wall, soil)
    wall = lathe("liner", [(0.0, -0.105), (R - 0.004, -0.105), (R, -0.1), (R, -0.025), (R + 0.003, -0.024)], 40)
    lib.assign(wall, liner)
    for o in (soil_wall, wall):
        # inside faces
        for p in o.data.polygons:
            p.flip()
        lib.shade_smooth(o, 50)
    obj = lib.join([soil_wall, wall], "Cup")
    lib.export_glb([obj], "cup")


def build_tee_marker():
    """Polished half-sphere marker on a ground spike (tinted per tee in game)."""
    plastic = pbr("tee_marker", srgb("#e8e8e8"), 0.25, 0.0, coat_weight=0.8)
    body = lathe("marker", [(0.0, 0.0), (0.075, 0.0), (0.08, 0.01), (0.078, 0.04), (0.066, 0.075),
                            (0.045, 0.1), (0.02, 0.115), (0.0, 0.118)], 40)
    lib.assign(body, plastic)
    lib.shade_smooth(body, 60)
    ring = lathe("marker_ring", [(0.081, 0.012), (0.083, 0.02), (0.081, 0.028)], 40)
    lib.assign(ring, pbr("tee_marker_ring", srgb("#1c1d20"), 0.35))
    lib.shade_smooth(ring, 60)
    obj = lib.join([body, ring], "TeeMarker")
    lib.preview([obj], "tee_marker")
    lib.export_glb([obj], "tee_marker")


def build_tee_peg():
    wood = noise_bump_material("tee_wood", srgb("#e4d3a7"), 0.6, scale=80, strength=0.1, kind="wave")
    peg = lathe("TeePeg", [(0.0, 0.0), (0.0015, 0.006), (0.0022, 0.04), (0.0025, 0.046),
                           (0.0065, 0.052), (0.0068, 0.0535), (0.0055, 0.0535), (0.0, 0.051)], 24)
    lib.assign(peg, wood)
    lib.shade_smooth(peg, 50)
    for v in peg.data.vertices:
        v.co.z -= 0.054  # top of tee at origin
    lib.export_glb([peg], "tee_peg")


# =========================================================================== course furniture

def wood_material(name="wood_slat", color="#7a5232", color2="#5c3b22"):
    m = pbr(name, srgb(color), 0.65)
    nt = m.node_tree
    b = lib.principled(m)
    tc = node(nt, "ShaderNodeTexCoord", (-1400, 0))
    mp = node(nt, "ShaderNodeMapping", (-1200, 0))
    mp.inputs["Scale"].default_value = (1.0, 12.0, 12.0)
    nt.links.new(tc.outputs["Object"], mp.inputs[0])
    w = node(nt, "ShaderNodeTexWave", (-1000, 0), Scale=6.0, Distortion=6.0, Detail=4.0)
    w.wave_type = "RINGS"
    nt.links.new(mp.outputs[0], w.inputs[0])
    n = node(nt, "ShaderNodeTexNoise", (-1000, -300), Scale=40.0, Detail=8.0)
    nt.links.new(mp.outputs[0], n.inputs[0])
    mix = node(nt, "ShaderNodeMix", (-600, 200))
    mix.data_type = "RGBA"
    nt.links.new(w.outputs["Fac"], mix.inputs[0])
    mix.inputs[6].default_value = (*srgb(color), 1)
    mix.inputs[7].default_value = (*srgb(color2), 1)
    nt.links.new(mix.outputs[2], b.inputs["Base Color"])
    bump = node(nt, "ShaderNodeBump", (-400, -300), Strength=0.25)
    nt.links.new(n.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return m


def build_bench():
    metal = pbr("bench_iron", srgb("#1d2420"), 0.45, 0.85)
    wood = wood_material()
    parts = []
    L = 1.6
    for i in range(4):  # seat slats
        parts.append(box(f"seat{i}", (L, 0.085, 0.032), (0, -0.2 + i * 0.1, 0.45), bevel=0.006, mat=wood))
    for i in range(3):  # back slats
        s = box(f"back{i}", (L, 0.085, 0.028), (0, 0.0, 0.0), bevel=0.006, mat=wood)
        s.rotation_euler = (math.radians(-75), 0, 0)
        s.location = (0, 0.2 + i * 0.022, 0.56 + i * 0.1)
        lib.apply_transform(s)
        parts.append(s)
    for x in (-0.68, 0.68):  # cast iron frames
        parts.append(box("legf", (0.05, 0.05, 0.45), (x, -0.22, 0.225), bevel=0.008, mat=metal))
        parts.append(box("legb", (0.05, 0.05, 0.86), (x, 0.24, 0.43), bevel=0.008, mat=metal))
        parts.append(box("rail", (0.05, 0.5, 0.04), (x, 0.0, 0.42), bevel=0.008, mat=metal))
        arm = box("arm", (0.06, 0.5, 0.035), (x, 0.0, 0.66), bevel=0.01, mat=metal)
        parts.append(arm)
        parts.append(box("armpost", (0.04, 0.04, 0.22), (x, -0.22, 0.55), bevel=0.006, mat=metal))
    for o in parts:
        lib.shade_smooth(o, 35)
    obj = lib.join(parts, "Bench")
    for o in [obj]:
        lib.smart_uv(o)
    lib.bake_and_save(obj, "bench", 1024, maps=("color", "rough", "normal"), metal=0.0)
    lib.preview([obj], "bench")
    lib.export_glb([obj], "bench")


def build_ball_washer():
    green = pbr("washer_green", srgb("#1f4d2e"), 0.35, 0.2, coat_weight=0.5)
    metal = pbr("washer_metal", (0.6, 0.6, 0.62), 0.3, 1.0)
    post = cyl("post", 0.035, 1.0, (0, 0, 0.5), 24, green)
    housing = box("housing", (0.12, 0.17, 0.2), (0, 0, 1.08), bevel=0.03, segs=4, mat=green)
    lid = box("lid", (0.13, 0.18, 0.02), (0, 0, 1.19), bevel=0.008, segs=2, mat=metal)
    handle = cyl("handle", 0.007, 0.22, (0, 0, 1.31), 12, metal)
    knob = cyl("knob", 0.016, 0.04, (0, 0, 1.43), 16, pbr("knob", srgb("#151515"), 0.5))
    towel = box("towel", (0.02, 0.14, 0.32), (0.075, 0, 0.85), bevel=0.008, segs=3,
                mat=noise_bump_material("towel", srgb("#efeee7"), 0.95, scale=300, strength=0.5))
    base = cyl("base", 0.11, 0.03, (0, 0, 0.015), 24, metal, bevel=0.006)
    obj = lib.join([post, housing, lid, handle, knob, towel, base], "BallWasher")
    lib.smart_uv(obj)
    lib.bake_and_save(obj, "ball_washer", 512)
    lib.preview([obj], "ball_washer")
    lib.export_glb([obj], "ball_washer")


def build_yardage_post():
    """Painted wooden post; JS paints the number on the plate via a canvas texture."""
    wood = wood_material("post_wood", "#ece9df", "#d9d4c6")
    post = box("post", (0.11, 0.11, 0.9), (0, 0, 0.45), bevel=0.012, segs=2, mat=wood)
    cap = box("cap", (0.13, 0.13, 0.05), (0, 0, 0.92), bevel=0.012, segs=3,
              mat=pbr("post_cap", srgb("#2a5d33"), 0.5))
    lib.smart_uv(post)
    obj = lib.join([post, cap], "YardagePost")
    lib.smart_uv(obj)
    lib.bake_and_save(obj, "yardage_post", 512)
    lib.export_glb([obj], "yardage_post")


def build_bin():
    green = pbr("bin_green", srgb("#22422c"), 0.55, 0.6)
    slat_wood = wood_material("bin_wood", "#6e4a2c", "#4e331d")
    parts = []
    n = 16
    for i in range(n):
        a = 2 * math.pi * i / n
        s = box(f"slat{i}", (0.07, 0.025, 0.78), (0, 0, 0.42), bevel=0.006, mat=slat_wood)
        s.rotation_euler = (0, 0, a)
        s.location = (math.cos(a) * 0.26, math.sin(a) * 0.26, 0.42)
        s.rotation_euler = (0, 0, a + math.pi / 2)
        lib.apply_transform(s)
        parts.append(s)
    for z in (0.12, 0.72):
        r = lathe("hoop", [(0.285, z), (0.29, z + 0.03), (0.285, z + 0.06)], 40)
        lib.assign(r, green)
        lib.shade_smooth(r, 60)
        parts.append(r)
    liner = lathe("liner", [(0.0, 0.05), (0.24, 0.05), (0.245, 0.8)], 32)
    lib.assign(liner, pbr("bin_liner", srgb("#111111"), 0.6))
    parts.append(liner)
    obj = lib.join(parts, "Bin")
    lib.smart_uv(obj)
    lib.bake_and_save(obj, "bin", 512)
    lib.export_glb([obj], "bin")


def build_rake():
    handle_mat = pbr("rake_handle", srgb("#e2e2de"), 0.4)
    head_mat = pbr("rake_head", srgb("#1e5e33"), 0.45)
    handle = cyl("handle", 0.014, 1.7, (0, 0, 0), 16, handle_mat, rot=(math.radians(90), 0, 0))
    handle.location = (0, 0.85, 0.02)
    lib.apply_transform(handle)
    head = box("head", (0.55, 0.035, 0.03), (0, -0.02, 0.03), bevel=0.006, mat=head_mat)
    tines = [box(f"t{i}", (0.008, 0.008, 0.035), (-0.26 + i * 0.026, -0.03, 0.005), mat=head_mat)
             for i in range(21)]
    obj = lib.join([handle, head] + tines, "Rake")
    lib.export_glb([obj], "rake")


def build_golf_bag():
    nylon = noise_bump_material("bag_nylon", srgb("#14213d"), 0.6, scale=900, strength=0.2,
                                kind="wave")
    trim = pbr("bag_trim", srgb("#e7e5dc"), 0.5)
    red = pbr("bag_red", srgb("#b3121b"), 0.5)
    leg_mat = pbr("bag_legs", srgb("#1b1b1b"), 0.35, 0.6)
    body = lathe("bag", [(0.0, 0.0), (0.105, 0.0), (0.115, 0.03), (0.12, 0.2), (0.125, 0.7),
                         (0.13, 0.82), (0.13, 0.86), (0.0, 0.86)], 32)
    lib.assign(body, nylon)
    lib.shade_smooth(body, 50)
    top = lathe("rim", [(0.13, 0.85), (0.14, 0.87), (0.135, 0.9), (0.12, 0.9)], 32)
    lib.assign(top, trim)
    lib.shade_smooth(top, 50)
    pocket = box("pocket", (0.16, 0.06, 0.42), (0, -0.12, 0.35), bevel=0.03, segs=4, mat=red)
    lib.shade_smooth(pocket, 40)
    strap = box("strap", (0.06, 0.02, 0.55), (0.0, 0.135, 0.5), bevel=0.008, segs=2, mat=trim)
    legs = []
    for sx in (-1, 1):
        l = cyl("leg", 0.007, 0.78, (0, 0, 0), 10, leg_mat)
        l.rotation_euler = (math.radians(-22), math.radians(10 * sx), 0)
        l.location = (0.05 * sx, 0.28, 0.4)
        lib.apply_transform(l)
        legs.append(l)
    # club heads + grips sticking out
    grips = []
    rubber = pbr("bag_grip", srgb("#191a1d"), 0.75)
    for i in range(9):
        a = 2 * math.pi * i / 9
        g = cyl(f"g{i}", 0.012, 0.28, (math.cos(a) * 0.07, math.sin(a) * 0.07, 0.98 + 0.04 * (i % 3)), 12,
                rubber)
        grips.append(g)
    hc = pbr("headcover", srgb("#e0dccf"), 0.9)
    for i, (x, y) in enumerate(((0.04, 0.03), (-0.05, 0.02), (0.0, -0.05))):
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.065, location=(x, y, 1.12 + i * 0.03))
        c = bpy.context.active_object
        c.scale = (1, 1.2, 0.9)
        lib.apply_transform(c)
        lib.assign(c, hc if i else red)
        lib.shade_smooth(c, 180)
        grips.append(c)
    obj = lib.join([body, top, pocket, strap] + legs + grips, "GolfBag")
    obj.rotation_euler = (math.radians(-14), 0, 0)
    lib.apply_transform(obj)
    lib.set_origin_bottom(obj)
    lib.smart_uv(obj)
    lib.bake_and_save(obj, "golf_bag", 1024)
    lib.preview([obj], "golf_bag")
    lib.export_glb([obj], "golf_bag")


def build_cart():
    """Two-seat golf cart, ~2.4 m long. Front points -Y."""
    body_mat = pbr("cart_body", srgb("#f1efe8"), 0.22, 0.1, coat_weight=1.0)
    seat = noise_bump_material("cart_seat", srgb("#4a3424"), 0.55, scale=300, strength=0.2)
    dark = pbr("cart_dark", srgb("#141518"), 0.55)
    chrome = pbr("cart_chrome", (0.9, 0.9, 0.9), 0.15, 1.0)
    glass = pbr("cart_glass", (0.8, 0.9, 0.9), 0.05, 0.0, alpha=0.3)
    roofm = pbr("cart_roof", srgb("#1e3d2a"), 0.5, 0.1, coat_weight=0.4)
    tyre = noise_bump_material("tyre", srgb("#111214"), 0.85, scale=200, strength=0.4)
    p = []
    p.append(box("chassis", (1.15, 2.3, 0.18), (0, 0, 0.32), bevel=0.04, segs=3, mat=dark))
    p.append(box("floor", (1.1, 1.0, 0.06), (0, -0.25, 0.43), bevel=0.02, mat=dark))
    nose = box("nose", (1.18, 0.55, 0.45), (0, -0.92, 0.55), bevel=0.14, segs=5, mat=body_mat)
    p.append(nose)
    p.append(box("rear", (1.18, 0.75, 0.42), (0, 0.78, 0.6), bevel=0.1, segs=4, mat=body_mat))
    p.append(box("bagwell", (0.9, 0.45, 0.4), (0, 1.02, 0.95), bevel=0.05, segs=3, mat=dark))
    p.append(box("seatbase", (1.05, 0.55, 0.3), (0, 0.25, 0.65), bevel=0.04, segs=3, mat=body_mat))
    p.append(box("cushion", (1.0, 0.5, 0.12), (0, 0.24, 0.85), bevel=0.05, segs=4, mat=seat))
    back = box("backrest", (1.0, 0.1, 0.42), (0, 0.5, 1.12), bevel=0.04, segs=4, mat=seat)
    back.rotation_euler = (math.radians(-12), 0, 0)
    lib.apply_transform(back)
    p.append(back)
    for x in (-0.55, 0.55):
        for y in (-0.88, 0.85):
            post = cyl("strut", 0.02, 1.25, (x * 0.92, y * 0.85 if y < 0 else 0.58, 1.45), 12, chrome)
            p.append(post)
    p.append(box("roof", (1.25, 2.0, 0.06), (0, -0.12, 2.08), bevel=0.03, segs=3, mat=roofm))
    ws = box("windshield", (1.05, 0.012, 0.6), (0, -0.74, 1.6), bevel=0.01, mat=glass)
    ws.rotation_euler = (math.radians(-8), 0, 0)
    lib.apply_transform(ws)
    p.append(ws)
    sw = cyl("steer_col", 0.02, 0.6, (0.28, -0.55, 0.95), 12, dark, rot=(math.radians(-35), 0, 0))
    p.append(sw)
    wheel = bpy.ops.mesh.primitive_torus_add(major_radius=0.17, minor_radius=0.018, location=(0.28, -0.4, 1.2))
    wh = bpy.context.active_object
    wh.rotation_euler = (math.radians(55), 0, 0)
    lib.apply_transform(wh)
    lib.assign(wh, dark)
    lib.shade_smooth(wh, 180)
    p.append(wh)
    for x in (-0.55, 0.55):
        for y in (-0.82, 0.78):
            t = lathe("tyre", [(0.12, -0.09), (0.2, -0.1), (0.225, -0.06), (0.23, 0.0), (0.225, 0.06),
                               (0.2, 0.1), (0.12, 0.09)], 36)
            lib.assign(t, tyre)
            lib.shade_smooth(t, 50)
            hub = cyl("hub", 0.12, 0.17, (0, 0, 0), 24, chrome, bevel=0.01)
            for o in (t, hub):
                o.rotation_euler = (0, math.radians(90), 0)
                o.location = (x * 1.0, y, 0.23)
                lib.apply_transform(o)
            p += [t, hub]
    for x in (-0.38, 0.38):  # headlights
        bpy.ops.mesh.primitive_uv_sphere_add(radius=0.07, location=(x, -1.18, 0.62))
        h = bpy.context.active_object
        h.scale = (1, 0.4, 1)
        lib.apply_transform(h)
        lib.assign(h, pbr("headlight", (1, 1, 0.95), 0.05, emission_strength=0.0))
        lib.shade_smooth(h, 180)
        p.append(h)
    for o in p:
        lib.shade_smooth(o, 35)
    obj = lib.join(p, "GolfCart")
    lib.set_origin_bottom(obj)
    lib.smart_uv(obj, margin=0.01)
    lib.bake_and_save(obj, "golf_cart", 2048)
    lib.preview([obj], "golf_cart", elev=15, azim=-40)
    lib.export_glb([obj], "golf_cart")


ALL = {
    "ball": build_ball,
    "driver": build_driver,
    "iron": build_iron,
    "putter": build_putter,
    "flagstick": build_flagstick,
    "cup": build_cup,
    "tee_marker": build_tee_marker,
    "tee_peg": build_tee_peg,
    "bench": build_bench,
    "ball_washer": build_ball_washer,
    "yardage_post": build_yardage_post,
    "bin": build_bin,
    "rake": build_rake,
    "golf_bag": build_golf_bag,
    "cart": build_cart,
}

if __name__ == "__main__":
    names = lib.args() or list(ALL)
    for n in names:
        print(f"===== {n}")
        lib.reset()
        ALL[n]()
