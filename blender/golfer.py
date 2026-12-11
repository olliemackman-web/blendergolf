"""Prepare the AI-generated, auto-rigged golfer (Meshy rig + mocap golf_drive) for the game.

    blender -b --factory-startup -P blender/golfer.py
    (or in a live Blender: exec(open('blender/golfer.py').read()))

Input:  sources/golfer/golfer_drive_raw.glb   (from Higgsfield image_to_3d, rigged + golf_drive animation)
Output: assets/models/golfer.glb               one skinned mesh, armature, action "drive"
"""
import os
import sys

import bpy

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(bpy.data.filepath or __file__)), "")
                if "__file__" in dir() else "")
ROOT = "/Users/oliver/Applications/clude/blendergolf" if not os.path.exists(
    os.path.join(os.getcwd(), "blender", "lib.py")) else os.getcwd()
try:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:
    pass
SRC = os.path.join(ROOT, "sources", "golfer", "golfer_drive_raw.glb")
OUT = os.path.join(ROOT, "assets", "models", "golfer.glb")
HEIGHT = 1.80


def run():
    scene = bpy.data.scenes.new("Golfer") if bpy.app.background is False else bpy.context.scene
    if not bpy.app.background:
        bpy.context.window.scene = scene
    for o in list(scene.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.ops.import_scene.gltf(filepath=SRC)
    for o in list(scene.objects):
        if o.type not in ("ARMATURE", "MESH") or (o.type == "MESH" and o.parent is None):
            bpy.data.objects.remove(o, do_unlink=True)
    arm = next(o for o in scene.objects if o.type == "ARMATURE")
    mesh = next(o for o in scene.objects if o.type == "MESH")
    arm.name, mesh.name = "Golfer", "GolferBody"
    act = arm.animation_data.action
    act.name = "drive"
    # scale to a 1.8 m golfer (measured at the rest pose, feet on the ground)
    scene.frame_set(1)
    bpy.context.view_layer.update()
    h = mesh.dimensions.z * mesh.matrix_world.to_scale().z / max(mesh.scale.z, 1e-6)
    h = max((mesh.matrix_world @ v.co).z for v in mesh.data.vertices) - min(
        (mesh.matrix_world @ v.co).z for v in mesh.data.vertices)
    arm.scale = arm.scale * (HEIGHT / h)
    bpy.context.view_layer.update()
    # sharper, less plasticky skin/cloth
    for m in mesh.data.materials:
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b and not b.inputs["Roughness"].is_linked:
            b.inputs["Roughness"].default_value = 0.65
        for n in m.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image and max(n.image.size) > 2048:
                n.image.scale(2048, 2048)
    scene.frame_start, scene.frame_end = int(act.frame_range[0]), int(act.frame_range[1])
    for o in scene.objects:
        o.select_set(o in (arm, mesh))
    bpy.context.view_layer.objects.active = arm
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    kw = dict(filepath=OUT, export_format="GLB", use_selection=True, export_animations=True,
              export_image_format="WEBP", export_yup=True, export_apply=False, export_skins=True,
              export_frame_range=False, export_force_sampling=True, export_optimize_animation_size=True)
    try:
        bpy.ops.export_scene.gltf(**kw)
    except TypeError as e:
        print("export option issue", e)
        for k in ("export_optimize_animation_size", "export_force_sampling", "export_frame_range"):
            kw.pop(k, None)
        bpy.ops.export_scene.gltf(**kw)
    print("[golfer]", OUT, os.path.getsize(OUT) // 1024, "KB", "height", HEIGHT, "frames", act.frame_range[:])
    return arm, mesh


run()
