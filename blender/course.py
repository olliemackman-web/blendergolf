"""Golf holes: terrain mesh, surface splat map, physics data and scenery placement.

    blender -b --factory-startup -P blender/course.py -- [hole_number ...]

Writes, per hole n:
    assets/models/terrain_hole<n>.glb   terrain with the cup cut into the green
    assets/textures/splat_hole<n>.png   R fairway/tee  G green  B sand
    assets/holes/hole<n>.json           heights, surface grid, tee, pin, placements

Layouts are in Blender coordinates (x right, y forward toward the green, z up).
The JSON stores game coordinates (three.js, y up): game = (x, z, -y).
"""
import base64
import json
import math
import os
import random
import sys

import bpy
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

CELL = 1.25        # terrain/physics grid spacing (m)
SURF_CELL = 0.25   # splat/surface grid spacing (m)
MARGIN = 75        # terrain extends this far beyond the playing corridor

# surface ids (keep in sync with src/physics.js)
ROUGH, FAIRWAY, GREEN, SAND, WATER, TEE, FRINGE, DEEP = 0, 1, 2, 3, 4, 5, 6, 7

HOLES = [
    dict(
        number=1, name="Meadow Rise", par=4, stripe=0.0,
        tee=(0, 0), tee_size=(9, 14), tee_h=0.6,
        line=[(0, 0), (2, 120), (18, 235), (30, 330)], fw_width=34,
        green=dict(c=(30, 343), r=(15, 19), ang=12, lift=0.5, tilt=(0.012, -0.02)),
        pin=(33, 349),
        rise=4.0,
        bunkers=[dict(c=(32, 222), r=(11, 5.5), ang=-30, d=0.7),
                 dict(c=(13, 340), r=(5.5, 10), ang=10, d=0.9),
                 dict(c=(46, 330), r=(8, 4.5), ang=35, d=0.9),
                 dict(c=(-10, 205), r=(7, 4), ang=20, d=0.6)],
        water=[dict(c=(-48, 150), r=(26, 16), ang=25, d=1.6)],
    ),
    dict(
        number=2, name="Lakeside", par=3, stripe=15.0,
        tee=(0, 0), tee_size=(8, 11), tee_h=1.4,
        line=[(0, 0), (-4, 90), (-9, 150)], fw_width=22, fw_start=110,
        green=dict(c=(-9, 158), r=(15, 13), ang=-20, lift=0.4, tilt=(-0.015, -0.012)),
        pin=(-13, 161),
        rise=-1.0,
        bunkers=[dict(c=(-25, 166), r=(6, 9), ang=-10, d=0.9),
                 dict(c=(2, 172), r=(9, 4), ang=20, d=0.8),
                 dict(c=(8, 150), r=(4, 6), ang=0, d=0.8)],
        water=[dict(c=(-6, 85), r=(34, 30), ang=10, d=2.0)],
    ),
    dict(
        number=3, name="Long Pines", par=5, stripe=-20.0,
        tee=(0, 0), tee_size=(9, 15), tee_h=0.5,
        line=[(0, 0), (0, 180), (-25, 300), (-70, 410), (-92, 470)], fw_width=36,
        green=dict(c=(-96, 488), r=(16, 21), ang=-30, lift=0.6, tilt=(0.01, -0.018)),
        pin=(-99, 494),
        rise=6.0,
        bunkers=[dict(c=(-22, 215), r=(10, 6), ang=-40, d=0.7),
                 dict(c=(22, 270), r=(12, 6), ang=-60, d=0.7),
                 dict(c=(-60, 375), r=(9, 5), ang=-50, d=0.7),
                 dict(c=(-112, 480), r=(5, 11), ang=-25, d=1.0),
                 dict(c=(-82, 500), r=(8, 5), ang=-30, d=1.0)],
        water=[dict(c=(35, 330), r=(22, 30), ang=-20, d=1.6)],
    ),
]


# =========================================================================== numpy helpers

def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


class Noise:
    """Seeded fractal value noise on numpy grids."""

    def __init__(self, seed):
        self.r = np.random.RandomState(seed)
        self.perm = self.r.randint(0, 2 ** 31 - 1, size=4096)
        self.vals = self.r.uniform(-1, 1, size=4096)

    def _lattice(self, ix, iy):
        h = (ix * 73856093) ^ (iy * 19349663)
        return self.vals[np.abs(h) % 4096]

    def value(self, x, y):
        ix, iy = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
        fx, fy = x - ix, y - iy
        ux, uy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
        a = self._lattice(ix, iy)
        b = self._lattice(ix + 1, iy)
        c = self._lattice(ix, iy + 1)
        d = self._lattice(ix + 1, iy + 1)
        return (a + (b - a) * ux) + ((c + (d - c) * ux) - (a + (b - a) * ux)) * uy

    def fbm(self, x, y, scale, octaves=4, gain=0.5):
        s, a, total, norm = 1.0 / scale, 1.0, 0.0, 0.0
        for o in range(octaves):
            total = total + a * self.value(x * s + o * 17.3, y * s - o * 9.1)
            norm += a
            s *= 2.0
            a *= gain
        return total / norm


def seg_dist(px, py, ax, ay, bx, by):
    """Distance from points to a segment, and the parameter along it."""
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = np.clip(((px - ax) * dx + (py - ay) * dy) / L2, 0, 1)
    qx, qy = ax + t * dx, ay + t * dy
    return np.hypot(px - qx, py - qy), t


def polyline_dist(px, py, pts):
    """Distance to a polyline and distance travelled along it (metres)."""
    best = np.full(px.shape, 1e9)
    along = np.zeros(px.shape)
    acc = 0.0
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        d, t = seg_dist(px, py, ax, ay, bx, by)
        L = math.hypot(bx - ax, by - ay)
        m = d < best
        best = np.where(m, d, best)
        along = np.where(m, acc + t * L, along)
        acc += L
    return best, along


def ellipse_sdf(px, py, c, r, ang, noise=None, wob=0.0, wscale=8.0):
    """Approximate signed distance (m) to a rotated ellipse, optionally with wobbly edges."""
    a = math.radians(ang)
    x, y = px - c[0], py - c[1]
    u = x * math.cos(a) + y * math.sin(a)
    v = -x * math.sin(a) + y * math.cos(a)
    k = np.hypot(u / r[0], v / r[1])
    d = (k - 1.0) * min(r)
    if noise is not None and wob:
        d = d + wob * noise.fbm(px, py, wscale, 3)
    return d


def b64(arr):
    return base64.b64encode(np.ascontiguousarray(arr).tobytes()).decode("ascii")


# =========================================================================== hole build

def bounds(h):
    xs = [p[0] for p in h["line"]] + [h["green"]["c"][0]]
    ys = [p[1] for p in h["line"]] + [h["green"]["c"][1]]
    for w in h["water"]:
        xs += [w["c"][0] - w["r"][0], w["c"][0] + w["r"][0]]
        ys += [w["c"][1] - w["r"][1], w["c"][1] + w["r"][1]]
    x0, x1 = min(xs) - MARGIN, max(xs) + MARGIN
    y0, y1 = min(ys) - 45, max(ys) + MARGIN
    return x0, y0, x1, y1


def fields(h, X, Y, nz):
    """Signed-distance style fields for every feature, evaluated on grids X, Y."""
    f = {}
    line = h["line"] + [h["green"]["c"]]
    f["corridor"], f["along"] = polyline_dist(X, Y, line)
    fw_start = h.get("fw_start", 18 + h["tee_size"][1])
    fwline = [p for p in h["line"]]
    d_fw, along_fw = polyline_dist(X, Y, fwline)
    width = h["fw_width"] / 2 * (1 + 0.18 * nz.fbm(X, Y, 45, 3))
    f["fairway"] = d_fw - width
    # fairway starts some way off the tee and pinches in near the green
    f["fairway"] = np.where(along_fw < fw_start, np.maximum(f["fairway"], fw_start - along_fw), f["fairway"])
    g = h["green"]
    f["green"] = ellipse_sdf(X, Y, g["c"], g["r"], g["ang"], nz, 1.2, 9)
    tx, ty = h["tee"]
    tw, tl = h["tee_size"]
    f["tee"] = np.maximum(np.abs(X - tx) - tw / 2, np.abs(Y - (ty + tl / 2 - 3)) - tl / 2)
    f["bunker"] = np.full(X.shape, 1e9)
    for b in h["bunkers"]:
        f["bunker"] = np.minimum(f["bunker"], ellipse_sdf(X, Y, b["c"], b["r"], b["ang"], nz, 1.4, 4))
    f["water"] = np.full(X.shape, 1e9)
    for w in h["water"]:
        f["water"] = np.minimum(f["water"], ellipse_sdf(X, Y, w["c"], w["r"], w["ang"], nz, 4.0, 14))
    return f


def heights(h, X, Y, nz, f):
    total_len = f["along"].max()
    # broad rolling ground, flatter in the corridor, mounding at the sides
    base = 3.2 * nz.fbm(X, Y, 140, 4) + 0.9 * nz.fbm(X + 300, Y, 35, 3)
    corridor = smoothstep(18, 55, f["corridor"])
    z = base * (0.35 + 0.65 * corridor)
    z += 2.2 * smoothstep(20, 40, f["corridor"]) * (0.6 + 0.4 * nz.fbm(X, Y - 500, 25, 3))
    z += h["rise"] * np.clip(f["along"] / max(total_len, 1), 0, 1)  # elevation change tee -> green
    # fairway: smooth out small bumps
    fw = smoothstep(6, -2, f["fairway"])
    z = z - fw * 0.6 * nz.fbm(X + 300, Y, 35, 3) * 0.9
    # green plateau with designed tilt and gentle undulation
    g = h["green"]
    gx, gy = g["c"]
    iy, ix = np.unravel_index(np.argmin(np.hypot(X - gx, Y - gy)), X.shape)
    gz = z[iy, ix] + g["lift"]
    tilt = g["tilt"][0] * (X - gx) + g["tilt"][1] * (Y - gy)
    zg = gz + tilt + 0.12 * nz.fbm(X - 77, Y + 31, 11, 3)
    gm = smoothstep(5.0, -1.5, f["green"])
    z = z * (1 - gm) + zg * gm
    # tee box: flat raised pad with sloped sides
    tx, ty = h["tee"]
    iy, ix = np.unravel_index(np.argmin(np.hypot(X - tx, Y - ty)), X.shape)
    tz = z[iy, ix] + h["tee_h"]
    tm = smoothstep(3.0, -0.2, f["tee"])
    z = z * (1 - tm) + tz * tm
    # bunkers: dish with a lip
    bm = smoothstep(0.8, -1.8, f["bunker"])
    z = z - bm * 0.8 + smoothstep(2.5, 0.6, f["bunker"]) * smoothstep(-0.2, 0.6, f["bunker"]) * 0.25
    # water: bowl below the water level
    wl = None
    if h["water"]:
        wm = smoothstep(6.0, -4.0, f["water"])
        # water level: a little below the lowest bank around the pond
        bank = (f["water"] > 2) & (f["water"] < 8)
        wl = float(np.percentile(z[bank], 10)) - 0.35
        bed = wl - 1.6 * smoothstep(0.0, -8.0, f["water"]) - 0.3
        z = np.where(f["water"] < 6, z * (1 - wm) + np.minimum(bed, z) * wm, z)
        # keep surrounding banks above water
        z = np.where((f["water"] > 0.5) & (z < wl + 0.15), wl + 0.15 + 0.03 * f["water"], z)
    return z, wl


def surfaces(f):
    s = np.full(f["corridor"].shape, ROUGH, np.uint8)
    s[f["corridor"] > 42] = DEEP
    s[f["fairway"] < 0] = FAIRWAY
    s[f["green"] < 1.8] = FRINGE
    s[f["green"] < 0] = GREEN
    s[f["tee"] < 0] = TEE
    s[f["bunker"] < 0] = SAND
    s[f["water"] < 0] = WATER
    return s


def splat_image(f, n_x, n_y):
    """RGB splat: R fairway/tee/fringe, G green, B sand (soft edges). Water is drawn by the game."""
    e = 0.18
    r = np.maximum.reduce([smoothstep(e, -e, f["fairway"]), smoothstep(e, -e, f["tee"]),
                           smoothstep(1.8 + e, 1.8 - e, f["green"])])
    g = smoothstep(e, -e, f["green"])
    b = smoothstep(e, -e, f["bunker"])
    return np.stack([r, g, b], -1).astype(np.float32)


def build_terrain_mesh(h, Z, x0, y0, nx, ny):
    xs = x0 + np.arange(nx) * CELL
    ys = y0 + np.arange(ny) * CELL
    X, Y = np.meshgrid(xs, ys)
    verts = np.stack([X.ravel(), Y.ravel(), Z.ravel()], -1)
    idx = np.arange(nx * ny).reshape(ny, nx)
    a, b = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel()
    c, d = idx[1:, 1:].ravel(), idx[1:, :-1].ravel()
    quads = np.stack([a, b, c, d], -1)
    me = bpy.data.meshes.new(f"terrain_hole{h['number']}")
    me.vertices.add(len(verts))
    me.vertices.foreach_set("co", verts.ravel().astype(np.float32))
    me.loops.add(quads.size)
    me.loops.foreach_set("vertex_index", quads.ravel().astype(np.int32))
    me.polygons.add(len(quads))
    me.polygons.foreach_set("loop_start", (np.arange(len(quads)) * 4).astype(np.int32))
    me.polygons.foreach_set("loop_total", np.full(len(quads), 4, np.int32))
    me.update(calc_edges=True)
    me.validate()
    uv = me.uv_layers.new(name="UVMap")
    lv = quads.ravel()
    u = (verts[lv, 0] - x0) / ((nx - 1) * CELL)
    v = (verts[lv, 1] - y0) / ((ny - 1) * CELL)
    uv.data.foreach_set("uv", np.stack([u, v], -1).ravel().astype(np.float32))
    me.polygons.foreach_set("use_smooth", np.ones(len(quads), bool))
    return lib.link(bpy.data.objects.new(me.name, me))


def cut_cup(obj, pin, z):
    """Boolean a regulation 108 mm hole into the terrain at the pin."""
    bpy.ops.mesh.primitive_cylinder_add(radius=0.054, depth=0.6, vertices=40, location=(pin[0], pin[1], z))
    cutter = bpy.context.active_object
    m = obj.modifiers.new("cup", "BOOLEAN")
    m.operation = "DIFFERENCE"
    m.object = cutter
    try:
        m.solver = "EXACT"
    except Exception:
        pass
    lib.apply_modifiers(obj)
    bpy.data.objects.remove(cutter, do_unlink=True)


def refine_green(obj, h, pin, zfun):
    """Locally subdivide the terrain around the pin so the cup edge is round and smooth."""
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for _ in range(3):
        edges = [e for e in bm.edges
                 if all(math.hypot(v.co.x - pin[0], v.co.y - pin[1]) < 2.2 for v in e.verts)]
        bmesh.ops.subdivide_edges(bm, edges=edges, cuts=1, use_grid_fill=True)
    for v in bm.verts:
        if math.hypot(v.co.x - pin[0], v.co.y - pin[1]) < 2.4:
            v.co.z = zfun(v.co.x, v.co.y)
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 4])
    bm.to_mesh(obj.data)
    bm.free()


def scatter(h, f_at, z_at, x0, y0, x1, y1, nz, rnd):
    """Trees, plants, rocks and props as placement lists (game coordinates)."""
    out = {k: [] for k in ("tree_oak_a", "tree_oak_b", "tree_pine_a", "tree_pine_b", "tree_birch_a",
                           "bush_a", "bush_b", "rock_a", "rock_b", "rock_c", "grass_tuft", "reeds", "fern", "flowers")}

    def put(kind, x, y, s=1.0, rot=None):
        out[kind].append([round(x, 2), round(z_at(x, y), 3), round(-y, 2),
                          round(rot if rot is not None else rnd.uniform(0, 6.283), 3), round(s, 3)])

    # trees: denser further from the corridor, clustered by noise
    step = 9.0
    for gy in np.arange(y0 + 4, y1 - 4, step):
        for gx in np.arange(x0 + 4, x1 - 4, step):
            x, y = gx + rnd.uniform(-3, 3), gy + rnd.uniform(-3, 3)
            ff = f_at(x, y)
            d = ff["corridor"]
            edge = 26 + 6 * nz.fbm(np.array(x), np.array(y), 30, 2)
            if d < edge or ff["water"] < 8 or ff["green"] < 14 or ff["tee"] < 10 or ff["bunker"] < 6:
                continue
            cluster = nz.fbm(np.array(x) + 900, np.array(y), 40, 3)
            p = 0.12 + 0.5 * smoothstep(edge, edge + 25, d) + 0.45 * cluster
            if rnd.random() > p:
                continue
            pine_zone = nz.fbm(np.array(x) - 400, np.array(y), 90, 2) > 0.05
            if ff["water"] < 22 and rnd.random() < 0.6:
                kind = "tree_birch_a"
            elif pine_zone:
                kind = rnd.choice(("tree_pine_a", "tree_pine_b", "tree_pine_a", "tree_oak_b"))
            else:
                kind = rnd.choice(("tree_oak_a", "tree_oak_b", "tree_oak_a", "tree_birch_a"))
            put(kind, x, y, rnd.uniform(0.8, 1.25))
            if rnd.random() < 0.35:
                put(rnd.choice(("bush_a", "bush_b")), x + rnd.uniform(-4, 4), y + rnd.uniform(-4, 4),
                    rnd.uniform(0.8, 1.4))
    # bushes and grass tufts along the corridor edge
    for _ in range(int((y1 - y0) * 30)):
        x, y = rnd.uniform(x0, x1), rnd.uniform(y0, y1)
        ff = f_at(x, y)
        if ff["water"] < 0.5 or ff["bunker"] < 0.5 or ff["green"] < 4 or ff["tee"] < 1.5 or ff["fairway"] < 2:
            continue
        r = rnd.random()
        if 26 < ff["corridor"] < 50 and r < 0.45:
            put("grass_tuft", x, y, rnd.uniform(1.6, 3.0))
        elif ff["corridor"] < 40 and ff["fairway"] > 5 and r < 0.6:
            put("flowers", x, y, rnd.uniform(0.8, 1.3))
        elif 30 < ff["corridor"] and r < 0.7:
            put("fern", x, y, rnd.uniform(0.7, 1.4))
    for _ in range(int((y1 - y0) * 0.5)):
        x, y = rnd.uniform(x0, x1), rnd.uniform(y0, y1)
        ff = f_at(x, y)
        if 22 < ff["corridor"] < 34 and ff["water"] > 3:
            put(rnd.choice(("bush_a", "bush_b")), x, y, rnd.uniform(0.8, 1.3))
    # reeds and rocks around the water
    for w in h["water"]:
        a = math.radians(w["ang"])
        for i in range(70):
            t = rnd.uniform(0, 2 * math.pi)
            k = rnd.uniform(0.92, 1.12)
            u, v = math.cos(t) * w["r"][0] * k, math.sin(t) * w["r"][1] * k
            x = w["c"][0] + u * math.cos(a) - v * math.sin(a)
            y = w["c"][1] + u * math.sin(a) + v * math.cos(a)
            ff = f_at(x, y)
            if -2.5 < ff["water"] < 1.5 and ff["fairway"] > 1 and ff["green"] > 5:
                put("reeds", x, y, rnd.uniform(0.8, 1.3))
        for i in range(5):
            t = rnd.uniform(0, 2 * math.pi)
            u, v = math.cos(t) * w["r"][0] * 1.08, math.sin(t) * w["r"][1] * 1.08
            x = w["c"][0] + u * math.cos(a) - v * math.sin(a)
            y = w["c"][1] + u * math.sin(a) + v * math.cos(a)
            if f_at(x, y)["fairway"] > 2:
                put(rnd.choice(("rock_a", "rock_b", "rock_c")), x, y, rnd.uniform(0.7, 1.2))
    for _ in range(12):
        x, y = rnd.uniform(x0, x1), rnd.uniform(y0, y1)
        if f_at(x, y)["corridor"] > 30:
            put(rnd.choice(("rock_a", "rock_b", "rock_c")), x, y, rnd.uniform(0.8, 1.6))
    return out


def props(h, z_at, f_at, rnd):
    tx, ty = h["tee"]
    tw, tl = h["tee_size"]
    p = []

    def add(model, x, y, rot, s=1.0, extra=None):
        d = dict(model=model, pos=[round(x, 2), round(z_at(x, y), 3), round(-y, 2)], rot=round(rot, 3), scale=s)
        if extra:
            d.update(extra)
        p.append(d)

    # tee markers 3 m apart, a little in front of the tee centre
    ty0 = ty + 2.0
    add("tee_marker", tx - 3.2, ty0, 0, 1.0, {"tint": "#2a6fd6"})
    add("tee_marker", tx + 3.2, ty0, 0, 1.0, {"tint": "#2a6fd6"})
    side = 1 if h["line"][1][0] >= h["line"][0][0] else -1
    sx = tx - side * (tw / 2 + 4.5)
    add("bench", sx, ty + 2.0, math.radians(90 * side))
    add("ball_washer", sx + side * 0.2, ty + 5.0, 0)
    add("bin", sx, ty - 1.0, 0)
    add("golf_bag", tx - side * (tw / 2 + 1.2), ty - 2.0, math.radians(200))
    add("golf_cart", sx - side * 4.0, ty - 4.0, math.radians(10 * side))
    # yardage posts at 100/150/200 yd from the green, on the fairway edge
    line = h["line"] + [h["green"]["c"]]
    pts = []
    for a, b in zip(line, line[1:]):
        for t in np.linspace(0, 1, 60, endpoint=False):
            pts.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    gx, gy = h["green"]["c"]
    for yd in (100, 150, 200):
        m = yd * 0.9144
        best = min(pts, key=lambda q: abs(math.hypot(q[0] - gx, q[1] - gy) - m))
        if abs(math.hypot(best[0] - gx, best[1] - gy) - m) > 3 or math.hypot(best[0] - tx, best[1] - ty) < 40:
            continue
        x, y = best[0] + h["fw_width"] / 2 + 3, best[1]
        add("yardage_post", x, y, 0, 1.0, {"label": str(yd)})
    # a rake beside each bunker
    for b in h["bunkers"]:
        a = math.radians(b["ang"] + 90)
        x = b["c"][0] + math.cos(a) * (b["r"][1] + 1.2)
        y = b["c"][1] + math.sin(a) * (b["r"][1] + 1.2)
        add("rake", x, y, rnd.uniform(0, 6.28))
    return p


def build_hole(h):
    lib.reset()
    rnd = random.Random(h["number"] * 1000)
    nz = Noise(h["number"] * 7 + 3)
    x0, y0, x1, y1 = bounds(h)
    nx = int((x1 - x0) / CELL) + 1
    ny = int((y1 - y0) / CELL) + 1
    xs, ys = x0 + np.arange(nx) * CELL, y0 + np.arange(ny) * CELL
    X, Y = np.meshgrid(xs, ys)
    f = fields(h, X, Y, nz)
    Z, wl = heights(h, X, Y, nz, f)
    print(f"[hole {h['number']}] grid {nx}x{ny}  water level {wl}")

    # fine surface grid for the splat and physics
    sx = int((x1 - x0) / SURF_CELL) + 1
    sy = int((y1 - y0) / SURF_CELL) + 1
    SX, SY = np.meshgrid(x0 + np.arange(sx) * SURF_CELL, y0 + np.arange(sy) * SURF_CELL)
    fs = fields(h, SX, SY, nz)
    surf = surfaces(fs)
    splat = splat_image(fs, sx, sy)
    splat_path = os.path.join(lib.TEXTURES, f"splat_hole{h['number']}.png")
    lib.write_png(splat_path, splat)

    def z_at(x, y):
        fx, fy = (x - x0) / CELL, (y - y0) / CELL
        i, j = int(np.clip(math.floor(fx), 0, nx - 2)), int(np.clip(math.floor(fy), 0, ny - 2))
        u, v = fx - i, fy - j
        return float(Z[j, i] * (1 - u) * (1 - v) + Z[j, i + 1] * u * (1 - v) +
                     Z[j + 1, i] * (1 - u) * v + Z[j + 1, i + 1] * u * v)

    def f_at(x, y):
        ax, ay = np.array([[x]]), np.array([[y]])
        ff = fields(h, ax, ay, nz)
        return {k: float(v[0, 0]) for k, v in ff.items()}

    terrain = build_terrain_mesh(h, Z, x0, y0, nx, ny)
    pin = h["pin"]
    refine_green(terrain, h, pin, z_at)
    pz = z_at(*pin)
    cut_cup(terrain, pin, pz)
    mat = lib.pbr("terrain", lib.srgb("#4f7a2e"), 0.9)
    lib.assign(terrain, mat)
    lib.export_glb([terrain], f"terrain_hole{h['number']}",
                   {"export_draco_mesh_compression_enable": True, "export_draco_mesh_compression_level": 7,
                    "export_draco_position_quantization": 16, "export_draco_normal_quantization": 10,
                    "export_draco_texcoord_quantization": 14})

    tee_c = (h["tee"][0], h["tee"][1] + 2.0)
    data = dict(
        number=h["number"], name=h["name"], par=h["par"],
        yards=round(sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in
                        zip(h["line"] + [h["pin"]], (h["line"] + [h["pin"]])[1:])) / 0.9144),
        tee=[tee_c[0], round(z_at(*tee_c), 3), -tee_c[1]],
        pin=[pin[0], round(pz, 3), -pin[1]],
        green_center=[h["green"]["c"][0], round(z_at(*h["green"]["c"]), 3), -h["green"]["c"][1]],
        line=[[p[0], round(z_at(*p), 2), -p[1]] for p in h["line"] + [h["green"]["c"]]],
        water_level=wl,
        water=[dict(c=[w["c"][0], -w["c"][1]], r=w["r"], ang=w["ang"]) for w in h["water"]],
        stripe_angle=h["stripe"],
        grid=dict(x0=x0, y0=y0, cell=CELL, nx=nx, ny=ny, heights_cm=b64(np.round(Z * 100).astype(np.int16))),
        surface=dict(x0=x0, y0=y0, cell=SURF_CELL * 2, nx=surf[::2, ::2].shape[1], ny=surf[::2, ::2].shape[0],
                     ids=b64(surf[::2, ::2])),
        terrain=f"assets/models/terrain_hole{h['number']}.glb",
        splat=f"assets/textures/splat_hole{h['number']}.png",
        bounds=dict(x0=x0, y0=y0, x1=x1, y1=y1),
        scenery=scatter(h, f_at, z_at, x0, y0, x1, y1, nz, rnd),
        props=props(h, z_at, f_at, rnd),
    )
    p = os.path.join(lib.HOLES, f"hole{h['number']}.json")
    with open(p, "w") as fh:
        json.dump(data, fh, separators=(",", ":"))
    n = {k: len(v) for k, v in data["scenery"].items()}
    print(f"[hole {h['number']}] {data['yards']} yd par {h['par']}  scenery {n}  json {os.path.getsize(p) // 1024} KB")
    return terrain


if __name__ == "__main__":
    wanted = [int(a) for a in lib.args()] or [h["number"] for h in HOLES]
    for h in HOLES:
        if h["number"] in wanted:
            build_hole(h)
    with open(os.path.join(lib.HOLES, "course.json"), "w") as fh:
        json.dump(dict(name="Blender Golf Club",
                       holes=[f"assets/holes/hole{h['number']}.json" for h in HOLES]), fh, indent=1)
