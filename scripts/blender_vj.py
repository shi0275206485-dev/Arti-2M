"""Audio-reactive abstract VJ visuals rendered with Blender EEVEE. Runs INSIDE Blender:

    blender -b --factory-startup -P scripts/blender_vj.py -- --spec shots/vj.json \
        --curves analysis/vj_curves.json --frames <dir> [--width 1280 --height 720] [--samples 16] \
        [--start 0 --end 20]

Use scripts/vj_render.py (normal Python) to run this: it finds Blender, encodes the frames and handles stopping.

The spec lists sections [{start, end, template, palette: [hex, ...], intensity 0..1, speed, camera}]; every
section builds its template scene from code (no .blend files) and is driven frame by frame from the curves of
scripts/vj_curves.py (kick, beat, bass, vocal, high, level, phase). Frames are numbered on the song's timeline
(frame = round(t * fps)) so the encoded video lines up with the audio exactly.

Templates: particles (nebula of glowing points), tunnel (neon rings flying past), grid (LED block field with
kick ripples), orbit (wireframe core with orbiting rings), terrain (synthwave wireframe landscape and striped sun),
lasers (beam fans switching pattern every bar), cubes (spinning wire / solid cubes), helix (DNA double helix),
warp (hyperspace streaks), spectrum (radial equalizer).
"""
import hashlib
import json
import math
import sys
import time
from pathlib import Path

import bpy
import numpy as np

TEMPLATES = ("particles", "tunnel", "grid", "orbit", "terrain", "lasers", "cubes", "helix", "warp", "spectrum", "trail")
CV = {}   # the per-frame curve arrays (set in main): the trail reads its history from them
FPS = 24


# ---------------------------------------------------------------- helpers
def hex_rgb(h):
    h = h.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return tuple((c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in srgb) + (1.0,)


def clear_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.cameras, bpy.data.curves):
        for x in list(coll):
            if x.users == 0:
                coll.remove(x)
    for im in list(bpy.data.images):
        if im.users == 0 and im.type == "IMAGE":   # also packed ones (a glTF room's texture)
            bpy.data.images.remove(im)
    for c in list(bpy.data.collections):
        bpy.data.collections.remove(c)
    for x in list(bpy.data.lights):
        bpy.data.lights.remove(x)


def link(ob):
    bpy.context.scene.collection.objects.link(ob)
    return ob


def emit_material(name, palette, mode="random", attr=None, shade=True, facet=False):
    """Emission material whose colour comes from the palette (a constant colour ramp) picked by the instance's
    random id ("random"), by a mesh attribute 0..1 ("attr"), or by the object's distance to the camera along -Y
    ("depth", which also fades far objects). Strength is the node named STR, set every frame.
    shade (attr mode): dim faces that do not point up. facet (random mode): faces turned away from the camera are
    dimmer, so flat-lit solids still read as 3D."""
    m = bpy.data.materials.new(name)
    nt = m.node_tree if m.node_tree else None
    if nt is None:
        m.use_nodes = True
        nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = "CONSTANT" if mode != "attr" else "LINEAR"
    els = ramp.color_ramp.elements
    cols = [hex_rgb(c) for c in palette] or [(1, 1, 1, 1)]
    if mode == "attr":   # low values dark, high values through the palette
        cols = [(0.004, 0.004, 0.01, 1.0)] + cols
    while len(els) < len(cols):
        els.new(0.5)
    for i, c in enumerate(cols):
        els[i].position = i / len(cols)
        els[i].color = c
    strength = nt.nodes.new("ShaderNodeValue")
    strength.name = "STR"
    strength.outputs[0].default_value = 3.0
    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    if mode == "attr":
        a = nt.nodes.new("ShaderNodeAttribute")
        a.attribute_name = attr
        nt.links.new(a.outputs["Fac"], ramp.inputs[0])
        boost = nt.nodes.new("ShaderNodeMath")
        boost.operation = "MULTIPLY_ADD"
        boost.inputs[1].default_value = 1.0
        boost.inputs[2].default_value = 0.05
        nt.links.new(a.outputs["Fac"], boost.inputs[0])
        if not shade:
            nt.links.new(boost.outputs[0], mul.inputs[0])
    if mode == "attr" and shade:
        geo = nt.nodes.new("ShaderNodeNewGeometry")   # lit tops, dim sides: the blocks read as blocks
        nz = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(geo.outputs["Normal"], nz.inputs[0])
        side = nt.nodes.new("ShaderNodeMapRange")
        side.inputs["To Min"].default_value = 0.18
        nt.links.new(nz.outputs["Z"], side.inputs["Value"])
        both = nt.nodes.new("ShaderNodeMath")
        both.operation = "MULTIPLY"
        nt.links.new(boost.outputs[0], both.inputs[0])
        nt.links.new(side.outputs[0], both.inputs[1])
        nt.links.new(both.outputs[0], mul.inputs[0])
    elif mode != "attr":
        info = nt.nodes.new("ShaderNodeObjectInfo")
        nt.links.new(info.outputs["Random"], ramp.inputs[0])
        if mode == "depth":
            sep = nt.nodes.new("ShaderNodeSeparateXYZ")
            nt.links.new(info.outputs["Location"], sep.inputs[0])
            mr = nt.nodes.new("ShaderNodeMapRange")
            mr.inputs["From Min"].default_value = -60
            mr.inputs["From Max"].default_value = -4
            nt.links.new(sep.outputs["Y"], mr.inputs["Value"])
            nt.links.new(mr.outputs[0], mul.inputs[0])
        elif facet:
            lw = nt.nodes.new("ShaderNodeLayerWeight")
            fr = nt.nodes.new("ShaderNodeMapRange")
            fr.inputs["To Min"].default_value = 1.0
            fr.inputs["To Max"].default_value = 0.25
            nt.links.new(lw.outputs["Facing"], fr.inputs["Value"])
            nt.links.new(fr.outputs[0], mul.inputs[0])
        else:
            mul.inputs[0].default_value = 1.0
    nt.links.new(strength.outputs[0], mul.inputs[1])
    nt.links.new(ramp.outputs["Color"], em.inputs["Color"])
    nt.links.new(mul.outputs[0], em.inputs["Strength"])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return m


def set_strength(mat, v):
    for m in (mat if isinstance(mat, list) else [mat]):
        m.node_tree.nodes["STR"].outputs[0].default_value = v


def mesh_object(name, verts, faces=(), mat=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    ob = link(bpy.data.objects.new(name, me))
    if mat:
        me.materials.append(mat)
    return ob


def ico(name, radius, subdiv, mat):
    bpy.ops.mesh.primitive_ico_sphere_add(radius=radius, subdivisions=subdiv)
    ob = bpy.context.active_object
    ob.name = name
    ob.data.materials.append(mat)
    return ob


def point_instancer(name, n, child):
    """A vertex cloud whose every vertex shows a copy of `child` (classic vertex instancing): moving thousands of
    points is one numpy write per frame."""
    ob = mesh_object(name, np.zeros((n, 3)))
    ob.instance_type = "VERTS"
    child.parent = ob
    child.hide_render = False
    return ob


def write_points(ob, pts):
    ob.data.vertices.foreach_set("co", pts.astype(np.float32).ravel())
    ob.data.update()


def camera(lens=32):
    cam = link(bpy.data.objects.new("cam", bpy.data.cameras.new("cam")))
    cam.data.lens = lens
    cam.data.clip_end = 400
    bpy.context.scene.camera = cam
    return cam


def look_at(ob, target):
    d = (np.array(target) - np.array(ob.location))
    from mathutils import Vector
    ob.rotation_euler = Vector(d).to_track_quat("-Z", "Y").to_euler()


# ---------------------------------------------------------------- templates
class Template:
    def __init__(self, sec, rng):
        self.sec, self.rng = sec, rng
        self.pal = sec.get("palette") or ["#ff2bd6", "#00e5ff", "#ffd400"]
        self.k = float(sec.get("intensity", 0.6))
        self.speed = float(sec.get("speed", 1.0))
        self.cam_mode = sec.get("camera") or "orbit"

    def move_camera(self, cam, t, v, radius, height, target=(0, 0, 0)):
        s = self.speed
        if self.cam_mode == "push":
            r = radius * (1.0 - 0.35 * ((t - self.sec["start"]) / max(1, self.sec["end"] - self.sec["start"])))
            a = 0.15 * math.sin(t * 0.2 * s)
        elif self.cam_mode == "drift":
            r, a = radius, 0.35 * math.sin(t * 0.12 * s)
        else:   # orbit
            r, a = radius, t * 0.12 * s
        shake = 0.08 * self.k * v["kick"]
        cam.location = (r * math.sin(a) + shake * math.sin(t * 40), -r * math.cos(a),
                        height + 0.6 * math.sin(t * 0.17) + shake * math.cos(t * 37))
        look_at(cam, target)

    def move_front(self, cam, t, v, dist, height, target=(0, 0, 0)):
        """Camera in front of a flat scene (on -Y, looking +Y): orbit swings side to side, drift sways a little,
        push moves closer over the section."""
        s = self.speed
        if self.cam_mode == "push":
            d = dist * (1.0 - 0.3 * ((t - self.sec["start"]) / max(1, self.sec["end"] - self.sec["start"])))
            a = 0.08 * math.sin(t * 0.2 * s)
        elif self.cam_mode == "drift":
            d, a = dist, 0.15 * math.sin(t * 0.15 * s)
        else:
            d, a = dist, 0.45 * math.sin(t * 0.1 * s)
        shake = 0.08 * self.k * v["kick"]
        cam.location = (target[0] + d * math.sin(a) + shake * math.sin(t * 40), target[1] - d * math.cos(a),
                        height + 0.5 * math.sin(t * 0.17) + shake * math.cos(t * 37))
        look_at(cam, target)


class Particles(Template):
    """Nebula: a shell of glowing points breathing with the bass, bursting outward on kicks, drifting in noise."""

    def build(self):
        n = int(4500 + 3500 * self.k)
        r = self.rng
        d = r.normal(size=(n, 3))
        d /= np.linalg.norm(d, axis=1, keepdims=True)
        self.dir = d
        self.rad = 2.5 + 5.5 * r.random(n) ** 0.8
        self.ph = r.random((n, 3)) * 6.283
        self.fr = 0.3 + r.random((n, 3)) * 0.7
        self.mat = emit_material("p", self.pal)
        self.dot = ico("dot", 0.022, 1, self.mat)
        self.cloud = point_instancer("cloud", n, self.dot)
        self.core_mat = emit_material("core", self.pal[:1])
        self.core = ico("core", 0.6, 3, self.core_mat)
        self.cam = camera(30)

    def update(self, t, v):
        s, k = self.speed, self.k
        wob = 0.35 * np.sin(self.ph + t * self.fr * s)
        expand = 1 + 0.35 * k * v["kick"] + 0.25 * v["bass"]
        pts = self.dir * (self.rad * expand)[:, None] + wob * (0.5 + v["level"])
        a = t * 0.08 * s
        ca, sa = math.cos(a), math.sin(a)
        pts = pts @ np.array([[ca, -sa, 0], [sa, ca, 0], [0, 0, 1]])
        write_points(self.cloud, pts)
        sc = 0.85 + 0.6 * v["high"] + 0.5 * v["kick"]
        self.dot.scale = (sc, sc, sc)
        c = 0.4 + 0.7 * v["bass"] + 0.5 * k * v["kick"]
        self.core.scale = (c, c, c)
        set_strength(self.mat, 3 + 4 * v["level"] + 5 * k * v["kick"])
        set_strength(self.core_mat, 2 + 10 * v["vocal"] + 6 * v["kick"])
        self.move_camera(self.cam, t, v, 19, 2.5)


class Tunnel(Template):
    """Neon rings rushing past the camera; the flight speeds up on kicks, rings twist with the bar phase."""
    N, L = 40, 64.0

    def build(self):
        self.mat = emit_material("ring", self.pal, mode="depth")
        sides = int(self.rng.choice([4, 6, 64]))
        self.rings = []
        for i in range(self.N):
            bpy.ops.mesh.primitive_torus_add(major_radius=4.0, minor_radius=0.05, major_segments=sides,
                                             minor_segments=6)
            ob = bpy.context.active_object
            ob.rotation_euler = (math.pi / 2, 0, 0)
            ob.data.materials.append(self.mat)
            self.rings.append(ob)
        self.dust_mat = emit_material("dust", self.pal)
        self.mote = ico("mote", 0.025, 1, self.dust_mat)
        n = 2500
        self.dust = point_instancer("dust", n, self.mote)
        r = self.rng
        a = r.random(n) * 6.283
        rad = 1.0 + 2.6 * r.random(n)
        self.dxz = np.stack([np.cos(a) * rad, np.sin(a) * rad], 1)
        self.dy = r.random(n) * self.L
        self.cam = camera(22)
        self.cam.location = (0, 0, 0)
        self.cam.rotation_euler = (math.pi / 2, 0, math.pi)   # looking down -Y, into the tunnel

    def update(self, t, v):
        self.dist = self.speed * (6 * t + 10 * v["clevel"] + 22 * self.k * v["ckick"])
        sp = self.L / self.N
        tw = 0.6 * math.sin(t * 0.3) + 0.8 * v["phase"]
        for i, ob in enumerate(self.rings):
            y = -((i * sp - self.dist) % self.L) - 2
            ob.location = (0.25 * math.sin(i * 0.4 + t), y, 0.25 * math.cos(i * 0.3 + t))
            ob.rotation_euler = (math.pi / 2, i * 0.08 + tw, 0)
            s = 1 + 0.18 * v["bass"] * (1 if i % 2 else -0.5)
            ob.scale = (s, s, s)
        y = -((self.dy - self.dist * 1.3) % self.L) - 1
        write_points(self.dust, np.stack([self.dxz[:, 0], y, self.dxz[:, 1]], 1))
        set_strength(self.mat, 6 + 14 * v["level"] + 20 * self.k * v["kick"])
        set_strength(self.dust_mat, 3 + 8 * v["high"])
        roll = 0.25 * math.sin(t * 0.21 * self.speed) + 0.06 * self.k * v["kick"] * math.sin(t * 31)
        self.cam.rotation_euler = (math.pi / 2, roll, math.pi)


class Grid(Template):
    """A floor of LED blocks: heights follow a slow wave plus ripples that leave the centre on every kick."""
    G = 44

    def build(self):
        g, sp = self.G, 0.5
        xs = (np.arange(g) - (g - 1) / 2) * sp
        cx, cy = np.meshgrid(xs, xs)
        self.cx, self.cy = cx.ravel(), cy.ravel()
        self.dist = np.hypot(self.cx, self.cy)
        w = sp * 0.38
        corners = np.array([[-w, -w, 0], [w, -w, 0], [w, w, 0], [-w, w, 0],
                            [-w, -w, 1], [w, -w, 1], [w, w, 1], [-w, w, 1]])
        faces = [(0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
        n = len(self.cx)
        verts = np.repeat(np.stack([self.cx, self.cy, np.zeros(n)], 1), 8, 0) + np.tile(corners, (n, 1))
        verts[:, 2] = 0
        self.top = np.tile([0, 0, 0, 0, 1, 1, 1, 1], n).astype(bool)
        self.base = verts
        allf = [tuple(c + 8 * i for c in f) for i in range(n) for f in faces]
        self.mat = emit_material("led", self.pal, mode="attr", attr="h")
        self.ob = mesh_object("grid", verts, allf, self.mat)
        self.attr = self.ob.data.attributes.new("h", "FLOAT", "POINT")
        self.cam = camera(28)
        self.fps = None

    def update(self, t, v, hist=None):
        k = self.k
        h = 0.15 + 0.5 * v["level"] * (0.5 + 0.5 * np.sin(self.cx * 0.7 + t * 1.3 * self.speed)
                                        * np.cos(self.cy * 0.6 - t * self.speed))
        if hist is not None:   # ripple: each block sees the kick envelope from dist/speed seconds ago
            lag = np.minimum((self.dist / 9.0 * hist["fps"]).astype(int), hist["n"] - 1)
            h = h + (0.4 + 0.6 * k) * hist["kick"][np.clip(hist["f"] - lag, 0, None)]
        h = h + 0.8 * v["bass"] * np.exp(-self.dist / 3)
        hh = np.repeat(h, 8)
        verts = self.base.copy()
        verts[self.top, 2] = hh[self.top]
        self.ob.data.vertices.foreach_set("co", verts.astype(np.float32).ravel())
        self.attr.data.foreach_set("value", np.clip(hh / 1.6, 0, 1).astype(np.float32))
        self.ob.data.update()
        set_strength(self.mat, 1.2 + 2 * v["level"] + 3 * k * v["kick"])
        self.move_camera(self.cam, t, v, 17, 8.5, (0, 0, -1.5))


class Orbit(Template):
    """A wireframe core that throbs on kicks inside three tilted rings spinning with the music, plus satellites."""

    def build(self):
        self.core_mat = emit_material("core", self.pal[:2])
        self.core = ico("core", 1.6, 2, self.core_mat)
        wf = self.core.modifiers.new("wf", "WIREFRAME")
        wf.thickness = 0.04
        self.inner_mat = emit_material("inner", self.pal[-1:])
        self.inner = ico("inner", 0.7, 3, self.inner_mat)
        self.ring_mat = emit_material("ring", self.pal)
        self.rings = []
        for i in range(3):
            bpy.ops.mesh.primitive_torus_add(major_radius=2.6 + i * 0.9, minor_radius=0.035,
                                             major_segments=96, minor_segments=6)
            ob = bpy.context.active_object
            ob.data.materials.append(self.ring_mat)
            self.rings.append(ob)
        self.sat_mat = emit_material("sat", self.pal)
        self.sat = ico("sat", 0.05, 1, self.sat_mat)
        n = 1800
        self.sats = point_instancer("sats", n, self.sat)
        r = self.rng
        self.orb_r = 3.0 + 5.0 * r.random(n)
        self.orb_a = r.random(n) * 6.283
        self.orb_w = (0.2 + r.random(n)) * np.where(r.random(n) > 0.5, 1, -1)
        self.orb_z = r.normal(size=n) * 0.6
        self.cam = camera(30)

    def update(self, t, v):
        k, s = self.k, self.speed
        c = 1 + 0.22 * k * v["kick"] + 0.1 * v["bass"]
        self.core.scale = (c, c, c)
        self.core.rotation_euler = (t * 0.2 * s, t * 0.13 * s, t * 0.07 * s)
        ci = 0.8 + 0.6 * v["vocal"] + 0.3 * v["kick"]
        self.inner.scale = (ci, ci, ci)
        for i, ob in enumerate(self.rings):
            sp = (0.3 + 0.25 * i) * s * (1 + v["level"])
            ob.rotation_euler = (0.9 + i * 0.6 + t * sp * 0.4, t * sp * 0.3 * (-1) ** i, t * sp)
        a = self.orb_a + t * self.orb_w * s * (0.6 + v["level"])
        rr = self.orb_r * (1 + 0.15 * v["bass"])
        write_points(self.sats, np.stack([np.cos(a) * rr, np.sin(a) * rr,
                                          self.orb_z + 0.3 * np.sin(a * 3 + t)], 1))
        set_strength(self.core_mat, 5 + 12 * v["level"] + 14 * k * v["kick"])
        set_strength(self.inner_mat, 3 + 25 * v["vocal"])
        set_strength(self.ring_mat, 4 + 10 * v["level"])
        set_strength(self.sat_mat, 3 + 8 * v["high"])
        self.move_camera(self.cam, t, v, 14, 3.0)


class Terrain(Template):
    """Synthwave: a wireframe landscape rolling toward the camera (mountains on both sides of a flat valley, rising
    with the bass and jumping on kicks) under a striped sun that glows with the vocals."""
    NX, NY, SP = 64, 72, 1.0

    def build(self):
        nx, ny, sp, r = self.NX, self.NY, self.SP, self.rng
        xs = (np.arange(nx) - (nx - 1) / 2) * sp
        ys = -np.arange(ny) * sp
        X, Y = np.meshgrid(xs, ys)
        self.x, self.y = X.ravel(), Y.ravel()
        faces = [(j * nx + i, j * nx + i + 1, (j + 1) * nx + i + 1, (j + 1) * nx + i)
                 for j in range(ny - 1) for i in range(nx - 1)]
        self.mat = emit_material("terr", self.pal, mode="attr", attr="h", shade=False)
        self.ob = mesh_object("terrain", np.stack([self.x, self.y, 0 * self.x], 1), faces, self.mat)
        wf = self.ob.modifiers.new("wf", "WIREFRAME")
        wf.thickness = 0.05
        self.attr = self.ob.data.attributes.new("h", "FLOAT", "POINT")
        # a dark solid copy just under the wires hides the sun behind the mountains
        self.solid = link(bpy.data.objects.new("terrain_solid", self.ob.data))
        self.solid.material_slots[0].link = "OBJECT"
        self.solid.material_slots[0].material = emit_material("ground", ["#000000"])
        set_strength(self.solid.material_slots[0].material, 0.0)
        self.waves = [(r.uniform(0.1, 0.3) * r.choice([-1, 1]), r.uniform(0.06, 0.2), r.uniform(0, 6.283), a)
                      for a in (1.0, 0.6, 0.35, 0.2)]
        self.fade = np.clip((self.y + (ny - 1) * sp) / 26, 0, 1)
        self.mask = np.clip((np.abs(self.x) - 3.5) / 9, 0, 1) ** 1.3
        # sun: horizontal bands cut out of a disc, the gaps widening toward the horizon
        R, cy, cz, nb = 17.0, -80.0, 4.0, 22
        verts, sfaces, zs_all = [], [], []
        band = 2 * R / nb
        for j in range(nb):
            z0 = -R + j * band + 1e-3
            z1 = z0 + band
            zm = (z0 + z1) / 2
            if zm < R * 0.3:
                z1 -= band * min(0.8, 0.15 + 0.6 * (R * 0.3 - zm) / R)
            zs = np.linspace(z0, z1, 5)
            w = np.sqrt(np.maximum(R * R - zs * zs, 0))
            ring = [(w[i], zs[i]) for i in range(5)] + [(-w[i], zs[i]) for i in reversed(range(5))]
            sfaces.append(tuple(range(len(verts), len(verts) + len(ring))))
            verts += [(x, cy, z + cz) for x, z in ring]
            zs_all += [z for _, z in ring]
        self.sun_mat = emit_material("sun", list(reversed(self.pal)), mode="attr", attr="h", shade=False)
        self.sun = mesh_object("sun", verts, sfaces, self.sun_mat)
        sa = self.sun.data.attributes.new("h", "FLOAT", "POINT")
        sa.data.foreach_set("value", (0.45 + 0.55 * (np.array(zs_all) + R) / (2 * R)).astype(np.float32))
        self.cam = camera(24)

    def update(self, t, v):
        k, s, sp = self.k, self.speed, self.SP
        d = s * (5 * t + 6 * v["clevel"] + 10 * k * v["ckick"])
        off = d % sp
        self.ob.location.y = off
        self.solid.location = (0, off, -0.08)
        u = self.y + off - d   # land coordinate: the landscape moves toward +Y
        h = sum(a * np.sin(fx * self.x + fy * u + p) for fx, fy, p, a in self.waves) / 2.15
        h = ((h + 1) / 2) ** 2.2 * 8 * self.mask * (0.6 + 0.9 * v["bass"] + 0.5 * k * v["kick"])
        h += 0.12 * v["level"] * np.sin(0.5 * self.x + 2 * u) * (1 - self.mask)
        co = np.stack([self.x, self.y, h], 1)
        self.ob.data.vertices.foreach_set("co", co.astype(np.float32).ravel())
        self.attr.data.foreach_set("value", ((0.35 + 0.65 * np.clip(h / 6, 0, 1)) * self.fade).astype(np.float32))
        self.ob.data.update()
        set_strength(self.mat, 2.5 + 4 * v["level"] + 6 * k * v["kick"])
        set_strength(self.sun_mat, 1.4 + 1.5 * v["vocal"] + 0.8 * v["level"])
        sway = {"orbit": 3.0, "drift": 1.2, "push": 0.4}.get(self.cam_mode, 1.2)
        x = sway * math.sin(t * 0.13 * s)
        shake = 0.06 * k * v["kick"]
        hgt = 2.2 + (0.8 * math.sin(t * 0.09 * s) if self.cam_mode != "push" else
                     1.6 - 1.2 * (t - self.sec["start"]) / max(1, self.sec["end"] - self.sec["start"]))
        self.cam.location = (x + shake * math.sin(t * 40), 3.0, hgt + shake * math.cos(t * 37))
        look_at(self.cam, (0.3 * x, -60, 4.0))


class Lasers(Template):
    """A laser show: beams fan out from a row of emitters at the bottom, sweep in the bar, switch formation every
    bar and blink on the beats; kicks make them flare."""

    def build(self):
        from mathutils import Matrix
        n = 2 * int(5 + 5 * self.k)
        self.mat = emit_material("beam", self.pal)
        bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=0.035, depth=80)
        tmp = bpy.context.active_object
        me = tmp.data
        me.transform(Matrix.Translation((0, 0, 40)))   # the beam starts at its origin and points up (+Z)
        me.materials.append(self.mat)
        bpy.data.objects.remove(tmp, do_unlink=True)
        self.xs = np.linspace(-13, 13, n)
        self.beams = []
        for i, x in enumerate(self.xs):
            ob = link(bpy.data.objects.new(f"beam{i}", me))
            ob.location = (x, 0, -7)
            self.beams.append(ob)
        self.src_mat = emit_material("src", self.pal)
        self.src = ico("src", 0.22, 2, self.src_mat)
        self.srcs = point_instancer("srcs", n, self.src)
        write_points(self.srcs, np.stack([self.xs, 0 * self.xs, 0 * self.xs - 7], 1))
        self.dust_mat = emit_material("dust", self.pal)
        self.mote = ico("mote", 0.02, 1, self.dust_mat)
        m = 1500
        self.dust = point_instancer("dust", m, self.mote)
        r = self.rng
        self.dp = np.stack([r.uniform(-25, 25, m), r.uniform(-12, 20, m), r.uniform(-8, 22, m)], 1)
        self.dph = r.random(m) * 6.283
        self.cam = camera(26)
        self.seed = int(r.integers(0, 4))

    def update(self, t, v):
        k, s, n = self.k, self.speed, len(self.beams)
        bar, beat = int(v["bar"]), int(v["beatno"])
        form = (bar + self.seed) % 4
        sweep = math.sin(2 * math.pi * v["phase"] * (1 if s < 1.2 else 2))
        for i, ob in enumerate(self.beams):
            x, u = self.xs[i], i / (n - 1) - 0.5
            if form == 0:     # fan
                ry = u * 1.6 + 0.25 * sweep
            elif form == 1:   # parallel sweep
                ry = 0.55 * math.sin(t * 1.3 * s + i * 0.25)
            elif form == 2:   # criss-cross
                ry = (0.45 + 0.15 * sweep) * (1 if i % 2 else -1)
            else:             # converge on a point above the stage
                ry = math.atan2(-x, 18 + 6 * sweep)
            rx = 0.35 * math.sin(t * 0.6 * s + i * 0.7) * (0.5 + v["level"])
            on = v["level"] > 0.2 or (i + beat) % 2 == 0
            if k > 0.5 and form != 3 and (i + beat) % 4 == 0:
                on = False   # loud parts blink: a different quarter is dark on every beat
            sc = 1.0 + 1.2 * k * v["kick"] if on else 0.0
            ob.rotation_euler = (rx, ry, 0)
            ob.scale = (sc, sc, 1.0 if on else 0.0)
        wob = 0.4 * np.sin(self.dph + t * 0.5)
        write_points(self.dust, self.dp + np.stack([wob, 0 * wob, wob], 1))
        set_strength(self.mat, 8 + 18 * v["level"] + 30 * k * v["kick"])
        set_strength(self.src_mat, 10 + 30 * v["kick"])
        set_strength(self.dust_mat, 0.6 + 2 * v["high"])
        self.move_front(self.cam, t, v, 30, 2.0, (0, 0, 5))


class Cubes(Template):
    """Floating cubes: a cloud of spinning solid and wireframe cubes circling slowly; random cubes pop on every
    beat and all of them jump on kicks."""

    def build(self):
        n = int(110 + 130 * self.k)
        r = self.rng
        bpy.ops.mesh.primitive_cube_add(size=1)
        tmp = bpy.context.active_object
        solid = tmp.data
        wf = tmp.modifiers.new("wf", "WIREFRAME")
        wf.thickness = 0.035
        wire = bpy.data.meshes.new_from_object(tmp.evaluated_get(bpy.context.evaluated_depsgraph_get()))
        bpy.data.objects.remove(tmp, do_unlink=True)
        self.solid_mat = emit_material("cube", self.pal, facet=True)
        self.wire_mat = emit_material("wire", self.pal)
        solid.materials.append(self.solid_mat)
        wire.materials.append(self.wire_mat)
        d = r.normal(size=(n, 3))
        d /= np.linalg.norm(d, axis=1, keepdims=True)
        self.pos = d * (2.5 + 11 * r.random(n) ** 0.7)[:, None]
        self.pos[:, 2] *= 0.6
        self.size = 0.25 + 1.1 * r.random(n) ** 2.5
        self.rot0 = r.random((n, 3)) * 6.283
        self.w = (r.random((n, 3)) - 0.5) * 1.6
        self.ph = r.random(n) * 6.283
        self.pop = r.integers(0, 6, n)
        self.obs = [link(bpy.data.objects.new(f"c{i}", wire if r.random() < 0.45 else solid)) for i in range(n)]
        self.cam = camera(30)

    def update(self, t, v):
        k, s = self.k, self.speed
        a = t * 0.06 * s
        ca, sa = math.cos(a), math.sin(a)
        p = self.pos @ np.array([[ca, -sa, 0], [sa, ca, 0], [0, 0, 1]])
        p[:, 2] += 0.5 * np.sin(self.ph + t * 0.7 * s)
        rot = self.rot0 + self.w * t * s * (0.7 + 0.8 * v["level"])
        beat = int(v["beatno"])
        sc = self.size * (1 + 0.35 * k * v["kick"] + 0.15 * v["bass"])
        sc = sc * np.where(self.pop == beat % 6, 1 + 0.6 * v["beat"], 1.0)
        for i, ob in enumerate(self.obs):
            ob.location = p[i]
            ob.rotation_euler = rot[i]
            ob.scale = (sc[i],) * 3
        set_strength(self.solid_mat, 1.0 + 2 * v["level"] + 3.5 * k * v["kick"])
        set_strength(self.wire_mat, 3 + 6 * v["high"] + 6 * k * v["kick"])
        self.move_camera(self.cam, t, v, 22, 3.0)


class Helix(Template):
    """A DNA double helix of glowing points with rungs between the strands, twisting with the music; kicks pulse
    its radius, the vocals light the rungs."""
    L = 26.0

    def build(self):
        r = self.rng
        self.n = int(700 + 500 * self.k)
        self.z = np.linspace(-self.L / 2, self.L / 2, self.n)
        self.mat = emit_material("strand", self.pal)
        self.dot = ico("dot", 0.07, 1, self.mat)
        self.strands = point_instancer("strands", 2 * self.n, self.dot)
        self.rung_mat = emit_material("rung", self.pal[1:] or self.pal)
        self.rdot = ico("rdot", 0.035, 1, self.rung_mat)
        self.nr, self.per = 44, 12
        self.rz = np.linspace(-self.L / 2 + 0.3, self.L / 2 - 0.3, self.nr)
        self.rungs = point_instancer("rungs", self.nr * self.per, self.rdot)
        self.star_mat = emit_material("star", self.pal)
        self.star = ico("star", 0.03, 1, self.star_mat)
        m = 1500
        self.stars = point_instancer("stars", m, self.star)
        d = r.normal(size=(m, 3))
        d /= np.linalg.norm(d, axis=1, keepdims=True)
        write_points(self.stars, d * (12 + 18 * r.random(m))[:, None])
        for ob in (self.strands, self.rungs):
            ob.rotation_euler = (0.25, 1.25, 0.3)   # lying across the frame, a little tilted
        self.cam = camera(28)

    def update(self, t, v):
        k, s = self.k, self.speed
        tw = t * 0.7 * s * (0.8 + 0.5 * v["level"])
        rad = 2.3 * (1 + 0.25 * k * v["kick"]) + 0.5 * v["bass"] * np.sin(self.z * 0.7 - t * 3 * s)
        a = self.z * 0.55 + tw
        A = np.stack([rad * np.cos(a), rad * np.sin(a), self.z], 1)
        B = np.stack([rad * np.cos(a + math.pi), rad * np.sin(a + math.pi), self.z], 1)
        write_points(self.strands, np.concatenate([A, B]))
        ra = self.rz * 0.55 + tw
        rr = 2.3 * (1 + 0.25 * k * v["kick"])
        f = np.linspace(0.12, 0.88, self.per)[None, :, None]
        pa = np.stack([rr * np.cos(ra), rr * np.sin(ra), self.rz], 1)[:, None, :]
        rungs = pa * (1 - 2 * f) * np.array([1, 1, 0]) + np.array([0, 0, 1]) * pa
        write_points(self.rungs, rungs.reshape(-1, 3))
        self.dot.scale = (1 + 0.6 * v["kick"],) * 3
        set_strength(self.mat, 3 + 5 * v["level"] + 6 * k * v["kick"])
        set_strength(self.rung_mat, 1 + 12 * v["vocal"])
        set_strength(self.star_mat, 1 + 4 * v["high"])
        self.move_camera(self.cam, t, v, 19, 2.0)


class Warp(Template):
    """Hyperspace: streaks of light rush toward the camera and stretch with the speed; kicks are bursts forward, a
    glow at the vanishing point breathes with the vocals."""
    L = 130.0

    def build(self):
        r = self.rng
        n = int(2200 + 1800 * self.k)
        self.mat = emit_material("streak", self.pal, mode="depth")
        bpy.ops.mesh.primitive_cube_add(size=1)
        self.streak = bpy.context.active_object
        self.streak.data.materials.append(self.mat)
        self.streak.scale = (0.03, 1.0, 0.03)
        self.cloud = point_instancer("streaks", n, self.streak)
        a = r.random(n) * 6.283
        rad = 0.8 + 14 * r.random(n) ** 0.6
        self.xz = np.stack([np.cos(a) * rad, np.sin(a) * rad], 1)
        self.y0 = r.random(n) * self.L
        self.glow_mat = emit_material("glow", self.pal[:1])
        self.glow = ico("glow", 3.0, 3, self.glow_mat)
        self.glow.location = (0, -self.L - 10, 0)
        self.cam = camera(24)
        self.cam.location = (0, 0, 0)

    def update(self, t, v):
        k, s = self.k, self.speed
        dist = s * (12 * t + 25 * v["clevel"] + 45 * k * v["ckick"])
        vel = s * (12 + 25 * v["level"] + 45 * k * v["kick"])
        y = -((self.y0 - dist) % self.L) - 1
        write_points(self.cloud, np.stack([self.xz[:, 0], y, self.xz[:, 1]], 1))
        ln = 0.6 + 0.12 * vel
        self.streak.scale = (0.03, ln, 0.03)
        g = 1 + 0.4 * v["vocal"] + 0.3 * k * v["kick"]
        self.glow.scale = (g, g, g)
        set_strength(self.mat, 4 + 8 * v["level"] + 12 * k * v["kick"])
        set_strength(self.glow_mat, 2 + 10 * v["vocal"] + 4 * v["level"])
        sway = {"orbit": 0.5, "drift": 0.25, "push": 0.1}.get(self.cam_mode, 0.25)
        roll = sway * math.sin(t * 0.15 * s) + 0.05 * k * v["kick"] * math.sin(t * 31)
        self.cam.rotation_euler = (math.pi / 2 + 0.06 * math.sin(t * 0.11 * s), roll, math.pi)


class Spectrum(Template):
    """A radial equalizer: a ring of bars around a pulsing disc. The bars at the top follow the bass, the sides the
    vocals and the bottom the hi-hats; the ring turns slowly and flares on kicks."""
    NB, R0 = 120, 3.2

    def build(self):
        r, nb = self.rng, self.NB
        self.ang = np.arange(nb) / nb * 2 * math.pi
        w = math.pi / nb * 0.55
        verts, faces = [], []
        for i, a in enumerate(self.ang):
            for da in (-w, w):
                verts.append((math.cos(a + da), 0.0, math.sin(a + da)))
            for da in (w, -w):
                verts.append((math.cos(a + da), 0.0, math.sin(a + da)))
            faces.append(tuple(range(4 * i, 4 * i + 4)))
        self.unit = np.array(verts)               # direction of each corner
        self.outer = np.tile([0, 0, 1, 1], nb).astype(bool)
        u = np.abs(((self.ang - math.pi / 2 + math.pi) % (2 * math.pi)) - math.pi) / math.pi   # 0 top .. 1 bottom
        self.wb = np.exp(-(u / 0.3) ** 2)
        self.wv = np.exp(-((u - 0.5) / 0.22) ** 2)
        self.wh = np.exp(-((u - 1) / 0.3) ** 2)
        self.ph = r.random(nb) * 6.283
        self.mat = emit_material("bars", self.pal, mode="attr", attr="h", shade=False)
        self.ob = mesh_object("bars", verts, faces, self.mat)
        self.attr = self.ob.data.attributes.new("h", "FLOAT", "POINT")
        self.ring_mat = emit_material("ring", self.pal[:1])
        bpy.ops.mesh.primitive_torus_add(major_radius=self.R0 - 0.25, minor_radius=0.05, major_segments=128,
                                         minor_segments=6, rotation=(math.pi / 2, 0, 0))
        self.ring = bpy.context.active_object
        self.ring.data.materials.append(self.ring_mat)
        self.core_mat = emit_material("core", self.pal[-1:])
        self.core = ico("core", 1.6, 4, self.core_mat)
        self.dust_mat = emit_material("dust", self.pal)
        self.mote = ico("mote", 0.03, 1, self.dust_mat)
        m = 900
        self.dust = point_instancer("dust", m, self.mote)
        self.dd = r.normal(size=(m, 3)) * np.array([1, 0.2, 1])
        self.dd /= np.linalg.norm(self.dd, axis=1, keepdims=True)
        self.dr = 4 + 14 * r.random(m)
        self.cam = camera(32)

    def update(self, t, v):
        k, s = self.k, self.speed
        val = (v["bass"] * self.wb + v["vocal"] * self.wv + 1.2 * v["high"] * self.wh
               + 0.3 * v["level"] * (0.5 + 0.5 * np.sin(t * 7 * s + self.ph)) + 0.5 * k * v["kick"] * self.wb)
        ln = 0.15 + 4.2 * np.clip(val, 0, 1.4)
        rad = np.where(self.outer, self.R0 + np.repeat(ln, 4), self.R0)
        rot = t * 0.05 * s
        c, sn = math.cos(rot), math.sin(rot)
        x, z = self.unit[:, 0] * c - self.unit[:, 2] * sn, self.unit[:, 0] * sn + self.unit[:, 2] * c
        co = np.stack([x * rad, 0 * x, z * rad], 1)
        self.ob.data.vertices.foreach_set("co", co.astype(np.float32).ravel())
        self.attr.data.foreach_set("value", np.where(self.outer, np.clip(np.repeat(ln, 4) / 4, 0.25, 1), 0.2)
                                   .astype(np.float32))
        self.ob.data.update()
        cs = 0.8 + 0.25 * v["bass"] + 0.25 * k * v["kick"]
        self.core.scale = (cs, cs, cs)
        self.ring.scale = (1 + 0.06 * v["kick"],) * 3
        dr = self.dr * (1 + 0.2 * k * v["kick"]) + 0.5 * np.sin(t * 0.4 + self.dr)
        write_points(self.dust, self.dd * dr[:, None])
        set_strength(self.mat, 3 + 4 * v["level"] + 6 * k * v["kick"])
        set_strength(self.ring_mat, 4 + 10 * v["kick"])
        set_strength(self.core_mat, 0.6 + 4 * v["vocal"] + 2 * k * v["kick"])
        set_strength(self.dust_mat, 1 + 4 * v["high"])
        self.move_front(self.cam, t, v, 21, 0.0)


# ---------------------------------------------------------------- spectrum history (trail) and LED floor
def band_rows(fi):
    """Spectrum (NBANDS values) at frames fi (int array). Curves made before the bands existed: an
    approximation from bass / vocal / high."""
    n = len(CV["kick"])
    fi = np.clip(fi, 0, n - 1)
    if "bands" in CV:
        return CV["bands"][fi]
    u = np.linspace(0, 1, 24)[None, :]
    return np.clip(CV["bass"][fi, None] * np.exp(-(u / 0.25) ** 2) + CV["vocal"][fi, None]
                   * np.exp(-((u - 0.5) / 0.2) ** 2) + CV["high"][fi, None] * np.exp(-((u - 1) / 0.25) ** 2), 0, 1)


def outline(shape, nb):
    """nb points around a unit outline in the x/z plane: positions Q, outward normals N, tangents T, and the band
    position 0 (low) .. 1 (high) of each, mirrored so the shape is symmetric."""
    u = (np.arange(nb) + 0.5) / nb
    if shape == "ribbon":   # a flat strip, the cubes rise upward: twisting it makes the ribbon
        Q = np.stack([2 * u - 1, 0 * u], 1)
        N = np.tile([0.0, 1.0], (nb, 1))
        T = np.tile([1.0, 0.0], (nb, 1))
        b = np.abs(2 * u - 1)                       # lows in the middle
    elif shape in ("triangle", "square"):
        m = 3 if shape == "triangle" else 4
        ph = -math.pi / 2 if m == 3 else math.pi / 4   # triangle points down, like the reference
        V = np.array([[math.cos(ph + 2 * math.pi * i / m), math.sin(ph + 2 * math.pi * i / m)] for i in range(m + 1)])
        e = np.minimum((u * m).astype(int), m - 1)
        f = u * m - e
        Q = V[e] + (V[e + 1] - V[e]) * f[:, None]
        T = V[e + 1] - V[e]
        T /= np.linalg.norm(T, axis=1, keepdims=True)
        N = np.stack([T[:, 1], -T[:, 0]], 1)
        b = np.abs(2 * f - 1)                       # each side: highs at the corners, lows in the middle
    else:   # circle
        a = 2 * math.pi * u - math.pi / 2
        Q = np.stack([np.cos(a), np.sin(a)], 1)
        N, T = Q.copy(), np.stack([-np.sin(a), np.cos(a)], 1)
        b = np.abs(2 * u - 1)
    return Q, N, T, b


class TrailMesh:
    """Polyfjord-style spectrum history: a ring of cubes is the spectrum of one moment (each cube's height = one
    band); ring k shows the spectrum `lag` x k frames ago, further back along +y and turned by the spin it had
    then, so the song grows a twisted tunnel / ribbon. Stateless: everything comes from the curves at those frames.
    One mesh of cubes (8 vertices each), rewritten every frame with numpy."""
    CORNERS = np.array([[a, b, c] for a in (0, 1) for b in (0, 1) for c in (0, 1)], float)
    FACES = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]

    def __init__(self, name, shape, R, rings, nb, lag, spacing, mat, y0=0.0, spin=0.35, height=1.0):
        self.shape, self.R, self.K, self.nb, self.lag, self.sp, self.y0 = shape, R, rings, nb, lag, spacing, y0
        self.spin, self.hmul = spin, height
        Q, N, T, b = outline(shape, nb)
        span = 2.0 if shape == "ribbon" else (3 * math.sqrt(3) if shape == "triangle" else
                                             (4 * math.sqrt(2) if shape == "square" else 2 * math.pi))
        self.Q, self.N, self.T = Q * R, N, T
        self.bi = np.minimum((b * 24).astype(int), 23)
        self.w = span * R / nb * 0.86            # tangential size of a cube
        self.d = spacing * 0.86                  # depth of a cube
        self.th = 0.12 * R                       # fixed thickness on the outer side
        nc = rings * nb
        verts = np.zeros((nc * 8, 3))
        faces = [tuple(c * 8 + i for i in f) for c in range(nc) for f in self.FACES]
        self.ob = mesh_object(name, verts, faces, mat)
        self.attr = self.ob.data.attributes.new("glow", "FLOAT", "POINT")
        self.inner = np.tile(self.CORNERS[:, 0], nc)   # 1 on the vertices of the inner (displaced) face

    def update(self, fi, k_int):
        K, nb, lag = self.K, self.nb, self.lag
        base = fi // lag
        frac = (fi % lag) / lag
        fk = (base - np.arange(K)) * lag                      # the frame each ring shows
        spec = band_rows(fk)[:, self.bi]                      # K x nb
        kick = CV["kick"][np.clip(fk, 0, len(CV["kick"]) - 1)]
        h = self.R * self.hmul * (0.06 + 0.55 * spec ** 1.3 + 0.12 * k_int * kick[:, None])   # K x nb
        ang = self.spin * fk / FPS + 0.5 * CV["clevel"][np.clip(fk, 0, len(CV["kick"]) - 1)]
        y = self.y0 + (np.arange(K) + frac) * self.sp
        C = self.CORNERS
        a, bb, c = C[:, 0], C[:, 1], C[:, 2]                  # radial (0 outer .. 1 inner), tangential, depth
        sign = 1.0 if self.shape == "ribbon" else -1.0        # ribbon cubes rise up, tunnel cubes grow inward
        # the inner face carries the band; the outer face steps too (less), so the outside reads as blocks
        r_off = np.where(a[None, None, :] > 0, sign * h[:, :, None], -sign * (self.th + 0.35 * h[:, :, None]))
        px = (self.Q[:, 0][None, :, None] + self.N[:, 0][None, :, None] * r_off
              + self.T[:, 0][None, :, None] * (bb - 0.5) * self.w)
        pz = (self.Q[:, 1][None, :, None] + self.N[:, 1][None, :, None] * r_off
              + self.T[:, 1][None, :, None] * (bb - 0.5) * self.w)
        ca, sa = np.cos(ang)[:, None, None], np.sin(ang)[:, None, None]
        X, Z = px * ca - pz * sa, px * sa + pz * ca
        Y = np.broadcast_to(y[:, None, None] + (c - 0.5) * self.d, X.shape)
        co = np.stack([X, Y, Z], -1).reshape(-1, 3)
        self.ob.data.vertices.foreach_set("co", co.astype(np.float32).ravel())
        fade = np.clip(1.15 - np.arange(K) / K, 0, 1) ** 1.5     # the far end sinks into the dark
        g = np.repeat((spec * fade[:, None]).ravel(), 8) * self.inner
        self.attr.data.foreach_set("value", g.astype(np.float32))
        self.ob.data.update()


def trail_material(name, palette, grey=0.55):
    """Grey satin cubes lit by the scene lights; the inner faces glow in the palette with their band's level
    (attribute 'glow'); the glow strength is the node STR, set every frame."""
    m = bpy.data.materials.new(name)
    if not m.node_tree:
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (grey, grey, grey * 1.04, 1)
    bsdf.inputs["Roughness"].default_value = 0.38
    bsdf.inputs["Metallic"].default_value = 0.0
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = "glow"
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    els = ramp.color_ramp.elements
    cols = [hex_rgb(c) for c in palette] or [(0.1, 0.4, 1, 1)]
    while len(els) < len(cols):
        els.new(0.5)
    for i, c in enumerate(cols):
        els[i].position = i / max(1, len(cols))
        els[i].color = c
    nt.links.new(a.outputs["Fac"], ramp.inputs[0])
    strength = nt.nodes.new("ShaderNodeValue")
    strength.name = "STR"
    strength.outputs[0].default_value = 2.0
    pw = nt.nodes.new("ShaderNodeMath")
    pw.operation = "POWER"
    pw.inputs[1].default_value = 2.0
    nt.links.new(a.outputs["Fac"], pw.inputs[0])
    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    nt.links.new(pw.outputs[0], mul.inputs[0])
    nt.links.new(strength.outputs[0], mul.inputs[1])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Emission Color"])
    nt.links.new(mul.outputs[0], bsdf.inputs["Emission Strength"])
    nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
    return m


class LedFloor:
    """A black floor of square tiles; random tiles light up with the hi-hats and the kicks, a new pattern on every
    beat (stateless: hashed from the beat number). Scrolls toward the camera with the trail."""

    def __init__(self, name, z, half, cell, palette, y0=-20.0):
        nx = int(2 * half / cell)
        ny = int(nx * 1.5)
        xs = (np.arange(nx) - nx / 2 + 0.5) * cell
        ys = y0 + (np.arange(ny) + 0.5) * cell
        X, Y = np.meshgrid(xs, ys)
        X, Y = X.ravel(), Y.ravel()
        q = cell * 0.42
        verts = np.concatenate([np.stack([X + dx, Y + dy, 0 * X + z], 1) for dx, dy in
                                ((-q, -q), (q, -q), (q, q), (-q, q))])
        n = len(X)
        faces = [(i, i + n, i + 2 * n, i + 3 * n) for i in range(n)]
        self.n, self.cell, self.ny = n, cell, ny
        self.mat = emit_material(name, palette or ["#ffffff"], mode="attr", attr="h", shade=False)
        self.ob = mesh_object(name, verts, faces, self.mat)
        self.attr = self.ob.data.attributes.new("h", "FLOAT", "POINT")
        self.seed = np.random.default_rng(11).random(n)
        self.dist = np.clip(1 - (Y - y0) / (ny * cell), 0, 1) ** 1.5   # far tiles fade into the dark
        floor = mesh_object(name + "_base", [(-half, y0, z - 0.01), (half, y0, z - 0.01),
                                             (half, y0 + ny * cell, z - 0.01), (-half, y0 + ny * cell, z - 0.01)],
                            [(0, 1, 2, 3)], emit_material(name + "_black", ["#000000"]))
        set_strength(floor.data.materials[0], 0.0)

    def update(self, fi, v, k, scroll):
        beat = int(v["beatno"])
        r = (self.seed * 977.0 + beat * 0.618 + (self.seed * 31.0 + beat * 0.37) ** 2) % 1.0
        p = 0.02 + 0.12 * v["high"] + 0.14 * k * v["kick"]
        on = np.clip((p - r) / max(p, 1e-3) * 3, 0, 1) * (0.4 + 0.6 * ((self.seed * 7.3) % 1.0))
        twinkle = 0.18 * (((self.seed * 53 + fi * 0.13) % 1.0) < 0.025)
        val = np.clip(0.012 + (0.7 * on + twinkle) * self.dist, 0, 1)
        self.attr.data.foreach_set("value", np.tile(val, 4).astype(np.float32))
        self.ob.location.y = -(scroll % self.cell)
        self.ob.data.update()
        set_strength(self.mat, 0.5 + 1.0 * v["level"] + 0.8 * k * v["kick"])


def trail_lights(pal, R, inside):
    """Soft white key from above-front, a cool fill, and a palette light down the tunnel (stronger on the drop)."""
    sc = bpy.context.scene
    sc.eevee.use_shadows = True
    try:
        sc.eevee.shadow_ray_count, sc.eevee.shadow_step_count = 1, 4
    except AttributeError:
        pass
    key = add_light("trail_key", "AREA", (1, 1, 1, 1), 2600 * (R / 4) ** 2, (2.5 * R, -1.5 * R, 3.0 * R),
                    target=(0, 3 * R, 0), size=2.5 * R)
    fill = add_light("trail_fill", "AREA", (0.75, 0.85, 1.0, 1), 500 * (R / 4) ** 2, (-3 * R, 0.5 * R, -0.5 * R),
                     target=(0, 3 * R, 0), size=3 * R)
    inner = add_light("trail_inner", "POINT", pal[0], 0.0, (0, 9 * R if inside else 4 * R, 0))
    inner.data.shadow_soft_size = 0.5 * R
    return key, fill, inner


class Trail(Template):
    """Spectrum history sculpture (after Polyfjord's Blender audio visualizer): see TrailMesh. Shape from the
    section's "shape" (ribbon / triangle / square / circle; default: by section id). Cameras: orbit = a slow arc
    beside the sculpture, drift = in front at three-quarter, push / fly = inside the tunnel looking down it."""

    SHAPES = ("triangle", "ribbon", "circle", "square")

    def build(self):
        sh = self.sec.get("shape")
        if sh not in self.SHAPES:
            sh = self.SHAPES[int(hashlib.md5(str(self.sec.get("id", self.sec.get("start", 0))).encode())
                                 .hexdigest(), 16) % len(self.SHAPES)]
        self.shape = sh
        R = 4.0
        self.inside = self.cam_mode in ("push", "fly") and sh != "ribbon"
        self.mat = trail_material("trail", self.pal)
        self.tm = TrailMesh("trail", sh, R, rings=int(70 + 30 * self.k), nb=56 if sh != "ribbon" else 40,
                            lag=2, spacing=0.42, mat=self.mat, y0=0.0, spin=0.25 + 0.25 * self.speed,
                            height=0.5 if self.inside else (1.0 if sh != "ribbon" else 0.8))
        floor_z = -1.15 * R - (0.2 * R if sh != "ribbon" else 0)
        self.floor = LedFloor("led", floor_z, 26.0, 0.55, ["#ffffff"] + self.pal[:1])
        pal = [hex_rgb(c) for c in self.pal]
        self.key, self.fill, self.inner = trail_lights(pal, R, self.inside)
        self.lights = [(self.key, self.key.data.energy), (self.fill, self.fill.data.energy)]
        self.R = R
        self.cam = camera(24 if self.inside else 32)
        if self.inside:   # the key lights the mouth from the front: keep it from burning the near rings white
            self.key.data.energy *= 0.35
            self.lights[0] = (self.key, self.key.data.energy)

    def update(self, t, v):
        k, s, R = self.k, self.speed, self.R
        fi = int(round(t * FPS))
        self.tm.update(fi, k)
        self.floor.update(fi, v, k, fi / self.tm.lag * self.tm.sp)
        drop = min(1.0, max(0.0, v["level"] - 0.35) / 0.4)     # loud parts: the inside lights up in colour
        g = 0.45 if self.inside else 1.0   # inside, the glowing walls fill the frame
        set_strength(self.mat, g * (0.3 + 3.5 * drop + 2.5 * k * v["kick"]) * (0.5 + k))
        for ob, e in self.lights:
            ob.data.energy = e * (0.75 + 0.35 * v["level"] + 0.3 * k * v["kick"])
        self.inner.data.energy = (900 if self.inside else 1000) * (R / 4) ** 2 * (0.05 + drop + 0.5 * k * v["kick"])
        cam, shake = self.cam, 0.04 * k * v["kick"]
        if self.inside:
            roll = 0.2 * math.sin(t * 0.13 * s)
            cam.location = (0.12 * R * math.sin(t * 0.21 * s) + shake * math.sin(t * 40), -2.6 * R,
                            0.08 * R * math.sin(t * 0.17 * s) + shake * math.cos(t * 37))
            look_at(cam, (0, 12 * R, 0))
            cam.rotation_euler[1] += roll
        elif self.cam_mode == "drift":
            a = 0.45 + 0.12 * math.sin(t * 0.1 * s)
            d = 6.2 * R
            cam.location = (d * math.sin(a), -d * math.cos(a) + 1.0 * R, 0.9 * R + 0.3 * R * math.sin(t * 0.07))
            look_at(cam, (0, 3.0 * R, -0.2 * R))
        else:   # orbit: a slow arc along the side of the sculpture
            a = 0.95 + 0.35 * math.sin(t * 0.06 * s)
            d = 7.0 * R
            cam.location = (d * math.sin(a) + shake, 3.5 * R - d * math.cos(a), 1.3 * R + 0.4 * R * math.sin(t * 0.05))
            look_at(cam, (0, 4.0 * R, -0.3 * R))


# ---------------------------------------------------------------- custom scenes (layers written by the model)
# A custom section has template "custom" and a "scene": {desc, camera, layers: [...]}; each layer is an element
# (what), a layout (where), a motion and audio bindings (react: curve -> target). See webagent/vj.py SCENE_*.
LIMITS = {"model": (1, 24), "points": (300, 12000), "cubes": (20, 2500), "streaks": (200, 5000), "rings": (3, 48), "beams": (4, 24),
          "bars": (24, 160), "image": (3000, 20000)}
BASE_GLOW = {"trail": 1.2, "floor": 0.8, "points": 3.0, "cubes": 1.4, "streaks": 5.0, "rings": 5.0, "wire": 5.0, "beams": 9.0, "terrain": 3.0,
             "bars": 3.0, "image": 0.8, "sun": 1.5, "model": 4.0}
MODEL_EXT = (".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply")
FLAT = ("ring", "wave", "line")   # layouts that face the camera


def layout_points(kind, n, rng):
    """n positions of a layout, unit scale (about -1..1; tunnel: radius 1, y from -1 to 0)."""
    if kind in ("sphere", "shell"):
        d = rng.normal(size=(n, 3))
        d /= np.linalg.norm(d, axis=1, keepdims=True)
        return d if kind == "shell" else d * (rng.random(n) ** (1 / 3))[:, None]
    if kind == "helix":
        z = rng.random(n) * 2 - 1
        a = z * 3 * math.pi + rng.integers(0, 2, n) * math.pi
        return np.stack([0.35 * np.cos(a), 0.35 * np.sin(a), z], 1) + rng.normal(0, 0.015, (n, 3))
    if kind == "spiral":
        r = rng.random(n) ** 0.7
        a = rng.integers(0, 3, n) * 2 * math.pi / 3 + r * 4.5 + rng.normal(0, 0.25, n) * (1 - 0.5 * r)
        return np.stack([r * np.cos(a), r * np.sin(a), rng.normal(0, 0.04, n)], 1)
    if kind == "ring":
        a = rng.random(n) * 2 * math.pi
        r = 1 + rng.normal(0, 0.035, n)
        return np.stack([r * np.cos(a), rng.normal(0, 0.03, n), r * np.sin(a)], 1)
    if kind in ("grid", "wave"):
        g = int(math.ceil(math.sqrt(n)))
        u = np.linspace(-1, 1, g)
        X, Y = np.meshgrid(u, u)
        X, Y = X.ravel()[:n], Y.ravel()[:n]
        return np.stack([X, Y, 0 * X], 1) if kind == "grid" else np.stack([X, 0 * X, Y * 0.6], 1)
    if kind == "tunnel":
        a = rng.random(n) * 2 * math.pi
        r = 1 + rng.normal(0, 0.05, n)
        return np.stack([r * np.cos(a), -rng.random(n), r * np.sin(a)], 1)
    if kind == "line":
        return np.stack([np.linspace(-1, 1, n), rng.normal(0, 0.02, n), rng.normal(0, 0.02, n)], 1)
    return rng.normal(size=(n, 3)) * 0.45   # cloud


def image_material(name):
    m = bpy.data.materials.new(name)
    if not m.node_tree:
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = "col"
    strength = nt.nodes.new("ShaderNodeValue")
    strength.name = "STR"
    strength.outputs[0].default_value = 1.0
    nt.links.new(a.outputs["Color"], em.inputs["Color"])
    nt.links.new(strength.outputs[0], em.inputs["Strength"])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    return m


def import_model(path, name):
    """Import a model file into its own collection (not linked to the scene: it is shown through collection
    instances). Returns (collection, centre, largest dimension)."""
    ext = Path(path).suffix.lower()
    before = set(bpy.data.objects)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path)
    else:
        raise ValueError(f"unsupported model type {ext}")
    new = [o for o in bpy.data.objects if o not in before]
    bpy.context.view_layer.update()
    from mathutils import Vector
    pts = [o.matrix_world @ Vector(c) for o in new if o.type == "MESH" for c in o.bound_box]
    if not pts:
        raise ValueError(f"no mesh in {path}")
    lo = Vector((min(v.x for v in pts), min(v.y for v in pts), min(v.z for v in pts)))
    hi = Vector((max(v.x for v in pts), max(v.y for v in pts), max(v.z for v in pts)))
    coll = bpy.data.collections.new(name)
    for o in new:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        coll.objects.link(o)
        if o.animation_data:   # imported animations would fight the music-driven motion
            o.animation_data_clear()
    coll.instance_offset = (lo + hi) / 2
    return coll, max(hi - lo)


def lit_material(name, kind, palette):
    """Lit (non-emission) surface for models: chrome, dark_metal, glossy (palette colour), neon_rim (dark metal
    with a palette-coloured glow at grazing angles; its glow is the node STR, set every frame)."""
    m = bpy.data.materials.new(name)
    if not m.node_tree:
        m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    c0 = hex_rgb(palette[0])
    if kind == "chrome":
        bsdf.inputs["Base Color"].default_value = tuple(0.8 + 0.2 * c for c in c0[:3]) + (1,)
        bsdf.inputs["Metallic"].default_value, bsdf.inputs["Roughness"].default_value = 1.0, 0.12
    elif kind == "glossy":
        bsdf.inputs["Base Color"].default_value = c0
        bsdf.inputs["Metallic"].default_value, bsdf.inputs["Roughness"].default_value = 0.0, 0.22
        try:
            bsdf.inputs["Coat Weight"].default_value = 0.8
        except KeyError:
            pass
    else:   # dark_metal / neon_rim
        bsdf.inputs["Base Color"].default_value = (0.12, 0.12, 0.14, 1)
        bsdf.inputs["Metallic"].default_value, bsdf.inputs["Roughness"].default_value = 1.0, 0.22
    if kind == "neon_rim":
        lw = nt.nodes.new("ShaderNodeLayerWeight")
        lw.inputs["Blend"].default_value = 0.35
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        els = ramp.color_ramp.elements
        cols = [hex_rgb(c) for c in palette]
        while len(els) < len(cols):
            els.new(0.5)
        for i, c in enumerate(cols):
            els[i].position = i / len(cols)
            els[i].color = c
        info = nt.nodes.new("ShaderNodeObjectInfo")
        nt.links.new(info.outputs["Random"], ramp.inputs[0])
        strength = nt.nodes.new("ShaderNodeValue")
        strength.name = "STR"
        strength.outputs[0].default_value = 3.0
        edge = nt.nodes.new("ShaderNodeMath")   # only the silhouette glows
        edge.operation = "POWER"
        edge.inputs[1].default_value = 3.0
        nt.links.new(lw.outputs["Facing"], edge.inputs[0])
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        nt.links.new(edge.outputs[0], mul.inputs[0])
        nt.links.new(strength.outputs[0], mul.inputs[1])
        nt.links.new(ramp.outputs["Color"], bsdf.inputs["Emission Color"])
        nt.links.new(mul.outputs[0], bsdf.inputs["Emission Strength"])
    nt.links.new(bsdf.outputs[0], out.inputs["Surface"])
    return m


def _sock(sockets, ident):
    for x in sockets:
        if x.identifier == ident:
            return x
    raise KeyError(ident)


def restyle_material(orig, name, kind, palette):
    """A copy of a model's own material in one of the looks, keeping its textures (plates, gears, scratches): a
    flat replacement turned a detailed model into a jelly-like blob (chrome mirrored the coloured environment
    everywhere, the rim glow lit every small grazing face). chrome = brighter metal with the texture still under
    it, dark_metal = darkened texture, glossy = texture recoloured to the palette with a clear coat, neon_rim =
    dark_metal + a thin palette glow on the silhouette (node STR, set every frame). None when the material has no
    Principled BSDF (the caller falls back to lit_material)."""
    if orig is None or not orig.node_tree:
        return None
    bsdf = next((n for n in orig.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return None
    m = orig.copy()
    m.name = name
    nt = m.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    c0 = hex_rgb(palette[0])
    src = bsdf.inputs["Base Color"].links[0].from_socket if bsdf.inputs["Base Color"].links else None
    if kind == "original":
        return m if src and texture_glow(nt, bsdf, src) else (bpy.data.materials.remove(m) or None)

    def color_into(blend, b_color, fac):   # base colour (texture or value) -> mixed with b_color -> base colour
        inp = bsdf.inputs["Base Color"]
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type, mix.blend_type = "RGBA", blend
        _sock(mix.inputs, "Factor_Float").default_value = fac
        a = _sock(mix.inputs, "A_Color")
        if inp.links:
            nt.links.new(inp.links[0].from_socket, a)
        else:
            a.default_value = inp.default_value
        _sock(mix.inputs, "B_Color").default_value = b_color
        nt.links.new(_sock(mix.outputs, "Result_Color"), inp)

    def scalar(sock_name, value, scale=None):   # keep a texture map, scaled; or set a plain value
        inp = bsdf.inputs[sock_name]
        if inp.links and scale is not None:
            mul = nt.nodes.new("ShaderNodeMath")
            mul.operation = "MULTIPLY"
            nt.links.new(inp.links[0].from_socket, mul.inputs[0])
            mul.inputs[1].default_value = scale
            nt.links.new(mul.outputs[0], inp)
        else:
            for l in list(inp.links):
                nt.links.remove(l)
            inp.default_value = value

    if kind == "chrome":
        color_into("MIX", tuple(0.75 + 0.25 * c for c in c0[:3]) + (1,), 0.45)
        scalar("Metallic", 1.0)
        scalar("Roughness", 0.15, 0.55)
    elif kind == "glossy":
        color_into("COLOR", c0, 0.75)
        scalar("Metallic", 0.3)
        scalar("Roughness", 0.25, 0.6)
        try:
            bsdf.inputs["Coat Weight"].default_value = 0.6
        except KeyError:
            pass
    else:   # dark_metal / neon_rim
        color_into("MULTIPLY", (0.35, 0.35, 0.38, 1), 1.0)
        scalar("Metallic", 0.9)
    if kind == "neon_rim":
        lw = nt.nodes.new("ShaderNodeLayerWeight")
        lw.inputs["Blend"].default_value = 0.2
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        els = ramp.color_ramp.elements
        cols = [hex_rgb(c) for c in palette]
        while len(els) < len(cols):
            els.new(0.5)
        for i, c in enumerate(cols):
            els[i].position = i / len(cols)
            els[i].color = c
        tc = nt.nodes.new("ShaderNodeTexCoord")   # the palette runs over the model from bottom to top
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(tc.outputs["Generated"], sep.inputs[0])
        nt.links.new(sep.outputs["Z"], ramp.inputs[0])
        strength = nt.nodes.new("ShaderNodeValue")
        strength.name = "STR"
        strength.outputs[0].default_value = 3.0
        edge = nt.nodes.new("ShaderNodeMath")   # only the outline glows, thinly
        edge.operation = "POWER"
        edge.inputs[1].default_value = 6.0
        nt.links.new(lw.outputs["Facing"], edge.inputs[0])
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        nt.links.new(edge.outputs[0], mul.inputs[0])
        nt.links.new(strength.outputs[0], mul.inputs[1])
        for sock, out in (("Emission Color", ramp.outputs["Color"]), ("Emission Strength", mul.outputs[0])):
            for l in list(bsdf.inputs[sock].links):
                nt.links.remove(l)
            nt.links.new(out, bsdf.inputs[sock])
    elif src is not None:
        texture_glow(nt, bsdf, src)
    return m


def texture_glow(nt, bsdf, src):
    """Light the parts of the texture that were glowing in the source picture. Image-to-3D bakes everything into a
    flat colour texture, so the picture's energy lines, eyes and screens come out as dull paint; they are its bright,
    saturated pixels, so those emit their own colour again (strength = node TEXGLOW, set every frame). Brass, rust
    and fur are saturated but darker, chrome highlights bright but grey: neither passes both ramps."""
    if bsdf.inputs["Emission Strength"].links:
        return False
    hsv = nt.nodes.new("ShaderNodeSeparateColor")
    hsv.mode = "HSV"
    nt.links.new(src, hsv.inputs[0])

    def ramp(sock, a, b):
        r = nt.nodes.new("ShaderNodeMapRange")
        r.interpolation_type = "SMOOTHSTEP"
        r.inputs["From Min"].default_value, r.inputs["From Max"].default_value = a, b
        nt.links.new(sock, r.inputs["Value"])
        return r.outputs["Result"]
    mask = nt.nodes.new("ShaderNodeMath")
    mask.operation = "MULTIPLY"
    nt.links.new(ramp(hsv.outputs[1], 0.55, 0.8), mask.inputs[0])   # saturation
    nt.links.new(ramp(hsv.outputs[2], 0.6, 0.9), mask.inputs[1])    # value
    strength = nt.nodes.new("ShaderNodeValue")
    strength.name = "TEXGLOW"
    strength.outputs[0].default_value = 3.0
    mul = nt.nodes.new("ShaderNodeMath")
    mul.operation = "MULTIPLY"
    nt.links.new(mask.outputs[0], mul.inputs[0])
    nt.links.new(strength.outputs[0], mul.inputs[1])
    for l in list(bsdf.inputs["Emission Color"].links):
        nt.links.remove(l)
    nt.links.new(src, bsdf.inputs["Emission Color"])
    nt.links.new(mul.outputs[0], bsdf.inputs["Emission Strength"])
    return True


def project_source(coll, dim, yaw, model_path, kind):
    """Put the picture a generated model was made from back onto its front (models.fit_projection wrote where it
    lies, model.json `proj`): TRELLIS's texture is de-lit, so the picture's glow lines, eyes, screens and exact
    colours were gone. Per vertex: a UV into the picture and a weight = seen from the front (a depth grid over the
    front view, so parts hidden behind others are not painted) x facing the camera. The picture's bright saturated
    pixels glow (node TEXGLOW); "original" also takes its colours and a little of its light on the front. The lead
    swings only +-45 degrees, so the sides and back keep the model's own texture. Returns the materials changed."""
    if kind in ("glow", "neon_rim"):
        return []
    d = Path(model_path).resolve().parent   # absolute: Blender reads relative image paths from the .blend's folder
    try:
        meta = json.loads((d / "model.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    P = meta.get("proj")
    if not P or not (d / "source.png").exists() or int(P.get("yaw", 0)) % 360 != int(yaw or 0) % 360:
        return []
    R = rot_z(math.radians(float(yaw or 0)))
    c = np.array(coll.instance_offset)
    s, cf, cs = float(P["s"]), P["cf"], P["cs"]
    G = 320
    meshes, seen = [], set()
    for o in coll.all_objects:
        if o.type != "MESH" or o.data.name in seen:
            continue
        seen.add(o.data.name)
        me = o.data
        nv = len(me.vertices)
        co, no = np.empty(nv * 3, np.float32), np.empty(nv * 3, np.float32)
        me.vertices.foreach_get("co", co)
        me.vertices.foreach_get("normal", no)
        M = np.array(o.matrix_world)
        f = ((co.reshape(-1, 3).astype(np.float64) @ M[:3, :3].T + M[:3, 3]) - c) @ R.T
        n = (no.reshape(-1, 3).astype(np.float64) @ M[:3, :3].T) @ R.T
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
        px, py = f[:, 0] / dim + 0.5, 0.5 - f[:, 2] / dim
        meshes.append((o, me, f, n, px, py))
    if not meshes:
        return []
    # depth grid: the front-most surface in each cell of the front view (camera on -y)
    zmin = np.full((G, G), np.inf)
    for _, _, f, _, px, py in meshes:
        ix, iy = np.clip((px * G).astype(int), 0, G - 1), np.clip((py * G).astype(int), 0, G - 1)
        np.minimum.at(zmin, (iy, ix), f[:, 1])
    zp = np.pad(zmin, 1, constant_values=np.inf)   # 3x3 minimum: fill the gaps between vertices
    zmin = np.min([zp[1 + a:G + 1 + a, 1 + b:G + 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1)], 0)
    tol = 0.02 * dim
    img = bpy.data.images.load(str(d / "source.png"), check_existing=True)
    for o, me, f, n, px, py in meshes:
        ix, iy = np.clip((px * G).astype(int), 0, G - 1), np.clip((py * G).astype(int), 0, G - 1)
        vis = np.clip(1 - (f[:, 1] - zmin[iy, ix] - tol) / tol, 0, 1)
        facing = np.clip((-n[:, 1] - 0.05) / 0.4, 0, 1)
        sx, sy = cs[0] + (px - cf[0]) * s, cs[1] + (py - cf[1]) * s
        inside = ((sx > 0) & (sx < 1) & (sy > 0) & (sy < 1)).astype(float)
        w = (vis * facing * inside).astype(np.float32)
        at = me.attributes.get("srcw") or me.attributes.new("srcw", "FLOAT", "POINT")
        at.data.foreach_set("value", w)
        uvl = me.uv_layers.get("srcuv") or me.uv_layers.new(name="srcuv", do_init=False)
        vi = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get("vertex_index", vi)
        uvl.data.foreach_set("uv", np.stack([sx[vi], 1 - sy[vi]], 1).astype(np.float32).ravel())
    changed = []
    for o, me, *_ in meshes:
        for m in me.materials:
            if m is None or m in changed or not m.node_tree:
                continue
            nt = m.node_tree
            bsdf = next((x for x in nt.nodes if x.type == "BSDF_PRINCIPLED"), None)
            if bsdf is None:
                continue
            uvn = nt.nodes.new("ShaderNodeUVMap")
            uvn.uv_map = "srcuv"
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image, tex.extension = img, "EXTEND"
            nt.links.new(uvn.outputs["UV"], tex.inputs["Vector"])
            att = nt.nodes.new("ShaderNodeAttribute")
            att.attribute_name = "srcw"
            fac = att.outputs["Fac"]
            col = tex.outputs["Color"]
            if kind == "original":   # the picture's colours on the front
                inp = bsdf.inputs["Base Color"]
                mix = nt.nodes.new("ShaderNodeMix")
                mix.data_type, mix.blend_type = "RGBA", "MIX"
                k75 = nt.nodes.new("ShaderNodeMath")
                k75.operation = "MULTIPLY"
                nt.links.new(fac, k75.inputs[0])
                k75.inputs[1].default_value = 0.8
                nt.links.new(k75.outputs[0], _sock(mix.inputs, "Factor_Float"))
                if inp.links:
                    nt.links.new(inp.links[0].from_socket, _sock(mix.inputs, "A_Color"))
                else:
                    _sock(mix.inputs, "A_Color").default_value = inp.default_value
                nt.links.new(col, _sock(mix.inputs, "B_Color"))
                nt.links.new(_sock(mix.outputs, "Result_Color"), inp)
            hsv = nt.nodes.new("ShaderNodeSeparateColor")
            hsv.mode = "HSV"
            nt.links.new(col, hsv.inputs[0])

            def ramp(sock, a, b):
                r = nt.nodes.new("ShaderNodeMapRange")
                r.interpolation_type = "SMOOTHSTEP"
                r.inputs["From Min"].default_value, r.inputs["From Max"].default_value = a, b
                nt.links.new(sock, r.inputs["Value"])
                return r.outputs["Result"]

            def math_node(op, a, b):
                x = nt.nodes.new("ShaderNodeMath")
                x.operation = op
                for k, v in enumerate((a, b)):
                    if isinstance(v, (int, float)):
                        x.inputs[k].default_value = v
                    else:
                        nt.links.new(v, x.inputs[k])
                return x.outputs[0]
            strength = nt.nodes.get("TEXGLOW")
            if strength is None:
                strength = nt.nodes.new("ShaderNodeValue")
                strength.name = "TEXGLOW"
                strength.outputs[0].default_value = 3.0
            glow = math_node("MULTIPLY", math_node("MULTIPLY", ramp(hsv.outputs[1], 0.45, 0.75),
                                                   ramp(hsv.outputs[2], 0.55, 0.85)), fac)
            em = math_node("MULTIPLY", glow, strength.outputs[0])
            if kind == "original":   # and a little of the picture's own light, so the front reads like it
                em = math_node("ADD", em, math_node("MULTIPLY", fac, 0.25))
            for sock, src in (("Emission Color", col), ("Emission Strength", em)):
                for l in list(bsdf.inputs[sock].links):
                    nt.links.remove(l)
                nt.links.new(src, bsdf.inputs[sock])
            changed.append(m)
    print(f"vj: picture projected onto {Path(model_path).parent.name} ({len(changed)} materials)", flush=True)
    return changed


def world_env(palette, on):
    """Reflections for lit models: the camera keeps seeing the dark background, while reflective surfaces see
    bands of the palette (a neon 'studio'). on=False restores the plain background."""
    w = bpy.context.scene.world
    nt = w.node_tree
    bg, out = nt.nodes.get("Background"), nt.nodes.get("World Output")
    for n in [n for n in nt.nodes if n.name.startswith("VJENV")]:
        nt.nodes.remove(n)
    nt.links.new(bg.outputs[0], out.inputs["Surface"])
    if not on:
        return
    def node(kind, name):
        n = nt.nodes.new(kind)
        n.name = "VJENV" + name
        return n
    tc, sep = node("ShaderNodeTexCoord", "tc"), node("ShaderNodeSeparateXYZ", "sep")
    ramp, env = node("ShaderNodeValToRGB", "ramp"), node("ShaderNodeBackground", "env")
    lp, mix = node("ShaderNodeLightPath", "lp"), node("ShaderNodeMixShader", "mix")
    mr = node("ShaderNodeMapRange", "mr")   # world direction z is -1..1
    mr.inputs["From Min"].default_value = -1.0
    nt.links.new(tc.outputs["Generated"], sep.inputs[0])
    nt.links.new(sep.outputs["Z"], mr.inputs["Value"])
    nt.links.new(mr.outputs[0], ramp.inputs[0])
    els = ramp.color_ramp.elements
    cols = [(0.0, 0.0, 0.0, 1)] + [hex_rgb(c) for c in palette] + [(1.0, 1.0, 1.0, 1)]
    while len(els) < len(cols):
        els.new(0.5)
    for i, c in enumerate(cols):   # dark below the horizon, palette bands above, a bright strip on top
        els[i].position = 0.3 + 0.7 * i / (len(cols) - 1)
        els[i].color = c
    ramp.color_ramp.interpolation = "EASE"
    nt.links.new(ramp.outputs["Color"], env.inputs["Color"])
    env.inputs["Strength"].default_value = 1.6
    nt.links.new(lp.outputs["Is Camera Ray"], mix.inputs[0])
    nt.links.new(env.outputs[0], mix.inputs[1])
    nt.links.new(bg.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])


def add_light(name, kind, color, power, loc, target=(0, 0, 0), size=3.0):
    ld = bpy.data.lights.new(name, kind)
    ld.color = color[:3]
    ld.energy = power
    if kind == "AREA":
        ld.size = size
    elif kind == "SPOT":
        ld.spot_size = 0.9
        ld.spot_blend = 0.6
    ob = link(bpy.data.objects.new(name, ld))
    ob.location = loc
    look_at(ob, target)
    return ob


def rot_z(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def rot_x(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


class Custom(Template):
    """A scene the model composed from layers (see the comment above LIMITS)."""

    def __init__(self, sec, rng):
        super().__init__(sec, rng)
        sc = sec.get("scene") or {}
        self.layers = [dict(L) for L in (sc.get("layers") or [])][:4] or [
            {"element": "points", "layout": "sphere", "count": 5000, "size": 1, "spread": 1, "motion": "spin",
             "motion_speed": 0.5, "color": "all", "glow": 0.6, "react": [{"curve": "kick", "target": "radius",
                                                                          "amount": 0.6}]}]
        self.cam_mode = sc.get("camera") or sec.get("camera") or "orbit"
        self.spec_dir = sec.get("_dir")
        # "show": stage lighting in the dark (cues that change, blackouts between shots, the framing cuts in them)
        self.show_mode = sc.get("lights") == "show"
        self.haze = float(sc.get("haze") or 0)
        self.lit_amt, self.shot, self.set = 1.0, None, None

    def colors(self, L):
        pal, c = self.pal, L.get("color", "all")
        return {"first": pal[:1], "second": pal[1:2] or pal[:1], "last": pal[-1:]}.get(c, pal)

    # -------- build
    def build(self):
        self.cam = camera(28)
        self.kind_cam, self.frame_dist, self.lit, self.light_obs = None, None, False, []
        ext = 4.0
        for i, L in enumerate(self.layers):
            el = L.get("element", "points")
            lo, hi = LIMITS.get(el, (1, 1))
            L["n"] = int(max(lo, min(hi, int(L.get("count") or lo))))
            L["S"] = 6.0 * max(0.3, min(3.0, float(L.get("spread", 1))))
            L["base"] = BASE_GLOW.get(el, 3.0) * (0.4 + 1.2 * max(0.0, min(1.0, float(L.get("glow", 0.6)))))
            L["ms"] = max(0.0, min(2.0, float(L.get("motion_speed", 0.6))))
            L["sz"] = max(0.2, min(3.0, float(L.get("size", 1))))
            getattr(self, "b_" + el, self.b_points)(L, i)
            ext = max(ext, L.get("ext", 0))
            if el == "terrain":
                self.kind_cam = "terrain"
            elif el == "image" and self.kind_cam is None:
                self.kind_cam = "front"
            elif L.get("layout") == "tunnel" and L.get("motion") == "scroll" and self.kind_cam is None:
                self.kind_cam = "fly"
        if self.cam_mode == "fly" and self.kind_cam is None:
            self.kind_cam = "fly"
        self.R = max(8.0, min(40.0, 2.4 * ext + 3))
        frames = [L["frame"] for L in self.layers if L.get("frame")]
        if frames:   # models: frame the largest model layer, near enough that they fill the picture
            self.frame_dist = max([self.frame_dist or 0] + frames)
            self.R = max(frames) * 1.1
        self.show_mode = self.show_mode and any(L.get("lead") and "obs" in L for L in self.layers)
        if self.lit:
            self.show_lights() if self.show_mode else self.lights()
            if self.kind_cam == "fly":   # a lead model stays framed: streaks / rings flow past it instead
                self.kind_cam = None
        # flat layouts on the floor (spiral, grid) are seen from above at an angle, the rest from about eye level
        self.high = any(L.get("layout") in ("spiral", "grid") and L.get("element") in ("points", "cubes", "streaks")
                        for L in self.layers)

    def pts_base(self, L, unit=None):
        lay = L.get("layout", "cloud")
        u = unit if unit is not None else layout_points(lay, L["n"], self.rng)
        if lay == "tunnel":
            P = u * np.array([0.5 * L["S"], 60.0, 0.5 * L["S"]])
            L["ext"] = 0.5 * L["S"]
        else:
            P = u * L["S"]
            L["ext"] = float(np.percentile(np.linalg.norm(P, axis=1), 90))
        L["P0"] = P
        L["dir"] = self.rng.normal(size=P.shape)
        L["ph"] = self.rng.random(len(P)) * 6.283
        return P

    def b_model(self, L, i):
        path = L.get("model_abs")
        if not path or not Path(path).exists():
            print(f"vj: model layer without a file ({path}); using a wireframe", flush=True)
            L["element"] = "wire"
            return self.b_wire(L, i)
        coll, dim = import_model(path, f"model{i}")
        kind = L.get("material") or "original"
        L["texglow"] = []
        if True:   # every look restyles a copy of the model's materials ("original" only gets its glow back)
            pal = self.colors(L)
            flat = None if kind == "original" else                 emit_material(f"m{i}", pal) if kind == "glow" else lit_material(f"m{i}", kind, pal)
            made, used = {}, []   # one restyled copy per original material (models keep their textures)
            for o in coll.all_objects:
                if o.type == "MESH":
                    if not o.data.materials:
                        o.data.materials.append(None)
                    for k in range(len(o.data.materials)):
                        orig = o.data.materials[k]
                        if kind == "glow":
                            mat = flat
                        else:
                            key = orig.name if orig else ""
                            if key not in made:
                                made[key] = restyle_material(orig, f"m{i}_{len(made)}", kind, pal) or flat or orig
                            mat = made[key]
                        o.data.materials[k] = mat
                        if mat is not None and mat not in used:
                            used.append(mat)
                            if mat.node_tree and "TEXGLOW" in mat.node_tree.nodes:
                                L["texglow"].append(mat)
            L["mat"] = used if kind in ("glow", "neon_rim") and used else None
            for m in project_source(coll, dim, L.get("yaw"), path, kind):
                if m not in L["texglow"]:
                    L["texglow"].append(m)
        n, lay = L["n"], L.get("layout", "single")
        one = n == 1 or lay == "single"
        n = 1 if one else n
        each = (3.4 if one else 1.5) * L["sz"] * (L["S"] / 6)   # largest side of one copy
        L["scale"] = each / max(dim, 1e-6)
        R = 0.55 * L["S"] + each * 0.6
        yaw = math.radians(float(L.get("yaw") or 0))
        if one:
            P = np.zeros((1, 3))
        elif lay in ("ring", "wave"):   # a circle facing the camera, like a crown of skulls around the centre
            a = np.arange(n) / n * 2 * math.pi
            P = np.stack([R * np.cos(a), 0 * a, R * np.sin(a)], 1)
        elif lay == "line":
            P = np.stack([np.linspace(-R, R, n), np.zeros(n), np.zeros(n)], 1)
        elif lay == "grid":
            g = int(math.ceil(math.sqrt(n)))
            u = np.linspace(-R, R, g)
            X, Z = np.meshgrid(u, u)
            P = np.stack([X.ravel()[:n], np.zeros(n), Z.ravel()[:n]], 1)
        else:   # sphere / shell / cloud / spiral / helix / tunnel: scattered around, turned every which way
            P = layout_points("shell" if lay == "sphere" else lay, n, self.rng) * R
        L["P0"], L["ph"] = P, self.rng.random(n) * 6.283
        L["dir"] = self.rng.normal(size=P.shape)
        scattered = not one and lay not in ("ring", "wave", "line", "grid")
        L["rot0"] = [tuple(self.rng.random(3) * 6.283) if scattered else (0.0, 0.0, yaw) for _ in range(n)]
        L["obs"] = []
        for k in range(n):
            e = link(bpy.data.objects.new(f"model{i}_{k}", None))
            e.instance_type = "COLLECTION"
            e.instance_collection = coll
            L["obs"].append(e)
        L["ext"] = R + each if not one else each * 0.7
        if one and "lead" not in L and "acts" in L:   # specs written before the flag: only the lead has acts
            L["lead"] = True
        if one and (L.get("acts") or L.get("lead")) and L.get("rig") is not None:
            self.rig_setup(L, i, coll, dim)
        # camera distance that fits this layer (lens 28: the vertical half-angle of a 16:9 frame is ~0.35 rad)
        L["frame"] = (each * 2.0 if one else (R + each * 0.6) * 2.9) * float(L.get("frame_mul") or 1.0)
        L["each"] = each
        self.lit = True

    # -------- the lead performs: jaw, eye lasers, nod, glitch (rig = eyes / mouth marked on the front view)
    def rig_setup(self, L, i, coll, dim):
        """rig: {"eyes": [[px, py], ...], "mouth": [px, py] | None} as fractions of the front view render
        (orthographic, the model's bounding box centre in the middle, its largest side = the picture side, turned
        by yaw). Front space: x right, -y towards the camera, z up, origin at the box centre."""
        rig, acts = L["rig"] or {}, set(L.get("acts") or ())
        R = rot_z(math.radians(float(L.get("yaw") or 0)))
        c = np.array(coll.instance_offset)
        meshes, seen = [], set()
        for o in coll.all_objects:
            if o.type != "MESH" or o.data.name in seen:
                continue
            seen.add(o.data.name)
            me = o.data
            co = np.empty(len(me.vertices) * 3, np.float32)
            me.vertices.foreach_get("co", co)
            M = np.array(o.matrix_world)
            w = co.reshape(-1, 3).astype(np.float64) @ M[:3, :3].T + M[:3, 3]
            meshes.append({"ob": o, "me": me, "Minv": np.linalg.inv(M), "f0": (w - c) @ R.T})
        if not meshes:
            return
        allf = np.concatenate([m["f0"] for m in meshes])

        def surf(px, py):   # a point on the front view -> the front-most surface point there
            x, z = (float(px) - 0.5) * dim, (0.5 - float(py)) * dim
            d = np.hypot(allf[:, 0] - x, allf[:, 2] - z)
            near = d < max(0.025 * dim, d.min() * 1.5)
            return np.array([x, allf[near, 1].min(), z])

        def smooth(x):
            x = np.clip(x, 0, 1)
            return x * x * (3 - 2 * x)
        P = {"R": R, "c": c, "dim": dim, "acts": acts}
        # head size: eyes -> mouth distance (a full figure has a small head; a skull fills the model)
        eyes_z = [(0.5 - float(e[1])) * dim for e in rig.get("eyes") or []]
        mouth_z = (0.5 - float(rig["mouth"][1])) * dim if rig.get("mouth") else None
        h = (np.mean(eyes_z) - mouth_z) if eyes_z and mouth_z is not None else 0.3 * dim
        h = float(np.clip(h, 0.02 * dim, 0.45 * dim))
        if "mouth" in acts and rig.get("mouth"):
            m = surf(*rig["mouth"])
            for mm in meshes:   # below the mouth line, in front of the hinge, fading out down the neck / sideways
                f = mm["f0"]
                dz, dy, dx = m[2] - f[:, 2], f[:, 1] - m[1], np.abs(f[:, 0] - m[0])
                mm["jw"] = (smooth(dz / (0.1 * h)) * (1 - smooth((dz - 0.7 * h) / (0.45 * h)))
                            * (1 - smooth((dy - 0.45 * h) / h)) * (1 - smooth((dx - h) / (0.5 * h))))
            P["hinge"] = (m[1] + 1.1 * h, m[2])
        # the jaw and the glitch are shape keys made once (writing ~350k vertices from Python every frame costs
        # ~1.2 s a frame); each frame only sets their weights
        P["keys"] = {}

        def key(mm, name, f):
            o = mm["ob"]
            if not mm["me"].shape_keys:
                o.shape_key_add(name="Basis", from_mix=False)
            kb = o.shape_key_add(name=name, from_mix=False)
            w = f @ R + c
            loc = w @ mm["Minv"][:3, :3].T + mm["Minv"][:3, 3]
            kb.data.foreach_set("co", loc.astype(np.float32).ravel())
            kb.value = 0.0
            P["keys"].setdefault(name, []).append(kb)
        for mm in meshes:
            if "hinge" in P:   # fully open: the jaw swung down 0.3 rad around the hinge
                yh, zh = P["hinge"]
                f = mm["f0"].copy()
                a = 0.3 * mm["jw"]
                ry, rz = f[:, 1] - yh, f[:, 2] - zh
                f[:, 1], f[:, 2] = yh + ry * np.cos(a) - rz * np.sin(a), zh + ry * np.sin(a) + rz * np.cos(a)
                key(mm, "jaw", f)
            if "glitch" in acts:   # 4 patterns of horizontal slices pushed sideways
                for gk in range(4):
                    bands = np.random.default_rng(gk + 11).uniform(-1, 1, 24)
                    f = mm["f0"].copy()
                    band = np.clip(((f[:, 2] / dim + 0.5) * 24).astype(int), 0, 23)
                    f[:, 0] += bands[band] * 0.05 * dim
                    key(mm, f"glitch{gk}", f)
        if "eyes" in acts and rig.get("eyes"):
            from mathutils import Matrix
            pal = self.colors(L)
            P["eye_mat"] = emit_material(f"eye{i}", pal[-1:], shade=False)
            P["beam_mat"] = emit_material(f"eyebeam{i}", pal[:1], shade=False)
            bpy.ops.mesh.primitive_cylinder_add(vertices=10, radius=max(0.02 * h, 0.0025 * dim), depth=7 * dim)
            tmp = bpy.context.active_object
            beam_me = tmp.data
            beam_me.transform(Matrix.Translation((0, 0, 3.5 * dim)))   # origin at the eye, along +Z
            beam_me.materials.append(P["beam_mat"])
            bpy.data.objects.remove(tmp, do_unlink=True)
            P["eyes"] = []
            for k, e in enumerate(rig["eyes"][:2]):
                E = surf(*e) + np.array([0, -0.01 * dim, 0])
                local = R.T @ E   # child of the instance empty: its space is the collection's, before the yaw
                g = ico(f"eyeglow{i}_{k}", 0.11 * h, 2, P["eye_mat"])
                b = link(bpy.data.objects.new(f"eyebeam{i}_{k}", beam_me))
                for ob in (g, b):
                    ob.parent = L["obs"][0]
                    ob.location = tuple(local)
                P["eyes"].append((g, b, -1 if k == 0 else 1))   # the left eye fires to the left
        if L.get("lead"):
            self.body_keys(L, P, meshes, allf, surf, smooth, key, rig, dim)
        L["perf"] = P

    def body_keys(self, L, P, meshes, allf, surf, smooth, key, rig, dim):
        """The lead's body language (any model, no rig needed): 'lean' bends it sideways from the ground up (it
        sways to the beat; the key goes -1..1), 'head' turns the part around the eyes (head, trunk, snout) down
        around a pivot behind them, so the head bangs on the hits while the body stays: one rigid block nodding
        looked like a statue."""
        z0, z1 = allf[:, 2].min(), allf[:, 2].max()
        P["half_h"] = (z1 - z0) / 2
        for mm in meshes:
            f = mm["f0"].copy()
            hn = (f[:, 2] - z0) / max(z1 - z0, 1e-6)
            f[:, 0] += 0.07 * dim * hn * hn
            key(mm, "lean", f)
        for kb in P["keys"]["lean"]:
            kb.slider_min = -1.0
        eyes = [surf(*e) for e in (rig.get("eyes") or [])[:2]]
        if not eyes:
            return
        E = np.mean(eyes, 0)
        sep = float(np.clip(np.linalg.norm(eyes[0] - eyes[1]) if len(eyes) == 2 else 0.2 * dim, 0.08 * dim, 0.35 * dim))
        yp, zp = E[1] + 1.1 * sep, E[2] + 0.2 * sep   # the neck: behind and a little above the eyes
        P["head_pt"] = E
        for mm in meshes:
            f = mm["f0"]
            dy, dz, dx = f[:, 1] - yp, f[:, 2] - E[2], np.abs(f[:, 0] - E[0])
            w = ((1 - smooth((dy + 0.2 * sep) / (0.6 * sep)))          # in front of the neck
                 * (1 - smooth((dx - 1.2 * sep) / (0.5 * sep)))         # not the shoulders
                 * (1 - smooth((dz - 1.0 * sep) / (0.5 * sep)))         # up to the top of the head
                 * (1 - smooth((-dz - 2.4 * sep) / (0.8 * sep))))       # down the trunk / jaw
            a = 0.32 * w
            g = f.copy()
            ry, rz = f[:, 1] - yp, f[:, 2] - zp
            g[:, 1], g[:, 2] = yp + ry * np.cos(a) - rz * np.sin(a), zp + ry * np.sin(a) + rz * np.cos(a)
            key(mm, "head", g)

    def rig_update(self, L, t, v, ph):
        P = L.get("perf")
        if not P:
            return
        k, acts = self.k, P["acts"]
        mv = self.move_now(v, acts)
        if P["keys"].get("lean"):
            # grooves: a sway over two beats (left on 1, right on 3), bigger when it's loud
            amp = min(1.0, 0.25 + 0.35 * v["level"] + 0.4 * v["loud"]) * (0.5 + 0.5 * k)
            for kb in P["keys"]["lean"]:
                kb.value = amp * math.sin(2 * math.pi * (v["phase"] * 2 - 0.25))
        if P["keys"].get("head"):
            # the head dips on every beat; on the hits given to "nod" (and the first hit of a loud bar) it bangs
            bang = self.move_now(v, list(acts) + ["nod"])["nod"]
            for kb in P["keys"]["head"]:
                kb.value = min(1.0, (0.25 + 0.3 * v["level"]) * v["beat"] + 1.1 * bang)
        for kb in P["keys"].get("jaw", ()):   # sings the syllables; on a loud hit given to the mouth it snaps open
            kb.value = min(1.0, 0.95 * v["voice"] + mv["mouth"])
        g = mv["glitch"]
        for gk in range(4):   # one slice pattern per hit
            for kb in P["keys"].get(f"glitch{gk}", ()):
                kb.value = g if int(v["hitno"]) % 4 == gk else 0.0
        if P.get("eyes"):
            # embers when quiet, powering up before the drop, blazing on the hits; the beams only fire in bursts
            fire = min(1.6, 0.12 + 0.9 * v["build"] + 0.35 * v["loud"] + 1.1 * mv["eyes"] + 0.6 * v["drop"])
            beam = max(mv["eyes"], v["drop"], 1.0 if (v["build"] > 0.55 and v["beat"] > 0.6) else 0.0)
            set_strength(P["eye_mat"], 2 + 18 * fire)
            set_strength(P["beam_mat"], 3 + 12 * fire)
            from mathutils import Vector
            for g_ob, b_ob, side in P["eyes"]:
                d = np.array([side * (0.45 + 0.3 * math.sin(ph * 0.7)), -1.0, -0.25 + 0.15 * math.sin(ph * 0.45 + side)])
                dl = P["R"].T @ d
                b_ob.rotation_euler = Vector(tuple(dl)).to_track_quat("Z", "Y").to_euler()
                on = 1.0 if beam > 0.15 else 0.0
                b_ob.scale = (1 + 0.6 * fire, 1 + 0.6 * fire, on * (0.5 + 0.5 * min(1.0, beam)))
                gs = 1 + 0.6 * fire
                g_ob.scale = (gs, gs, gs)

    @staticmethod
    def move_now(v, acts):
        """Which move is firing now and how hard (0..1). Loud sections: every hit (kick / snare) goes to one of the
        row's moves, picked by the hit's number; the first hit of a bar fires them all. Elsewhere only a soft nod
        on the kick. Stateless: everything comes from the curves at this frame."""
        out = dict.fromkeys(("mouth", "eyes", "nod", "glitch"), 0.0)
        acts = [a for a in out if a in (acts or ())]   # a fixed order (acts may be a set)
        if not acts:
            return out
        if v["loud"] < 0.5:
            out["nod"] = 0.35 * v["kick"]
            return out
        pick = acts[int((int(v["hitno"]) * 2654435761) % 4294967296) % len(acts)]
        out[pick] = v["hit"]
        for a in acts:
            out[a] = max(out[a], v["bighit"])
        out["nod"] = max(out["nod"], 0.5 * v["kick"])
        return out

    def lights(self):
        """Colour rim lights behind the models, a soft key in front, a top light; brightness follows the music."""
        pal = [hex_rgb(c) for c in self.pal]
        e = max(4.0, self.R / 2.4)
        self.light_obs = [
            (add_light("rimL", "AREA", pal[0], 900 * e / 4, (-1.4 * e, 1.3 * e, 0.5 * e), size=2.5 * e / 4), 1.0),
            (add_light("rimR", "AREA", pal[1 % len(pal)], 900 * e / 4, (1.4 * e, 1.3 * e, 0.3 * e),
                       size=2.5 * e / 4), 1.0),
            (add_light("key", "AREA", (1, 1, 1, 1), 450 * e / 4, (0.4 * e, -1.8 * e, 0.6 * e), size=4 * e / 4), 0.3),
            (add_light("top", "SPOT", pal[-1], 1500 * e / 4, (0, 0.2 * e, 2.2 * e)), 0.6),
        ]
        for ob, _ in self.light_obs:
            ob["base"] = ob.data.energy
        world_env(self.pal, True)
        sc = bpy.context.scene
        sc.eevee.use_shadows = False   # nothing on the black background takes a shadow; they halve the speed
        try:
            sc.eevee.use_raytracing = True
            sc.eevee.ray_tracing_options.resolution_scale = "2"
        except (AttributeError, TypeError):
            pass

    # -------- stage lighting show (scene "lights": "show"): the same scene, the light changes, cuts in the dark
    # Cues: which lights burn (power, colour: palette index or "w" white). Quiet parts use the soft ones.
    CUES = {
        "silhouette": {"back": (1.0, 0), "rimL": (0.45, 1), "rimR": (0.45, 2)},
        "top": {"top": (1.0, "w"), "back": (0.2, 0)},
        "slashL": {"sideL": (1.0, 0), "rimR": (0.3, 1)},
        "slashR": {"sideR": (1.0, 1), "rimL": (0.3, 0)},
        "under": {"under": (1.0, 2), "back": (0.35, 0)},
        "split": {"sideL": (0.85, 0), "sideR": (0.85, 1)},
        "scan": {"scan": (1.0, "w"), "rimL": (0.25, 0), "rimR": (0.25, 1)},
    }
    CUES_CALM = ("silhouette", "top", "slashL", "slashR", "scan", "under")
    # with the stage set (the dark stage): moving heads on the truss and washes on the back wall
    CUES_SET = {
        "beams": {"heads": (1.0, "w"), "back": (0.25, 0)},
        "beams_col": {"heads": (1.0, 0), "wash": (0.35, 1)},
        "wash": {"wash": (1.0, 0), "top": (0.3, "w")},
        "wash_split": {"wash": (1.0, "alt"), "back": (0.4, 2)},
        "pin": {"top": (0.7, "w")},
    }
    CUES_SET_CALM = ("beams", "wash", "pin", "silhouette", "slashL", "slashR", "wash_split")
    FULL = {"back": (0.6, 0), "rimL": (0.6, 1), "rimR": (0.6, 2), "top": (0.6, "w"), "sideL": (0.5, 0),
            "sideR": (0.5, 1), "key": (0.4, "w")}
    # Framings (distance x frame distance, angle from the front, camera height x distance, aim at the head)
    FRAMINGS = {"wide": (1.35, 0.0, 0.05, False), "three_q": (1.0, 0.5, 0.12, False), "close": (0.62, 0.18, 0.04, True),
                "low": (0.95, 0.22, -0.4, False), "high": (1.05, 0.28, 0.55, False), "extreme": (0.42, 0.0, 0.0, True),
                "profile": (0.85, 0.95, 0.05, True)}
    FR_CALM = ("wide", "three_q", "low", "close", "high")
    FR_SET = {"room": (1.9, 0.0, 0.12, False), "room_side": (1.7, 0.55, 0.25, False)}   # the whole stage

    def show_lights(self):
        pal = [hex_rgb(c) for c in self.pal]
        self.show_pal = pal
        e = max(4.0, self.R / 2.4)
        p = (e / 4) ** 2
        def spot(name, loc, size, blend, power, target=(0, 0, 0)):
            ob = add_light(name, "SPOT", (1, 1, 1, 1), power * p, loc, target)
            ob.data.spot_size, ob.data.spot_blend = size, blend
            return ob
        S = {
            "back": spot("back", (0, 1.7 * e, 0.5 * e), 0.8, 0.4, 5000),
            "rimL": add_light("rimL", "AREA", pal[0], 1300 * p, (-1.4 * e, 1.3 * e, 0.5 * e), size=0.6 * e),
            "rimR": add_light("rimR", "AREA", pal[1 % len(pal)], 1300 * p, (1.4 * e, 1.3 * e, 0.3 * e), size=0.6 * e),
            "top": spot("top", (0, 0.15 * e, 2.4 * e), 0.55, 0.25, 9000),
            "sideL": spot("sideL", (-2.3 * e, -0.3 * e, 0.25 * e), 0.45, 0.15, 9000),
            "sideR": spot("sideR", (2.3 * e, -0.3 * e, 0.25 * e), 0.45, 0.15, 9000),
            "under": spot("under", (0, -1.3 * e, -1.9 * e), 0.6, 0.3, 7000),
            "scan": spot("scan", (0, -1.6 * e, 1.7 * e), 0.22, 0.08, 14000),
            "key": add_light("key", "AREA", (1, 1, 1, 1), 900 * p, (0.4 * e, -1.8 * e, 0.6 * e), size=e),
        }
        for ob in S.values():
            ob["base"] = ob.data.energy
        self.show_obs, self.show_e = S, e
        world_env(self.pal, True)
        sc = bpy.context.scene
        sc.eevee.use_shadows = False
        try:
            sc.eevee.use_raytracing = True
            sc.eevee.ray_tracing_options.resolution_scale = "2"
        except (AttributeError, TypeError):
            pass
        self.set = None
        if self.haze > 0:
            self.build_set(S, e, p, pal)

    def build_set(self, S, e, p, pal):
        """The dark stage: a glossy black floor under the lead, a ribbed back wall, a truss overhead with moving
        heads, wash lights at the foot of the wall, all in a haze that shows the beams (the world does not light
        the haze: its strength is 0 for everything but the camera's background)."""
        lead = next(L for L in self.layers if L.get("lead") and "obs" in L)
        each = lead.get("each", 3.4)
        perf = lead.get("perf") or {}
        half = perf["half_h"] * lead["scale"] if "half_h" in perf else 0.5 * each
        zf = -half * 1.12 - 0.08 * each          # the floor, just under the lead (heads hover a little)
        zt = zf + 2.7 * each                      # the truss
        yw = 2.3 * each                           # the back wall
        def box(name, loc, dims, mat):
            bpy.ops.mesh.primitive_cube_add(size=1)
            ob = bpy.context.active_object
            ob.name, ob.location, ob.scale = name, loc, dims
            ob.data.materials.append(mat)
            return ob
        def surface(name, col, rough, metal=0.0):
            m = bpy.data.materials.new(name)
            m.use_nodes = True
            b = m.node_tree.nodes.get("Principled BSDF")
            b.inputs["Base Color"].default_value = col
            b.inputs["Roughness"].default_value = rough
            b.inputs["Metallic"].default_value = metal
            return m
        floor_m = surface("set_floor", (0.01, 0.01, 0.012, 1), 0.42)
        wall_m = surface("set_wall", (0.05, 0.05, 0.055, 1), 0.75)
        truss_m = surface("set_truss", (0.25, 0.25, 0.27, 1), 0.35, 1.0)
        box("floor", (0, 0, zf - 0.05), (16 * each, 16 * each, 0.1), floor_m)
        box("wall", (0, yw + 0.1, zf + 4 * each), (16 * each, 0.2, 8 * each), wall_m)
        for k in range(-6, 7):   # ribs on the wall: the washes paint stripes
            box(f"rib{k}", (k * 0.55 * each, yw - 0.12 * each, zf + 4 * each), (0.12 * each, 0.25 * each, 8 * each), wall_m)
        for y in (-0.6 * each, 0.9 * each):   # truss beams across, and two side towers
            box(f"truss{y:.1f}", (0, y, zt), (7 * each, 0.12 * each, 0.12 * each), truss_m)
        for x in (-3.3 * each, 3.3 * each):
            box(f"tower{x:.1f}", (x, 0.15 * each, (zf + zt) / 2), (0.12 * each, 0.12 * each, zt - zf), truss_m)
        heads, washes = [], []
        for k, x in enumerate((-2.1, -0.7, 0.7, 2.1)):
            ob = add_light(f"head{k}", "SPOT", (1, 1, 1, 1), 60000 * p, (x * each, 0.9 * each, zt - 0.15 * each),
                           (x * each * 0.5, 0, zf))
            ob.data.spot_size, ob.data.spot_blend = 0.16, 0.12
            ob.data.shadow_soft_size = 0.02 * each
            box(f"fixture{k}", ob.location, (0.18 * each, 0.18 * each, 0.22 * each), truss_m)
            heads.append(ob)
        for k, x in enumerate((-2.4, -0.8, 0.8, 2.4)):
            ob = add_light(f"wash{k}", "SPOT", (1, 1, 1, 1), 9000 * p, (x * each, yw - 0.9 * each, zf + 0.1),
                           (x * each, yw, zf + 3.5 * each))
            ob.data.spot_size, ob.data.spot_blend = 0.9, 0.5
            washes.append(ob)
        for k, ob in enumerate(heads + washes):
            ob["base"] = ob.data.energy
            S[ob.name] = ob
        self.set = {"heads": heads, "washes": washes, "zf": zf, "zt": zt, "each": each}
        bpy.ops.mesh.primitive_cube_add(size=1)
        fog = bpy.context.active_object
        fog.name = "haze"
        fog.location = (0, 0, (zf + zt) / 2)
        fog.scale = (14 * each, 14 * each, (zt - zf) * 1.6)
        m = bpy.data.materials.new("haze")
        m.use_nodes = True
        nt = m.node_tree
        for nd in list(nt.nodes):
            if nd.type != "OUTPUT_MATERIAL":
                nt.nodes.remove(nd)
        vol = nt.nodes.new("ShaderNodeVolumePrincipled")
        vol.inputs["Density"].default_value = 0.07 * self.haze / each
        out = next(nd for nd in nt.nodes if nd.type == "OUTPUT_MATERIAL")
        nt.links.new(vol.outputs[0], out.inputs["Volume"])
        fog.data.materials.append(m)
        sc = bpy.context.scene
        try:
            sc.eevee.volumetric_end = 30 * each
            sc.eevee.volumetric_tile_size = "8"
            sc.eevee.volumetric_samples = 64
        except (AttributeError, TypeError):
            pass

    @staticmethod
    def _h(x):
        return int((int(x) * 2654435761 + 12345) % 4294967296)

    def shot_state(self, t, v):
        """Stateless from the curves: the shot (2 bars when loud, 4 when quiet, counted from the section start),
        how much light there is now (0 in the blackout at the end of every shot, fading up after), the cue and
        the framing. The framing changes at the shot boundary, inside the blackout."""
        if not hasattr(self, "bar0"):
            n = len(CV["bar"])
            self.bar0 = int(CV["bar"][min(n - 1, max(0, round(self.sec["start"] * FPS)))])
            self.bar1 = int(CV["bar"][min(n - 1, max(0, round(self.sec["end"] * FPS) - 1))]) + 1
        loud = v["loud"] > 0.5
        Lb = 2 if loud else 4
        bar = int(v["bar"])
        rel = max(0, bar - self.bar0)
        idx = rel // Lb
        start = self.bar0 + idx * Lb
        end = min(start + Lb, self.bar1)
        pos = bar + min(v["phase"], 0.999)
        left = end - pos   # bars until the shot ends
        since = pos - start
        blk = 0.125 if loud else 0.25        # half a beat / a beat of darkness
        fade = 0.05 if loud else 0.3        # loud: lights slam on, quiet: they come up
        out = min(1.0, max(0.0, (left - blk) / 0.04))
        lit = out * min(1.0, since / fade) if since >= 0 else 1.0
        if self.sec["start"] < 0.01 and t < 0.5:   # the very start of the song
            lit = min(lit, t / 0.5)
        if v["build"] > 0.85:   # the last beat before the drop: everything off except the eyes
            lit = 0.0
        lit = max(lit, min(1.0, v["drop"] * 2))
        key = (self.bar0 * 7 + idx) * 3 + Lb
        if self.set:
            cues = list(self.CUES_SET) + ["silhouette", "slashL", "slashR", "split", "scan"] if loud else list(self.CUES_SET_CALM)
        else:
            cues = list(self.CUES) if loud else list(self.CUES_CALM)
        cue = cues[self._h(key * 11 + (bar if loud else 0)) % len(cues)]   # loud: a new look every bar
        hz = any("head_z" in L for L in self.layers)
        table = dict(self.FRAMINGS, **(self.FR_SET if self.set else {}))
        frs = list(self.FRAMINGS if loud else self.FR_CALM) + (list(self.FR_SET) if self.set else [])
        frs = [f for f in frs if hz or not table[f][3]]
        fr = frs[self._h(key * 5 + 3) % len(frs)]
        if idx == 0:   # a section opens on the whole lead (with the set: the whole stage)
            fr = "room" if self.set else "wide"
        side = 1 if self._h(key * 13) % 2 else -1
        off = (0.0, 0.0, -0.22, 0.22)[self._h(key * 17) % 4] if fr in ("wide", "three_q", "low", "high") else 0.0
        self.shot = {"idx": idx, "lit": lit, "cue": cue, "fr": fr, "frv": table[fr], "side": side, "off": off, "loud": loud,
                     "prog": since / max(1e-3, end - start), "yaw": 0.25 * side * (self._h(key * 19) % 3 - 1)}
        self.lit_amt = lit
        return self.shot

    def show_update(self, t, v):
        s, S, k = self.shot, self.show_obs, self.k
        cue = dict(self.CUES.get(s["cue"]) or self.CUES_SET[s["cue"]])
        if s["loud"] and v["bighit"] > 0.05 or v["drop"] > 0.05:
            w = max(v["bighit"], v["drop"])   # the first hit of a bar / the drop: every light at once
            for n_, (pw, c) in self.FULL.items():
                p0 = cue.get(n_, (0.0, c))[0]
                cue[n_] = (max(p0, pw * w * 1.4), cue.get(n_, (0, c))[1])
        pal = self.show_pal
        swell = (0.55 + 0.35 * v["level"] + 0.25 * v["loud"]) * (1 + (0.9 * k * v["hit"] if s["loud"] else 0.3 * v["kick"]))
        if self.set:   # the lead stays the centrepiece: a pin spot from above and thin rims under every look
            for n_, (pw_, c_) in (("top", (0.55, "w")), ("rimL", (0.35, 0)), ("rimR", (0.35, 1))):
                if cue.get(n_, (0,))[0] < pw_:
                    cue[n_] = (pw_, c_)
        if self.haze <= 0:   # glowing surroundings compete with the lead: stronger lights, rims always on
            swell *= 1.8
            for n_, c_ in (("rimL", 0), ("rimR", 1)):
                cue[n_] = (max(cue.get(n_, (0, c_))[0], 0.4), cue.get(n_, (0, c_))[1])
        for name, ob in S.items():
            grp = "heads" if name.startswith("head") else "wash" if name.startswith("wash") else name
            pw, c = cue.get(grp, (0.0, 0))
            if c == "alt":   # washes in alternating colours
                c = int(name[-1])
            if name == "key" and s["loud"] and v["snare"] > 0.6:   # snare: a white strobe from the front
                pw = max(pw, 0.8 * v["snare"])
            ob.data.energy = ob["base"] * pw * swell * s["lit"]
            if pw > 0:
                ob.data.color = (1, 1, 1) if c == "w" else pal[(c + (int(v["hitno"]) if s["loud"] else s["idx"])) % len(pal)][:3]
        if self.set:   # the moving heads swing their beams over the stage: slow when quiet, on the beat when loud
            each, zf = self.set["each"], self.set["zf"]
            for k_, ob in enumerate(self.set["heads"]):
                if ob.data.energy <= 0:
                    continue
                sgn = 1 if k_ % 2 else -1
                if s["loud"]:
                    a = math.sin(2 * math.pi * (v["phase"] * 2 + 0.25 * k_)) * sgn
                    form = s["idx"] + int(v["bar"])
                else:
                    a = math.sin(t * 0.6 * self.speed + k_ * 1.3) * sgn
                    form = s["idx"]
                hx = ob.location[0]
                if form % 3 == 0:     # fan out from the centre
                    tx, ty = hx * 1.6 + 1.2 * each * a, -0.8 * each
                elif form % 3 == 1:   # cross over the lead
                    tx, ty = -hx * 0.9 + 0.8 * each * a, 0.3 * each
                else:                 # straight down, sweeping front to back
                    tx, ty = hx, -1.2 * each + 1.4 * each * a
                look_at(ob, (tx, ty, zf))
        if S["scan"].data.energy > 0:   # the scanner sweeps across the lead, back and forth over two beats
            e = self.show_e
            x = 0.55 * e * math.sin(2 * math.pi * (v["phase"] * 2))
            look_at(S["scan"], (x, 0, 0.15 * e * math.cos(2 * math.pi * v["phase"])))
        env = bpy.context.scene.world.node_tree.nodes.get("VJENVenv")
        if env:   # reflections go dark with the lights
            # dimmer than the plain lit scenes: the stage lights shape the lead, reflections only add a sheen
            # (the dark stage only; dark_metal / neon_rim in the other surroundings need their reflections)
            # with the set: no world light at all (it would light the whole haze); the lights do the reflections
            env.inputs["Strength"].default_value = 0.0 if self.set else (0.45 if self.haze > 0 else 1.6) * s["lit"]

    def u_model(self, L, t, v, rc, ph):
        if L["element"] != "model" or "obs" not in L:
            return getattr(self, "u_" + L["element"])(L, t, v, rc, ph)
        m, k = L.get("motion", "spin"), self.k
        n = len(L["obs"])
        P = L["P0"] * (1 + 0.35 * rc["radius"] + 0.12 * k * v["kick"])
        if n > 1 and m in ("spin", "tumble") and L.get("layout") in ("ring", "wave"):
            a = ph * 0.15   # the crown turns as a whole
            c, s_ = math.cos(a), math.sin(a)
            P = np.stack([P[:, 0] * c - P[:, 2] * s_, P[:, 1], P[:, 0] * s_ + P[:, 2] * c], 1)
        bob = (0.25 if m == "float" else 0.0) + 0.4 * rc["height"]
        sc = L["scale"] * (1 + 0.35 * rc["size"] + 0.15 * k * v["kick"])
        if m == "breathe":
            sc *= 1 + 0.06 * math.sin(ph * 2)
        for j, ob in enumerate(L["obs"]):
            x, y, z = P[j]
            z += bob * math.sin(L["ph"][j] + ph * 1.5) * L["S"] / 6
            if rc["jitter"]:
                x += 0.05 * rc["jitter"] * math.sin(t * 37 + j)
                z += 0.05 * rc["jitter"] * math.cos(t * 41 + j)
            if self.show_mode and self.shot and L.get("lead") and n == 1:   # placed in the frame per shot
                x += self.shot["off"] * 0.643 * (self.frame_dist or self.R) * self.shot["frv"][0]
            ob.location = (x, y, z)
            r0 = L["rot0"][j]
            if self.show_mode and self.shot and L.get("lead") and n == 1:
                r0 = (r0[0], r0[1], r0[2] + self.shot["yaw"])
            if m == "spin":
                # models have a front: a lone one swings +-45 degrees instead of showing its back (tumble turns fully)
                ob.rotation_euler = (r0[0], r0[1], r0[2] + (0.8 * math.sin(ph * 0.3) if n == 1 else 0.25 * math.sin(ph + j)))
            elif m == "tumble":
                ob.rotation_euler = (r0[0] + ph * 0.2, r0[1] + ph * 0.13, r0[2] + ph * 0.3)
            elif m == "float":
                ob.rotation_euler = (r0[0] + 0.12 * math.sin(ph + j), r0[1], r0[2] + 0.2 * math.sin(ph * 0.7 + j))
            else:
                ob.rotation_euler = r0
            perf = L.get("perf") or {}
            head = bool(perf.get("keys", {}).get("head"))
            if "nod" in (L.get("acts") or ()) and n == 1:   # on top of the motion's rotation (set fresh above)
                rx, ry, rz = ob.rotation_euler
                nod = self.move_now(v, L.get("acts") or [])["nod"]   # a hard headbang on its hits when loud
                # with a head key the head does most of the banging and the body only follows
                ob.rotation_euler = (rx + (0.08 if head else 0.22) * k * nod
                                     + 0.03 * v["loud"] * math.sin(2 * math.pi * v["phase"] * 4), ry, rz)
            if "half_h" in perf and n == 1:
                # squash on the kick, stretch back up; the feet stay on the same line (stomp on a bar's first hit)
                q = min(1.0, k * v["kick"] + 0.6 * v["bighit"])
                sz, sxy = sc * (1 - 0.07 * q), sc * (1 + 0.035 * q)
                x, y, z = ob.location
                ob.location = (x, y, z - (sc - sz) * perf["half_h"] - 0.03 * L["S"] / 6 * v["bighit"])
                ob.scale = (sxy, sxy, sz)
                L["head_z"] = ob.location[2] + perf.get("head_pt", (0, 0, 0))[2] * sz
            else:
                ob.scale = (sc, sc, sc)
        self.rig_update(L, t, v, ph)

    def b_points(self, L, i, child=None):
        L["mat"] = emit_material(f"m{i}", self.colors(L), facet=L.get("element") == "cubes")
        if child is None:
            child = ico(f"dot{i}", 0.03 * L["sz"], 1, L["mat"])
        L["child"], L["cs"] = child, tuple(child.scale)
        self.pts_base(L)
        L["ob"] = point_instancer(f"pts{i}", L["n"], child)

    def b_cubes(self, L, i):
        L["mat"] = emit_material(f"m{i}", self.colors(L), facet=True)
        bpy.ops.mesh.primitive_cube_add(size=0.25 * L["sz"])
        c = bpy.context.active_object
        c.data.materials.append(L["mat"])
        self.b_points(L, i, c)
        L["mat"] = c.data.materials[0]

    def b_streaks(self, L, i):
        L["mat"] = emit_material(f"m{i}", self.colors(L), mode="depth" if L.get("layout") == "tunnel" else "random")
        bpy.ops.mesh.primitive_cube_add(size=1)
        c = bpy.context.active_object
        c.data.materials.append(L["mat"])
        c.scale = (0.03 * L["sz"], 0.9 * L["sz"], 0.03 * L["sz"])
        self.b_points(L, i, c)
        L["mat"] = c.data.materials[0]

    def b_rings(self, L, i):
        L["mat"] = emit_material(f"m{i}", self.colors(L), mode="depth" if L.get("layout") == "tunnel" else "random")
        n, lay = L["n"], L.get("layout", "sphere")
        if lay == "tunnel":
            P = np.stack([0 * np.arange(n), -np.arange(n) * 60.0 / n, 0 * np.arange(n)], 1)
            major = 0.5 * L["S"]
            L["P0"], L["ext"] = P, major
        else:
            P = self.pts_base(L)
            major = 0.18 * L["S"] * L["sz"]
        L["dir"] = self.rng.normal(size=P.shape)
        L["ph"] = self.rng.random(n) * 6.283
        sides = int(self.rng.choice([4, 6, 64]))
        L["obs"], L["rot0"] = [], []
        for k in range(n):
            bpy.ops.mesh.primitive_torus_add(major_radius=major, minor_radius=0.045 * L["sz"], major_segments=sides,
                                             minor_segments=6)
            ob = bpy.context.active_object
            ob.data.materials.append(L["mat"])
            L["obs"].append(ob)
            L["rot0"].append((math.pi / 2, 0, 0) if lay in ("tunnel",) + FLAT else
                             tuple(self.rng.random(3) * 6.283))

    def b_wire(self, L, i):
        L["mat"] = emit_material(f"m{i}", self.colors(L))
        shape, r = L.get("shape", "icosa"), 1.4 * L["sz"] * L["S"] / 6
        if shape == "cube":
            bpy.ops.mesh.primitive_cube_add(size=1.6 * r)
        elif shape == "torus":
            bpy.ops.mesh.primitive_torus_add(major_radius=r, minor_radius=0.35 * r, major_segments=32,
                                             minor_segments=12)
        elif shape == "sphere":
            bpy.ops.mesh.primitive_uv_sphere_add(radius=r, segments=24, ring_count=12)
        else:
            bpy.ops.mesh.primitive_ico_sphere_add(radius=r, subdivisions=1 if shape == "icosa" else 2)
        ob = bpy.context.active_object
        ob.data.materials.append(L["mat"])
        wf = ob.modifiers.new("wf", "WIREFRAME")
        wf.thickness = 0.04 * max(1.0, r / 2)
        L["ob"], L["ext"] = ob, r * 1.2

    def b_beams(self, L, i):
        from mathutils import Matrix
        L["mat"] = emit_material(f"m{i}", self.colors(L))
        n = L["n"]
        bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=0.035 * L["sz"], depth=80)
        tmp = bpy.context.active_object
        me = tmp.data
        me.transform(Matrix.Translation((0, 0, 40)))
        me.materials.append(L["mat"])
        bpy.data.objects.remove(tmp, do_unlink=True)
        L["xs"] = np.linspace(-13, 13, n) * L["S"] / 6
        L["obs"] = []
        for k, x in enumerate(L["xs"]):
            ob = link(bpy.data.objects.new(f"beam{i}_{k}", me))
            ob.location = (x, float(L.get("y") or 0), -7)   # y > 0: behind a lead model
            L["obs"].append(ob)
        L["ext"] = 10

    def b_terrain(self, L, i):
        t = Terrain(self.sec, self.rng)
        t.pal = self.colors(L)
        nx, ny, sp = t.NX, t.NY, t.SP
        xs = (np.arange(nx) - (nx - 1) / 2) * sp
        X, Y = np.meshgrid(xs, -np.arange(ny) * sp)
        L["x"], L["y"] = X.ravel(), Y.ravel()
        faces = [(j * nx + k, j * nx + k + 1, (j + 1) * nx + k + 1, (j + 1) * nx + k)
                 for j in range(ny - 1) for k in range(nx - 1)]
        L["mat"] = emit_material(f"m{i}", self.colors(L), mode="attr", attr="h", shade=False)
        L["ob"] = mesh_object(f"terr{i}", np.stack([L["x"], L["y"], 0 * L["x"]], 1), faces, L["mat"])
        L["ob"].modifiers.new("wf", "WIREFRAME").thickness = 0.05
        L["attr"] = L["ob"].data.attributes.new("h", "FLOAT", "POINT")
        solid = link(bpy.data.objects.new(f"terr_solid{i}", L["ob"].data))
        solid.material_slots[0].link = "OBJECT"
        solid.material_slots[0].material = emit_material(f"ground{i}", ["#000000"])
        set_strength(solid.material_slots[0].material, 0.0)
        L["solid"] = solid
        r = self.rng
        L["waves"] = [(r.uniform(0.1, 0.3) * r.choice([-1, 1]), r.uniform(0.06, 0.2), r.uniform(0, 6.283), a)
                      for a in (1.0, 0.6, 0.35, 0.2)]
        L["fade"] = np.clip((L["y"] + (ny - 1) * sp) / 26, 0, 1)
        L["mask"] = np.clip((np.abs(L["x"]) - 3.5) / 9, 0, 1) ** 1.3
        L["ext"] = 10

    def b_trail(self, L, i):
        """Spectrum-history tunnel behind the centre (see TrailMesh); a lead model stands at its mouth."""
        R = 0.44 * L["S"] * L["sz"]
        L["mat"] = trail_material(f"m{i}", self.colors(L), grey=0.16)   # the model lights are strong
        L["tm"] = TrailMesh(f"trail{i}", L.get("shape") or "circle", R, rings=80, nb=48, lag=2, spacing=0.105 * R,
                            mat=L["mat"], y0=0.35 * R, spin=0.35, height=0.8)
        L["R"], L["ext"] = R, 1.6 * R
        self.lit = True   # grey blocks need the lights
        self.trail_R = R

    def u_trail(self, L, t, v, rc, ph):
        L["tm"].update(int(round(t * FPS)), self.k)

    def b_floor(self, L, i):
        z = -1.35 * getattr(self, "trail_R", 0.42 * L["S"])
        L["fl"] = LedFloor(f"led{i}", z, 4.5 * L["S"], 0.1 * L["S"], ["#ffffff"] + self.colors(L)[:1],
                           y0=-3.0 * L["S"])
        L["mat"] = L["fl"].mat

    def u_floor(self, L, t, v, rc, ph):
        fi = int(round(t * FPS))
        L["fl"].update(fi, v, self.k, fi * 0.03 * L["S"])

    def b_sun(self, L, i):
        far = any(x.get("element") == "terrain" for x in self.layers)
        R = (17.0 if far else 4.5) * L["sz"]
        cy, cz, nb = (-80.0, 4.0, 22) if far else (6.0 + 1.5 * R, 0.0, 16)   # behind the centre (cameras sit on -Y)
        verts, faces, zs_all = [], [], []
        band = 2 * R / nb
        for j in range(nb):
            z0 = -R + j * band + 1e-3
            z1 = z0 + band
            zm = (z0 + z1) / 2
            if zm < R * 0.3:
                z1 -= band * min(0.8, 0.15 + 0.6 * (R * 0.3 - zm) / R)
            zs = np.linspace(z0, z1, 5)
            w = np.sqrt(np.maximum(R * R - zs * zs, 0))
            ring = [(w[k], zs[k]) for k in range(5)] + [(-w[k], zs[k]) for k in reversed(range(5))]
            faces.append(tuple(range(len(verts), len(verts) + len(ring))))
            verts += [(x, cy, z + cz) for x, z in ring]
            zs_all += [z for _, z in ring]
        L["mat"] = emit_material(f"m{i}", list(reversed(self.colors(L))), mode="attr", attr="h", shade=False)
        L["ob"] = mesh_object(f"sun{i}", verts, faces, L["mat"])
        a = L["ob"].data.attributes.new("h", "FLOAT", "POINT")
        a.data.foreach_set("value", (0.45 + 0.55 * (np.array(zs_all) + R) / (2 * R)).astype(np.float32))
        L["ext"] = 0 if far else R

    def b_bars(self, L, i):
        nb, radial = L["n"], L.get("layout", "ring") not in ("line", "grid", "wave")
        L["radial"] = radial
        L["mat"] = emit_material(f"m{i}", self.colors(L), mode="attr", attr="h", shade=False)
        verts, faces = [], []
        if radial:
            L["R0"] = 0.55 * L["S"]
            ang = np.arange(nb) / nb * 2 * math.pi
            w = math.pi / nb * 0.55
            for k, a in enumerate(ang):
                for da in (-w, w, w, -w):
                    verts.append((math.cos(a + da), 0.0, math.sin(a + da)))
                faces.append(tuple(range(4 * k, 4 * k + 4)))
            u = np.abs(((ang - math.pi / 2 + math.pi) % (2 * math.pi)) - math.pi) / math.pi
        else:
            W = 2.2 * L["S"]
            xs = np.linspace(-W / 2, W / 2, nb)
            hw = W / nb * 0.35
            for k, x in enumerate(xs):
                verts += [(x - hw, 0, 0), (x + hw, 0, 0), (x + hw, 0, 1), (x - hw, 0, 1)]
                faces.append(tuple(range(4 * k, 4 * k + 4)))
            u = np.abs(xs) / (W / 2)
        L["unit"] = np.array(verts)
        L["outer"] = np.tile([0, 0, 1, 1], nb).astype(bool)
        L["wb"], L["wv"], L["wh"] = (np.exp(-(u / 0.3) ** 2), np.exp(-((u - 0.5) / 0.22) ** 2),
                                     np.exp(-((u - 1) / 0.3) ** 2))
        L["phb"] = self.rng.random(nb) * 6.283
        L["ob"] = mesh_object(f"bars{i}", verts, faces, L["mat"])
        L["attr"] = L["ob"].data.attributes.new("h", "FLOAT", "POINT")
        L["ext"] = L["S"] * 1.2

    def b_image(self, L, i):
        path = L.get("image_abs")
        if not path or not Path(path).exists():
            print(f"vj: image layer without a picture ({path}); using points", flush=True)
            L["element"] = "points"
            return self.b_points(L, i)
        img = bpy.data.images.load(path)
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)[:, :, :3]   # rows bottom to top
        grid = max(16000, min(60000, 3 * L["n"]))   # samples over the whole picture; the black ones are dropped
        cols = max(8, int(math.sqrt(grid * w / h)))
        rows = max(8, int(grid / cols))
        ys = ((np.arange(rows) + 0.5) / rows * h).astype(int)
        xs = ((np.arange(cols) + 0.5) / cols * w).astype(int)
        C = px[ys][:, xs].reshape(-1, 3)
        lum = C @ np.array([0.2126, 0.7152, 0.0722])
        Hd = 9.0 * L["S"] / 6
        Wd = Hd * w / h
        gx, gz = np.meshgrid((np.arange(cols) + 0.5) / cols - 0.5, (np.arange(rows) + 0.5) / rows - 0.5)
        keep = lum > 0.03   # black pixels add nothing
        L["C"], L["lum"] = C[keep], lum[keep]
        P = np.stack([gx.ravel()[keep] * Wd, 0 * lum[keep], gz.ravel()[keep] * Hd], 1)
        if len(P):   # centre the subject, not the canvas
            wgt = lum[keep] / lum[keep].sum()
            P[:, 0] -= float(wgt @ P[:, 0])
            P[:, 2] -= 0.5 * float(wgt @ P[:, 2])
        n = len(P)
        q = 0.5 * Wd / cols * 0.9 * L["sz"]
        L["corner"] = np.array([[-q, 0, -q], [q, 0, -q], [q, 0, q], [-q, 0, q]])
        L["P0"], L["n"] = P, n
        L["dir"] = self.rng.normal(size=(n, 3))
        L["scatter"] = P + L["dir"] * 9
        L["ph"] = self.rng.random(n) * 6.283
        faces = [(4 * k, 4 * k + 1, 4 * k + 2, 4 * k + 3) for k in range(n)]
        L["mat"] = image_material(f"img{i}")
        L["ob"] = mesh_object(f"image{i}", np.repeat(P, 4, 0) + np.tile(L["corner"], (n, 1)), faces, L["mat"])
        lin = np.where(L["C"] <= 0.04045, L["C"] / 12.92, ((L["C"] + 0.055) / 1.055) ** 2.4)
        ca = L["ob"].data.color_attributes.new("col", "FLOAT_COLOR", "POINT")
        ca.data.foreach_set("color", np.repeat(np.hstack([lin, np.ones((n, 1))]), 4, 0).astype(np.float32).ravel())
        L["ext"] = max(Wd, Hd) * 0.6
        self.frame_dist = max(Wd * 0.85, Hd * 1.45)   # the picture fills the frame (lens 28)
        print(f"vj: image layer {Path(path).name}: {n} tiles ({cols}x{rows})", flush=True)

    # -------- update
    def react(self, L, v):
        out = dict.fromkeys(("size", "glow", "radius", "speed", "height", "jitter"), 0.0)
        for r in L.get("react") or []:
            if r.get("target") in out and r.get("curve") in v:
                out[r["target"]] += float(r.get("amount", 0.5)) * v[r["curve"]]
        return out

    def phase(self, L, t, v):
        """Motion phase: time, plus how much the 'speed' bindings pushed it (running sums: stateless)."""
        ph = t
        for r in L.get("react") or []:
            if r.get("target") == "speed" and r.get("curve") in v:
                ph += 2.0 * float(r.get("amount", 0.5)) * v["c" + r["curve"]]
        return ph * L["ms"] * self.speed

    def move(self, L, P, t, v, rc, ph):
        k, m = self.k, L.get("motion", "spin")
        P = P * (1 + 0.5 * rc["radius"] + 0.25 * k * v["kick"])
        if m == "spin":
            P = P @ rot_z(ph * 0.3).T
        elif m == "tumble":
            P = P @ (rot_z(ph * 0.3) @ rot_x(ph * 0.17)).T
        elif m == "breathe":
            P = P * (1 + 0.15 * math.sin(ph * 2))
        elif m == "scroll":
            y0, y1 = (P[:, 1].min(), P[:, 1].max())
            span = max(y1 - y0, 20.0)
            P = P.copy()
            P[:, 1] = y1 - ((y1 - P[:, 1] - ph * 8) % span)
        if m == "float" or rc["height"]:
            amp = (0.15 if m == "float" else 0) * L["S"] / 6 + 0.3 * rc["height"] * L["S"] / 6
            P = P + np.stack([0 * P[:, 0], 0 * P[:, 0],
                              amp * np.sin(L["ph"] + ph * 2 + 0.3 * P[:, 0])], 1) * (1 if m == "float" else 2)
        if rc["jitter"]:
            P = P + np.random.default_rng(int(t * 1000)).normal(size=P.shape) * 0.08 * rc["jitter"] * L["S"] / 6
        return P

    def update(self, t, v):
        k = self.k
        if self.show_mode:
            self.shot_state(t, v)
        dk = self.lit_amt   # 1 unless the light show is in a blackout
        for L in self.layers:
            rc = self.react(L, v)
            ph = self.phase(L, t, v)
            getattr(self, "u_" + L["element"], self.u_points)(L, t, v, rc, ph)
            for m in L.get("texglow") or ():   # the model's own lights pulse with the music
                m.node_tree.nodes["TEXGLOW"].outputs[0].default_value = (
                    3.5 + 3.0 * v["level"] + 4.0 * k * v["hit"] + 6.0 * v["drop"]) * dk
            if L["element"] == "model" and L.get("mat") is None:
                continue
            if L["element"] == "image":   # the picture's own colours: keep it from blowing out to white
                base = L["base"] * (1 + 0.25 * v["level"] + 0.5 * rc["glow"] + 0.35 * k * v["kick"])
            else:
                base = L["base"] * (1 + 0.6 * v["level"] + 2.0 * rc["glow"] + k * v["kick"])
            if L.get("mat"):
                set_strength(L["mat"], base * (dk if L.get("lead") or not self.show_mode else 0.03 + 0.97 * dk))
        if self.show_mode:
            self.show_update(t, v)
            return self.camera_update(t, v)
        pal = [hex_rgb(c) for c in self.pal]
        for j, (ob, react) in enumerate(self.light_obs):   # the lights hit with the kick and swell with the level
            ob.data.energy = ob["base"] * (0.5 + 0.4 * v["level"] + 0.4 * v["loud"]
                                           + react * (0.6 + 1.2 * v["loud"]) * k * v["hit"])
            if react >= 1.0 and len(pal) > 1:   # coloured rims: a new colour pair on every hit when it's loud
                c = pal[(j + (int(v["hitno"]) if v["loud"] > 0.5 else 0)) % len(pal)]
                ob.data.color = c[:3]
        self.camera_update(t, v)

    def u_points(self, L, t, v, rc, ph):
        write_points(L["ob"], self.move(L, L["P0"], t, v, rc, ph))
        s = 1 + 1.5 * rc["size"] + 0.3 * self.k * v["kick"]
        L["child"].scale = tuple(c * s for c in L["cs"])

    u_cubes = u_streaks = u_points

    def u_rings(self, L, t, v, rc, ph):
        P = self.move(L, L["P0"], t, v, rc, ph) if L.get("layout") != "tunnel" else None
        if P is None:
            n, P = len(L["obs"]), L["P0"].copy()
            span = 60.0
            P[:, 1] = -((-L["P0"][:, 1] - ph * 8) % span) - 2
        s = 1 + 0.6 * rc["size"] + 0.15 * self.k * v["kick"]
        for k, ob in enumerate(L["obs"]):
            ob.location = P[k]
            r0 = L["rot0"][k]
            spin = ph * 0.4 * (1 if k % 2 else -1) if L.get("motion") in ("spin", "tumble") else 0.0
            ob.rotation_euler = (r0[0], r0[1] + spin, r0[2] + (ph * 0.2 if L.get("motion") == "tumble" else 0))
            ob.scale = (s, s, s)

    def u_wire(self, L, t, v, rc, ph):
        m, ob = L.get("motion", "spin"), L["ob"]
        if m in ("spin", "tumble", "scroll", "float"):
            ob.rotation_euler = (ph * (0.25 if m == "tumble" else 0.05), ph * 0.13, ph * 0.3)
        s = (1 + 0.5 * rc["size"] + 0.3 * rc["radius"] + 0.2 * self.k * v["kick"]) * (
            1 + 0.12 * math.sin(ph * 2) if m == "breathe" else 1)
        ob.scale = (s, s, s)
        ob.location = (0, 0, 0.3 * math.sin(ph) if m == "float" else 0)

    def u_beams(self, L, t, v, rc, ph):
        n, beat = len(L["obs"]), int(v["beatno"])
        form = int(v["bar"]) % 4 if L.get("motion") != "still" else 0
        sweep = math.sin(2 * math.pi * v["phase"])
        for k, ob in enumerate(L["obs"]):
            x, u = L["xs"][k], k / max(1, n - 1) - 0.5
            ry = (u * 1.6 + 0.25 * sweep, 0.55 * math.sin(ph * 1.3 + k * 0.25),
                  (0.45 + 0.15 * sweep) * (1 if k % 2 else -1), math.atan2(-x, 18 + 6 * sweep))[form]
            on = v["level"] > 0.2 or (k + beat) % 2 == 0
            sc = (1.0 + 1.2 * rc["size"] + 0.8 * self.k * v["kick"]) if on else 0.0
            ob.rotation_euler = (0.35 * math.sin(ph * 0.6 + k * 0.7), ry, 0)
            ob.scale = (sc, sc, 1.0 if on else 0.0)

    def u_terrain(self, L, t, v, rc, ph):
        k = self.k
        d = ph * 5 + self.speed * (6 * v["clevel"] + 10 * k * v["ckick"])
        off = d % 1.0
        L["ob"].location.y = off
        L["solid"].location = (0, off, -0.08)
        u = L["y"] + off - d
        h = sum(a * np.sin(fx * L["x"] + fy * u + p) for fx, fy, p, a in L["waves"]) / 2.15
        h = ((h + 1) / 2) ** 2.2 * 8 * L["sz"] * L["mask"] * (0.6 + 0.9 * v["bass"] + 0.5 * k * v["kick"]
                                                             + rc["height"])
        L["ob"].data.vertices.foreach_set("co", np.stack([L["x"], L["y"], h], 1).astype(np.float32).ravel())
        L["attr"].data.foreach_set("value", ((0.35 + 0.65 * np.clip(h / 6, 0, 1)) * L["fade"]).astype(np.float32))
        L["ob"].data.update()

    def u_sun(self, L, t, v, rc, ph):
        s = 1 + 0.15 * rc["size"] + (0.05 * math.sin(ph) if L.get("motion") == "breathe" else 0)
        L["ob"].scale = (s, 1, s)

    def u_bars(self, L, t, v, rc, ph):
        k, nb = self.k, L["n"]
        val = (v["bass"] * L["wb"] + v["vocal"] * L["wv"] + 1.2 * v["high"] * L["wh"]
               + 0.3 * v["level"] * (0.5 + 0.5 * np.sin(t * 7 * self.speed + L["phb"]))
               + 0.5 * k * v["kick"] * L["wb"]) * (1 + rc["height"] + rc["size"])
        ln = 0.15 + 0.7 * L["S"] * np.clip(val, 0, 1.4)
        ln4 = np.repeat(ln, 4)
        if L["radial"]:
            rad = np.where(L["outer"], L["R0"] + ln4, L["R0"])
            a = ph * 0.08 if L.get("motion") in ("spin", "tumble") else 0.0
            c, s = math.cos(a), math.sin(a)
            x = L["unit"][:, 0] * c - L["unit"][:, 2] * s
            z = L["unit"][:, 0] * s + L["unit"][:, 2] * c
            co = np.stack([x * rad, 0 * x, z * rad], 1)
        else:
            co = L["unit"].copy()
            co[:, 2] = np.where(L["outer"], ln4, 0) - 0.35 * L["S"]
        L["ob"].data.vertices.foreach_set("co", co.astype(np.float32).ravel())
        L["attr"].data.foreach_set("value", np.where(L["outer"], np.clip(ln4 / (0.7 * L["S"]), 0.25, 1), 0.2)
                                   .astype(np.float32))
        L["ob"].data.update()

    def u_image(self, L, t, v, rc, ph):
        if L["element"] != "image" or "corner" not in L:
            return self.u_points(L, t, v, rc, ph)
        k, m = self.k, L.get("motion", "float")
        P = L["P0"].copy()
        depth = (0.6 + 2.5 * v["bass"] * 0.5 + 2 * rc["height"]) * L["S"] / 6
        P[:, 1] = -L["lum"] * depth
        if m == "float":
            P[:, 1] += 0.35 * np.sin(0.45 * P[:, 0] + 0.3 * P[:, 2] + ph * 2) * L["S"] / 6
        elif m == "breathe":
            P *= 1 + 0.05 * math.sin(ph * 2)
        elif m in ("spin", "tumble"):
            P = P @ rot_z(0.25 * math.sin(ph * 0.4)).T
        boom = 0.9 * rc["radius"] + 0.35 * k * v["kick"]
        P = P + L["dir"] * boom * (0.4 + L["lum"])[:, None] * L["S"] / 6
        if rc["jitter"]:
            P = P + np.random.default_rng(int(t * 1000)).normal(size=P.shape) * 0.06 * rc["jitter"]
        a = min(1.0, max(0.0, (t - self.sec["start"]) / 1.6))   # the picture assembles at the section start
        a = a * a * (3 - 2 * a)
        if a < 1:
            P = L["scatter"] * (1 - a) + P * a
        s = 1 + 0.8 * rc["size"]
        verts = np.repeat(P, 4, 0) + np.tile(L["corner"] * s, (len(P), 1))
        L["ob"].data.vertices.foreach_set("co", verts.astype(np.float32).ravel())
        L["ob"].data.update()

    def camera_update(self, t, v):
        kc, cam = self.kind_cam, self.cam
        if kc == "terrain":
            s, k = self.speed, self.k
            x = {"orbit": 3.0, "drift": 1.2, "push": 0.4}.get(self.cam_mode, 1.2) * math.sin(t * 0.13 * s)
            shake = 0.06 * k * v["kick"]
            cam.data.lens = 24
            cam.location = (x + shake * math.sin(t * 40), 3.0, 2.2 + 0.8 * math.sin(t * 0.09 * s))
            look_at(cam, (0.3 * x, -60, 4.0))
        elif kc == "fly":
            cam.data.lens = 22
            cam.location = (0, 2, 0)
            roll = 0.25 * math.sin(t * 0.21 * self.speed) + 0.06 * self.k * v["kick"] * math.sin(t * 31)
            cam.rotation_euler = (math.pi / 2, roll, math.pi)
        elif kc == "front" or self.cam_mode == "front":
            self.move_front(cam, t, v, self.frame_dist or self.R * 1.25, 0.0)
        elif self.lit and self.show_mode and self.shot:
            # one framing per shot (it changes in the blackout), a slow push in during it, a punch on loud hits
            sh = self.shot
            dm, ang, hgt, head = sh["frv"]
            d = (self.frame_dist or self.R) * dm * (1.0 - 0.08 * sh["prog"])
            if sh["loud"]:
                d *= 1 - 0.05 * self.k * v["hit"]
            a = sh["side"] * ang + 0.04 * math.sin(t * 0.3 * self.speed)
            hz = next((L["head_z"] for L in self.layers if "head_z" in L), 0.0)
            aim = (0.0, 0.0, 0.8 * hz if head else 0.0)
            z = aim[2] + d * hgt + 0.02 * d * math.sin(t * 0.5)
            if self.set:   # never under the stage floor
                z = max(z, self.set["zf"] + 0.3 * self.set["each"])
            cam.location = (d * math.sin(a), -d * math.cos(a), z)
            look_at(cam, aim)
        elif self.lit:   # models have a front: swing in an arc before them instead of circling round their backs
            s, d = self.speed, self.frame_dist or self.R
            amp = {"orbit": 0.6, "drift": 0.3, "push": 0.15}.get(self.cam_mode, 0.3)
            a = amp * math.sin(t * 0.11 * s)
            if self.cam_mode == "push":
                d *= 1.25 - 0.3 * (0.5 + 0.5 * math.sin(t * 0.05 * s))
            d *= 1 - 0.03 * self.k * v["kick"]
            aim = (0, 0, 0)
            hz = next((L["head_z"] for L in self.layers if "head_z" in L), None)
            if v["loud"] > 0.5 and hz is not None:
                # loud: the framing jumps with the music, two bars wide / two bars on the head (picked per bar
                # pair, so it reads as cuts), and the camera punches in a little on every hit
                close = int((int(v["bar"]) // 2 * 2654435761) % 4294967296) % 3 == 0
                if close:
                    d *= 0.6
                    aim = (0, 0, 0.8 * hz)
                d *= 1 - 0.06 * self.k * v["hit"]
            cam.location = (d * math.sin(a), -d * math.cos(a), aim[2] + d * 0.12 * math.sin(t * 0.07 * s))
            look_at(cam, aim)
        else:
            self.move_camera(cam, t, v, self.R * (0.8 if self.high else 1), (0.65 if self.high else 0.15) * self.R)


class LightShow(Template):
    """Club light show in a pseudo-3D room: the backdrop is one picture turned into a depth mesh
    (scripts/vj_backdrop.py, MoGe), dark until the lights hit it. Banks of beam fixtures around the room (a fan
    at the foot of the back wall, a truss row overhead, columns on both side walls), blinders at the stage front,
    a pin spot on the back wall's centrepiece, colour washes on the side walls and the windows glowing from behind.
    Every frame is computed from the curves (no state): each bar picks a look (which banks fire, in which pattern:
    chase, mirror, alternate, random, all), each step (a beat when quiet, an eighth when loud) fires the pattern's
    fixtures with a sharp attack and a decay back to black. The first hit of a loud bar fires every bank, snares
    strobe the blinders, the build strobes faster and faster and goes black on its last beat, the drop is a white
    flash. The camera holds a framing per shot (4 bars quiet, 2 loud) and cuts at shot boundaries in a short
    blackout; inside a shot it drifts a little (the mesh gives real parallax for small moves)."""

    BANKS = ("back", "truss", "sideL", "sideR", "blind", "pin", "wash", "win")
    # looks: which banks fire together (sideL + sideR count as one group). Few at a time: quiet sections one,
    # loud sections at most two; everything only on the drop
    LOOKS_CALM = (("pin",), ("win",), ("back",), ("wash",), ("sideL", "sideR"), ("truss",))
    LOOKS_MID = (("back",), ("sideL", "sideR"), ("truss",), ("wash",), ("win", "pin"), ("back", "pin"))
    LOOKS_LOUD = (("back", "truss"), ("sideL", "sideR"), ("back", "wash"), ("truss", "blind"), ("back", "pin"),
                  ("win", "truss"), ("sideL", "sideR", "pin"), ("truss",))
    PATTERNS = ("chase", "pingpong", "mirror", "outin", "alt", "rand")
    PAT_CALM = ("chase", "pingpong", "mirror", "outin")
    FRAMES = {   # name: (camera position as (x / half width, y / depth, z / height), aim, lens multiplier)
        "wide": ((0.0, 0.0, 0.0), "ahead", 1.06),
        "push": ((0.0, 0.08, 0.0), "ahead", 1.2),
        "left": ((-0.08, 0.05, 0.0), "stage", 1.2),
        "right": ((0.08, 0.05, 0.0), "stage", 1.2),
        "focus": ((0.0, 0.0, 0.0), "focus", 1.8),
        "stage": ((0.0, 0.05, 0.0), "stage", 1.35),
    }
    # close-ups zoom more than they move: moving into the depth mesh shows its stretched edges, and every step
    # forward or zoom enlarges the picture (the texture is 4x, so up to ~2x stays sharp on a 1080p frame)
    FR_CALM = ("wide", "push", "focus", "stage")

    def build(self):
        S = self.sec
        path = S.get("backdrop_abs")
        if not path or not Path(path).exists():
            raise SystemExit(f"lightshow: backdrop mesh missing: {path}")
        self.haze = float(S.get("haze", 1.0))
        # the room: the picture's depth mesh, lit by the fixtures only
        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=path)
        room = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
        co = []
        for o in room:
            a = np.zeros(len(o.data.vertices) * 3)
            o.data.vertices.foreach_get("co", a)
            M = np.array(o.matrix_world)
            co.append(a.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3])
            self.room_material(o)
        co = np.concatenate(co)
        y = co[:, 1]
        F, C = np.percentile(co[:, 2], 2), np.percentile(co[:, 2], 97)
        far = y > np.percentile(y, 40)
        Wx = max(abs(np.percentile(co[far, 0], 3)), abs(np.percentile(co[far, 0], 97)))
        mid = np.abs(co[:, 0]) < 0.3 * Wx
        D = np.percentile(y[mid], 85)
        H = C - F
        self.geo = {"F": F, "C": C, "D": D, "W": Wx, "H": H}
        self.fov = 2 * math.atan(np.percentile(np.abs(co[:, 0] / np.maximum(y, 1e-3)), 99.5))
        self.focus = (0.0, D, min(max(0.0, F + 0.3 * H), F + 0.75 * H))   # the back wall at eye level
        self.stage = (0.0, 0.85 * D, F + 0.15 * H)
        u = H / 20.0   # fixture scale: a lens of ~0.35 m in a 7 m high hall
        pal = [hex_rgb(c)[:3] for c in self.pal] or [(1, 0.2, 0.3)]
        self.pal3 = pal
        self.fx = {b: [] for b in self.BANKS}

        def fixture(bank, loc, aim, power, size, blend, lens_r, color, vol=1.0):
            ld = bpy.data.lights.new(f"{bank}{len(self.fx[bank])}", "SPOT")
            ld.energy, ld.spot_size, ld.spot_blend = power, size, blend
            ld.shadow_soft_size = 0.05 * u
            ld.color = color
            try:
                ld.volume_factor = vol
            except AttributeError:
                pass
            ob = link(bpy.data.objects.new(ld.name, ld))
            ob.location = loc
            look_at(ob, aim)
            lens = None
            if lens_r > 0:   # the fixture itself: a black can with a glowing lens facing where it points
                m = bpy.data.materials.new(ld.name + "_lens")
                m.use_nodes = True
                nt = m.node_tree
                for nd in list(nt.nodes):
                    if nd.type != "OUTPUT_MATERIAL":
                        nt.nodes.remove(nd)
                em = nt.nodes.new("ShaderNodeEmission")
                em.inputs["Color"].default_value = (*color, 1)
                em.inputs["Strength"].default_value = 0.0
                nt.links.new(em.outputs[0], next(nd for nd in nt.nodes if nd.type == "OUTPUT_MATERIAL").inputs[0])
                bpy.ops.mesh.primitive_cylinder_add(vertices=20, radius=lens_r * 0.9, depth=lens_r * 0.8)
                can = bpy.context.active_object
                can.name = ld.name + "_can"
                can.data.materials.append(self.can_mat)
                can.parent = ob
                can.location = (0, 0, lens_r * 0.45)   # behind the lens (a spot shines down its -Z)
                bpy.ops.mesh.primitive_circle_add(vertices=20, radius=lens_r * 0.82, fill_type="NGON")
                lens = bpy.context.active_object
                lens.name = ld.name + "_lens"
                lens.data.materials.append(m)
                lens.parent = ob
                lens.location = (0, 0, -0.02 * lens_r)
                lens.rotation_euler = (math.pi, 0, 0)   # facing the beam direction
                lens = em
            self.fx[bank].append({"ob": ob, "base": power, "lens": lens, "aim": np.array(aim, float),
                                  "loc": np.array(loc, float), "color": color})

        self.can_mat = bpy.data.materials.new("can")
        self.can_mat.use_nodes = True
        b = self.can_mat.node_tree.nodes.get("Principled BSDF")
        b.inputs["Base Color"].default_value = (0.01, 0.01, 0.01, 1)
        b.inputs["Roughness"].default_value = 0.4
        P = 8.0e4 * (H / 18.0) ** 2   # spot power for this room size
        # the fixtures are never seen (no lenses / cans): only what they hit lights up, plus a thin beam in the haze
        for i in range(6):   # uplights at the foot of the back wall: colour stripes up the wall and the windows
            x = (i / 5 * 2 - 1) * 0.8 * Wx
            fixture("back", (x, 0.9 * D, F + 0.05 * H), (x * 1.1, D, F + 0.75 * H), 12 * P, 0.55, 0.5, 0.0,
                    pal[0], 0.0)
        for i in range(6):   # downlights from the roof: pools on the floor and the stage
            x = (i / 5 * 2 - 1) * 0.6 * Wx
            yy = (0.45 + 0.4 * (i % 3) / 2) * D
            fixture("truss", (x, yy, C - 0.05 * H), (x * 0.8, yy, F), 10 * P, 0.6, 0.35, 0.0,
                    pal[1 % len(pal)], 0.45)
        for side, bank in ((-1, "sideL"), (1, "sideR")):   # light raking the pillars of each side wall
            for i in range(5):
                yy = (0.3 + 0.15 * i) * D
                fixture(bank, (-side * 0.1 * Wx, yy - 0.05 * D, F + 0.1 * H), (side * Wx, yy, F + 0.5 * H), 12 * P,
                        0.45, 0.4, 0.0, pal[2 % len(pal)], 0.0)
        for x in (-0.3, 0.3):   # strobe: white floods from behind the camera, the whole room flashes
            fixture("blind", (x * Wx, 0.02 * D, C - 0.1 * H), (x * Wx * 0.5, 0.75 * D, F + 0.3 * H), 12 * P, 1.6,
                    0.4, 0.0, (1.0, 0.95, 0.9), 0.03)
        fixture("pin", (0.0, 0.25 * D, C - 0.05 * H), self.focus, 6.0 * P, 0.16, 0.25, 0.0, (1, 1, 1), 1.0)
        for side in (-1, 1):   # colour floods from the front corners across the whole hall
            fixture("wash", (side * 0.6 * Wx, 0.08 * D, F + 0.3 * H), (-side * 0.5 * Wx, 0.9 * D, F + 0.4 * H),
                    9 * P, 1.4, 0.6, 0.0, pal[0], 0.03)
        for x in (-0.45, 0.0, 0.45):   # light through the windows: beams from the back wall towards the audience
            fixture("win", (x * Wx, 0.99 * D, F + 0.55 * H), (x * Wx * 0.6, 0.0, F + 0.05 * H), 0.8 * P, 0.22, 0.3,
                    0.0, (0.75, 0.85, 1.0), 1.0)
        # bounce fill: a wide soft flood from above the camera, no beam
        fd = bpy.data.lights.new("fill", "SPOT")
        fd.spot_size, fd.spot_blend, fd.energy = 1.9, 1.0, 0.0
        try:
            fd.volume_factor = 0.0
        except AttributeError:
            pass
        self.fill = link(bpy.data.objects.new("fill", fd))
        self.fill.location = (0.0, -0.05 * D, C - 0.1 * H)
        look_at(self.fill, (0.0, 0.7 * D, F + 0.3 * H))
        self.fill_base = 2.0 * P
        # haze for the beams
        bpy.ops.mesh.primitive_cube_add(size=1)
        fog = bpy.context.active_object
        fog.name = "haze"
        fog.location = (0, D / 2, (F + C) / 2)
        fog.scale = (2.4 * Wx, 1.15 * D, H * 1.1)
        m = bpy.data.materials.new("haze")
        m.use_nodes = True
        nt = m.node_tree
        for nd in list(nt.nodes):
            if nd.type != "OUTPUT_MATERIAL":
                nt.nodes.remove(nd)
        vol = nt.nodes.new("ShaderNodeVolumePrincipled")
        vol.inputs["Density"].default_value = 0.008 * self.haze * 18.0 / H
        nt.links.new(vol.outputs[0], next(nd for nd in nt.nodes if nd.type == "OUTPUT_MATERIAL").inputs["Volume"])
        fog.data.materials.append(m)
        sc = bpy.context.scene
        sc.eevee.use_shadows = False
        try:
            sc.eevee.volumetric_end = 1.3 * D
            sc.eevee.volumetric_tile_size = "4"
            sc.eevee.volumetric_samples = 96
        except (AttributeError, TypeError):
            pass
        self.cam = camera()
        self.cam.data.sensor_fit = "HORIZONTAL"
        self.cam.data.angle = self.fov
        self.lens0 = self.cam.data.lens
        self.cam.data.clip_end = 3 * D
        n_ = len(CV["bar"])
        self.bar0 = int(CV["bar"][min(n_ - 1, max(0, round(S["start"] * FPS)))])
        ph = CV["phase"]
        d = np.diff(ph)
        d = d[(d > 0) & (d < 0.5)]
        self.bar_s = 1.0 / (float(np.median(d)) * FPS) if len(d) else 2.0

    def room_material(self, o):
        """The picture as the surface colour (rough, no gloss); bright parts of the far wall above the floor (the
        windows, in a hall picture) also glow from behind, with the strength in the value node WIN."""
        src = next((m for m in o.data.materials if m and m.use_nodes), None)
        img = None
        if src:
            img = next((nd.image for nd in src.node_tree.nodes if nd.type == "TEX_IMAGE" and nd.image), None)
        m = bpy.data.materials.new("room")
        m.use_nodes = True
        nt = m.node_tree
        b = nt.nodes.get("Principled BSDF")
        b.inputs["Roughness"].default_value = 0.85
        try:
            b.inputs["Specular IOR Level"].default_value = 0.2
        except KeyError:
            pass
        self.win_val = nt.nodes.new("ShaderNodeValue")
        self.win_val.name = "WIN"
        self.win_val.outputs[0].default_value = 0.0
        self.win_col = nt.nodes.new("ShaderNodeRGB")
        self.win_col.outputs[0].default_value = (0.75, 0.85, 1.0, 1)
        if img:
            tex = nt.nodes.new("ShaderNodeTexImage")
            tex.image = img
            nt.links.new(tex.outputs["Color"], b.inputs["Base Color"])
            # window mask: bright pixels (luminance 0.72 -> 0.92) of surfaces far from the camera, above the floor
            bw = nt.nodes.new("ShaderNodeRGBToBW")
            nt.links.new(tex.outputs["Color"], bw.inputs[0])
            mr = nt.nodes.new("ShaderNodeMapRange")
            # relative to this picture: only its brightest few percent glow (windows are the brightest thing in a
            # hall picture; a white room has no windows and must not glow all over)
            lo, hi = 0.72, 0.92
            try:
                px = np.zeros(img.size[0] * img.size[1] * 4, dtype=np.float32)
                img.pixels.foreach_get(px)
                lum = (px.reshape(-1, 4)[::7, :3] @ np.array([0.2126, 0.7152, 0.0722], np.float32))
                lo = max(lo, float(np.percentile(lum, 90)))
                hi = max(lo + 0.06, float(np.percentile(lum, 99)))
            except Exception as e:
                print(f"vj: window mask from defaults ({e})", flush=True)
            mr.inputs["From Min"].default_value, mr.inputs["From Max"].default_value = lo, hi
            nt.links.new(bw.outputs[0], mr.inputs["Value"])
            self.mask_nodes = (nt, mr)
            # the sharp texture: the picture upscaled 4x (vj_backdrop.py); the mesh's own texture is the 1664 px
            # picture, which push-ins and close framings enlarge 1.5-2.5x on a 1080p frame (soft, smeared)
            hi = Path(self.sec.get("backdrop_abs") or "").parent / "image_hi.jpg"
            if hi.is_file():
                try:
                    tex.image = bpy.data.images.load(str(hi))
                    print(f"vj: room texture {tex.image.size[0]}x{tex.image.size[1]}", flush=True)
                except RuntimeError as e:
                    print(f"vj: room texture {hi.name} not loaded ({e})", flush=True)
            em = nt.nodes.new("ShaderNodeMath")
            em.operation = "MULTIPLY"
            nt.links.new(mr.outputs[0], em.inputs[0])
            nt.links.new(self.win_val.outputs[0], em.inputs[1])
            self.win_em = em
            nt.links.new(self.win_col.outputs[0], b.inputs["Emission Color"])
            nt.links.new(em.outputs[0], b.inputs["Emission Strength"])
        o.data.materials.clear()
        o.data.materials.append(m)
        self.room_mat = m

    @staticmethod
    def _h(*xs):
        h = 2166136261
        for x in xs:
            h = ((h ^ (int(x) & 0xFFFFFFFF)) * 16777619) % 4294967296
        return h

    def window_far_mask(self):
        """After the geometry is known: only far, raised surfaces count as windows (not the bright floor)."""
        if not hasattr(self, "mask_nodes"):
            return
        nt, mr = self.mask_nodes
        g = self.geo
        geo = nt.nodes.new("ShaderNodeNewGeometry")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(geo.outputs["Position"], sep.inputs[0])
        def step(sock, lo, hi):
            r = nt.nodes.new("ShaderNodeMapRange")
            r.inputs["From Min"].default_value, r.inputs["From Max"].default_value = lo, hi
            nt.links.new(sock, r.inputs["Value"])
            return r.outputs[0]
        fy = step(sep.outputs["Y"], 0.55 * g["D"], 0.75 * g["D"])
        fz = step(sep.outputs["Z"], g["F"] + 0.12 * g["H"], g["F"] + 0.2 * g["H"])
        m1 = nt.nodes.new("ShaderNodeMath")
        m1.operation = "MULTIPLY"
        nt.links.new(fy, m1.inputs[0])
        nt.links.new(fz, m1.inputs[1])
        m2 = nt.nodes.new("ShaderNodeMath")
        m2.operation = "MULTIPLY"
        nt.links.new(mr.outputs[0], m2.inputs[0])
        nt.links.new(m1.outputs[0], m2.inputs[1])
        nt.links.new(m2.outputs[0], self.win_em.inputs[0])

    # -- rhythm
    def pattern_on(self, pat, i, n, step, key):
        if pat == "all":
            return True
        if pat == "chase":
            return i == step % n
        if pat == "pingpong":
            p = step % (2 * n - 2) if n > 1 else 0
            return i == (p if p < n else 2 * n - 2 - p)
        if pat == "mirror":
            j = step % ((n + 1) // 2)
            return i == j or i == n - 1 - j
        if pat == "outin":
            j = (n - 1) // 2 - step % ((n + 1) // 2)
            return i == j or i == n - 1 - j
        if pat == "alt":
            return i % 2 == step % 2
        return self._h(key, step, i) % 3 == 0   # rand

    def update(self, t, v):
        if not hasattr(self, "_masked"):
            self.window_far_mask()
            self._masked = True
        g, k = self.geo, self.k
        loud = v["loud"] > 0.5
        mid = not loud and v["level"] > 0.45
        bar = int(v["bar"])
        ph = min(max(v["phase"], 0.0), 0.999)
        rel = max(0, bar - self.bar0)
        sub = 8 if loud else 4                       # steps per bar: eighths when loud, beats otherwise
        step_f = ph * sub
        step = int(step_f)
        dt = (step_f - step) * self.bar_s / sub      # seconds since this step fired
        decay = (0.09 if loud else 0.22 if mid else 0.45) * (1.0 / max(0.4, self.speed))
        env = math.exp(-dt / decay)
        looks = self.LOOKS_LOUD if loud else self.LOOKS_MID if mid else self.LOOKS_CALM
        lkey = self._h(self.bar0, rel if loud else rel // 2, 7)
        look = looks[lkey % len(looks)]
        pats = {bk: self.PATTERNS[self._h(lkey, j, 3) % len(self.PATTERNS)] for j, bk in enumerate(self.BANKS)}
        if not loud:   # quiet / mid: one fixture (or a mirrored pair) per beat
            pats = {bk: self.PAT_CALM[self._h(lkey, j) % len(self.PAT_CALM)] for j, bk in enumerate(self.BANKS)}
        # shots: 4 bars quiet, 2 loud; the last eighth of a shot is black, the cut happens there
        Lb = 2 if loud else 4
        idx = rel // Lb
        pos_in = (rel % Lb) + ph
        black = pos_in > Lb - 1.0 / 8 and loud or pos_in > Lb - 0.25 and not loud
        if v["build"] > 0.85:
            black = True
        build = v["build"]
        colour_key = self._h(self.bar0, rel // 4, 11)
        swell = 0.55 + 0.45 * v["level"]
        bounce, bounce_col = 0.0, None
        for bi, bk in enumerate(self.BANKS):
            fx = self.fx[bk]
            active = bk in look
            col = self.pal3[(bi + colour_key) % len(self.pal3)]
            if bk in ("blind",):
                col = (1.0, 0.82, 0.6)
            elif bk in ("pin", "win"):
                col = (1.0, 1.0, 1.0) if bk == "pin" else (0.75, 0.85, 1.0)
            for i, f in enumerate(fx):
                lv = 0.0
                if active:
                    on = self.pattern_on(pats[bk], i, len(fx), step + (rel * sub if loud else 0), lkey)
                    if bk in ("pin", "win"):   # single units: pulse on the kick
                        lv = (0.15 if not loud else 0.1) + 0.9 * v["kick"]
                    elif on:
                        lv = env
                    elif not loud and not mid:   # quiet: the others in the bank glow faintly
                        lv = 0.0
                if loud and active and v["bighit"] > 0.05 and bk not in ("win", "blind"):   # first hit of a bar:
                    lv = max(lv, v["bighit"])                                                 # the whole bank
                if bk == "blind":   # the white flood: snares only in a look that has it, a quick flash
                    if loud and active and v["snare"] > 0.5:
                        lv = v["snare"] ** 3
                    if build > 0.05:   # the build: strobing faster and faster (eighths -> 32nds)
                        rate = 8 * 2 ** int(build * 2.99)
                        sf = ph * rate
                        lv = max(lv, build * (1.0 if (sf % 1) < 0.35 else 0.0))
                if v["drop"] > 0.05 and bk not in ("wash", "blind"):
                    lv = max(lv, 0.7 * v["drop"])
                if black:
                    lv = 0.0
                f["ob"].data.energy = f["base"] * lv * swell
                c = col if v["drop"] < 0.3 else (1, 1, 1)
                if lv > bounce and bk not in ("blind", "pin", "win"):
                    bounce, bounce_col = lv, c
                f["ob"].data.color = c
                if f["lens"] is not None:
                    f["lens"].inputs["Strength"].default_value = 60.0 * lv
                    f["lens"].inputs["Color"].default_value = (*c, 1)
                if loud and bk in ("back", "truss", "sideL", "sideR"):   # moving heads: the beams sweep
                    a = math.sin(2 * math.pi * (bar + ph) / 2 + i * 0.7 + bi)
                    aim = f["aim"] + np.array([0.18 * g["W"] * a, 0.08 * g["D"] * math.cos(a * 2), 0])
                    look_at(f["ob"], aim)
        win = 0.0
        if "win" in look and not black:
            win = (0.6 if loud else 0.35) * (0.4 + 0.9 * v["kick"])
        if v["drop"] > 0.05:
            win = max(win, 1.5 * v["drop"])
        self.win_val.outputs[0].default_value = 6.0 * win
        # bounce: whatever fires also lifts the whole room a little in its colour (a beam alone looks unreal)
        fl = self.fill.data
        fl.energy = self.fill_base * bounce ** 2 * swell
        if bounce_col:
            fl.color = bounce_col
        self.camera_shot(t, v, idx, loud, pos_in / Lb)

    def camera_shot(self, t, v, idx, loud, prog):
        g = self.geo
        names = list(self.FRAMES) if loud else list(self.FR_CALM)
        fr = "wide" if idx == 0 else names[self._h(self.bar0, idx, 5) % len(names)]
        (px, py, pz), aim, lm = self.FRAMES[fr]
        drift = (prog - 0.5) * 0.06   # a slow dolly through the shot (parallax from the depth mesh)
        side = 0.02 * math.sin(t * 0.21 * self.speed)
        shake = 0.004 * self.k * v["kick"] * (2 if loud else 1)
        loc = np.array([(px + side) * g["W"], (py + drift) * g["D"], pz * g["H"]])
        loc += shake * g["H"] * np.array([math.sin(t * 41), 0, math.cos(t * 37)])
        self.cam.location = loc
        if aim == "ahead":   # straight ahead: the picture's own view
            target = loc + np.array([0.0, g["D"], 0.0])
        elif aim == "truss":   # looking up at the beams overhead
            target = np.array([0.0, 0.7 * g["D"], g["C"] - 0.05 * g["H"]])
        else:
            target = np.array(self.focus if aim == "focus" else self.stage) + np.array([0, 0, 0.12 * g["H"]])
        look_at(self.cam, target)
        punch = 1.0 + (0.06 * v["bighit"] if loud else 0)
        self.cam.data.lens = self.lens0 * lm * punch * (1 + 0.04 * prog)


CLASSES = {"particles": Particles, "tunnel": Tunnel, "grid": Grid, "orbit": Orbit, "terrain": Terrain,
           "lasers": Lasers, "cubes": Cubes, "helix": Helix, "warp": Warp, "spectrum": Spectrum, "trail": Trail,
           "custom": Custom, "lightshow": LightShow}


# ---------------------------------------------------------------- scene / render setup
def setup_scene(spec, W, H, fps, samples):
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = W, H, 100
    sc.render.fps = fps
    sc.render.use_lock_interface = True
    sc.render.film_transparent = False
    sc.eevee.taa_render_samples = samples
    sc.eevee.use_raytracing = False
    sc.eevee.use_shadows = False
    vs = sc.view_settings
    for vt, looks in (("AgX", ("AgX - Punchy", "Punchy")), ("Filmic", ("High Contrast",))):
        try:
            vs.view_transform = vt
        except Exception:
            continue
        for lk in looks:
            try:
                vs.look = lk
                break
            except Exception:
                pass
        break
    print(f"vj: colour {vs.view_transform} / {vs.look}", flush=True)
    img = sc.render.image_settings
    img.media_type = "IMAGE"
    img.file_format = "JPEG"
    img.quality = 93
    world = sc.world or bpy.data.worlds.new("w")
    sc.world = world
    if not world.node_tree:
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    bg.inputs[0].default_value = hex_rgb(spec.get("background") or "#040208")
    bg.inputs[1].default_value = 1.0
    # bloom: compositor glare on the render
    ng = bpy.data.node_groups.new("vj_comp", "CompositorNodeTree")
    ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    rl = ng.nodes.new("CompositorNodeRLayers")
    gl = ng.nodes.new("CompositorNodeGlare")
    gl.name = "GLARE"
    for key, val in (("Type", "Bloom"), ("Quality", "Medium"), ("Threshold", 0.7), ("Strength", 0.9),
                     ("Size", 0.6)):
        try:
            gl.inputs[key].default_value = val
        except Exception as e:
            print(f"glare {key}: {e}")
    out = ng.nodes.new("NodeGroupOutput")
    ng.links.new(rl.outputs["Image"], gl.inputs["Image"])
    ng.links.new(gl.outputs[0], out.inputs[0])
    sc.compositing_node_group = ng
    return sc, bg, gl


def plain_render(sc):
    """Back to the emission-only setup (a lit model section turns on shadows, raytracing, the reflection world)."""
    sc.eevee.use_shadows = False
    sc.eevee.use_raytracing = False
    world_env([], False)


def complete_curves(curves, n, fps):
    """Every curve the templates read, derived or with a stand-in (curves made by older vj_curves.py, and the
    thumbnail's made-up curves): counters, running sums, hits."""
    z = np.zeros(n)
    for k in ("kick", "beat", "bass", "vocal", "high", "level", "phase"):
        curves.setdefault(k, z.copy())
    ph = curves["phase"]   # bar / beat counters and running sums: templates stay stateless (resume-safe)
    curves.setdefault("bar", np.concatenate([[0], np.cumsum(np.diff(ph) < -0.5)]).astype(float))
    curves.setdefault("beatno", curves["bar"] * 4 + np.floor(np.clip(ph, 0, 0.999) * 4))
    for k in ("kick", "beat", "bass", "vocal", "high", "level"):
        curves.setdefault("c" + k, np.cumsum(curves[k]) / fps)
    curves.setdefault("voice", curves["vocal"])          # older curves: the smooth vocal
    curves.setdefault("snare", z.copy())
    curves.setdefault("loud", (curves["level"] > 0.6).astype(float))
    curves.setdefault("build", z.copy())
    curves.setdefault("drop", z.copy())
    # hits (kick or snare onsets) numbered: each hit of a loud section fires one move, chosen by its number
    hit = np.maximum(curves["kick"], curves["snare"])
    onset = (hit >= 0.999) & (np.concatenate([[0], hit[:-1]]) < 0.999)
    curves["hit"] = hit
    curves["hitno"] = np.cumsum(onset).astype(float)
    # the first hit of each bar (a downbeat hit) fires everything at once
    bar_on = onset & (curves["phase"] < 0.12)
    last = np.maximum.accumulate(np.where(bar_on, np.arange(n), -10 ** 6))
    curves["bighit"] = np.clip(1 - (np.arange(n) - last) / max(1, round(0.3 * fps)), 0, 1)
    return curves


def render_thumb(args):
    """One model alone, original materials, lit like a scene, front view: the library thumbnail."""
    fps, n = 24, 48
    curves = {k: np.zeros(n) for k in ("kick", "beat", "bass", "vocal", "high", "level", "phase")}
    curves["level"][:] = 0.4
    complete_curves(curves, n, fps)
    CV.clear()
    CV.update(curves)
    spec = {"background": "#0a0812", "sections": [{
        "start": 0, "end": 2, "id": "thumb", "template": "custom", "palette": ["#8a2bff", "#ff2b4a", "#00e5ff"],
        "intensity": 0.5, "speed": 1.0, "camera": "front", "stills": [1.0],
        "scene": {"camera": "front", "layers": [{
            "element": "model", "layout": "single", "count": 1, "size": 1.6, "spread": 1, "motion": "still",
            "motion_speed": 0, "material": "original", "glow": 0.5, "react": [], "model_abs": args.thumb, "frame_mul": 0.62,
            "yaw": args.yaw}]}}]}
    out = Path(args.frames)
    sc, bg, glare = setup_scene(spec, args.width, args.height, fps, args.samples)
    render_stills(spec, sc, bg, glare, curves, fps, n, out.parent, np.random.default_rng(1))
    (out.parent / "thumb_0.jpg").replace(out)


def render_rig(args):
    """Front view for marking the eyes and mouth: orthographic, the bounding box centre in the middle, the largest
    side = the picture side, turned by yaw, plain white light. --frames is the output .jpg."""
    spec = {"background": "#000000", "sections": []}
    sc, bg, glare = setup_scene(spec, args.width, args.width, 24, args.samples)
    clear_scene()
    glare.mute = True
    coll, dim = import_model(args.rig, "rig")
    e = link(bpy.data.objects.new("rig", None))
    e.instance_type, e.instance_collection = "COLLECTION", coll
    e.rotation_euler = (0, 0, math.radians(args.yaw))
    cam = camera()
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = dim
    cam.location, cam.rotation_euler = (0, -5 * dim, 0), (math.pi / 2, 0, 0)
    add_light("key", "AREA", (1, 1, 1, 1), 400 * dim * dim, (0.3 * dim, -2.5 * dim, 0.8 * dim), size=3 * dim)
    add_light("fill", "AREA", (1, 1, 1, 1), 150 * dim * dim, (-1.5 * dim, -2 * dim, 0), size=3 * dim)
    bg.inputs[0].default_value = (0.03, 0.03, 0.03, 1)
    sc.render.filepath = str(Path(args.frames))
    bpy.ops.render.render(write_still=True)


def frame_handler(tpl, sec, si, curves, fps, n, bg, bg_base, glare):
    intensity = float(sec.get("intensity", 0.6))

    def frame_update(scene, depsgraph=None):
        f = scene.frame_current
        fi = min(max(f, 0), n - 1)
        t = f / fps
        v = {k: float(c[fi]) for k, c in curves.items()}
        if isinstance(tpl, Grid):
            tpl.update(t, v, {"kick": curves["kick"], "f": fi, "fps": fps, "n": n})
        else:
            tpl.update(t, v)
        flash = max(0.0, 1 - (t - sec["start"]) / 0.35) if si > 0 else 0.0   # section change: brief flash
        lift = 0.6 * intensity * v["kick"] + 6 * flash
        if isinstance(tpl, LightShow):   # the room is lit by its fixtures; a drop only tints the haze a little
            lift, flash = 0.0, 0.0
        if getattr(tpl, "show_mode", False):   # the light show: the background stays dark, no section flash
            lift = 0.3 * intensity * v["kick"] * tpl.lit_amt
        w = min(1.0, v["drop"] ** 1.5) * (0.08 if isinstance(tpl, LightShow) else 1.0)   # the drop lands: the whole background goes white for a moment
        bg.inputs[0].default_value = tuple(min(1, c * (1 + 3 * lift)) * (1 - w) + w for c in bg_base[:3]) + (1,)
        glare.inputs["Strength"].default_value = 0.7 + 0.6 * intensity * v["kick"] + 0.5 * flash + 0.8 * w
    return frame_update


def render_stills(spec, sc, bg, glare, curves, fps, n, frames_dir, rng):
    """Test frames for checking a scene: each section renders its 'stills' times (seconds) only."""
    bg_base = hex_rgb(spec.get("background") or "#040208")
    for si, sec in enumerate(spec["sections"]):
        clear_scene()
        plain_render(sc)
        tpl = CLASSES.get(sec.get("template"), Particles)(sec, rng)
        tpl.build()
        bpy.app.handlers.frame_change_pre.clear()
        bpy.app.handlers.frame_change_pre.append(frame_handler(tpl, sec, 0, curves, fps, n, bg, bg_base, glare))
        for j, t in enumerate(sec.get("stills") or []):
            sc.frame_set(round(t * fps))
            sc.render.filepath = str(frames_dir / f"{sec.get('id', si)}_{j}.jpg")
            bpy.ops.render.render(write_still=True)
        print(f"vj: stills {sec.get('id', si)} ({len(sec.get('stills') or [])})", flush=True)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--curves", required=True)
    ap.add_argument("--frames", required=True, help="directory for the rendered JPEG frames")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--start", type=float)
    ap.add_argument("--end", type=float)
    ap.add_argument("--no-overwrite", action="store_true", help="skip frames whose file exists (resume)")
    ap.add_argument("--thumb", help="model file: render a thumbnail of it alone; --frames is the output .jpg")
    ap.add_argument("--yaw", type=float, default=0.0)
    ap.add_argument("--rig", help="model file: render the front view for marking eyes / mouth to --frames (.jpg)")
    ap.add_argument("--stills", action="store_true",
                    help="test stills: each section renders only its 'stills' times to <frames>/<id>_<k>.jpg")
    args = ap.parse_args(argv)

    if args.thumb:
        return render_thumb(args)
    if args.rig:
        return render_rig(args)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    proj = Path(args.spec).resolve().parent.parent   # image paths in the spec are relative to the project
    for sec in spec["sections"]:
        if sec.get("backdrop"):
            sec["backdrop_abs"] = str(proj / sec["backdrop"] / "mesh.glb")
        for L in (sec.get("scene") or {}).get("layers") or []:
            if L.get("image"):
                L["image_abs"] = str(proj / L["image"])
            if L.get("model_file"):
                L["model_abs"] = L["model_file"]
    cv = json.loads(Path(args.curves).read_text(encoding="utf-8"))
    fps, n = cv["fps"], cv["frames"]
    curves = {k: np.array(cv[k], dtype=float) for k in ("kick", "beat", "bass", "vocal", "high", "level", "phase")}
    global FPS
    FPS = fps
    ph = curves["phase"]   # bar / beat counters and running sums: templates stay stateless (resume-safe)
    curves["bar"] = np.concatenate([[0], np.cumsum(np.diff(ph) < -0.5)]).astype(float)
    curves["beatno"] = curves["bar"] * 4 + np.floor(np.clip(ph, 0, 0.999) * 4)
    for k in ("kick", "beat", "bass", "vocal", "high", "level"):
        curves["c" + k] = np.cumsum(curves[k]) / fps
    for k in ("voice", "snare", "loud", "build", "drop"):
        if k in cv:
            curves[k] = np.array(cv[k], dtype=float)
    complete_curves(curves, n, fps)
    CV.update(curves)
    if cv.get("bands"):   # kept out of `curves`: the frame handler turns every curve into one float
        CV["bands"] = np.array(cv["bands"], dtype=float)
    frames_dir = Path(args.frames)

    frames_dir.mkdir(parents=True, exist_ok=True)
    sc, bg, glare = setup_scene(spec, args.width, args.height, fps, args.samples)
    bg_base = hex_rgb(spec.get("background") or "#040208")
    t_from = args.start if args.start is not None else 0.0
    t_to = min(args.end if args.end is not None else cv["duration"], cv["duration"])
    f_from, f_to = round(t_from * fps), round(t_to * fps)   # [f_from, f_to)
    rng = np.random.default_rng(int(spec.get("seed", 7)))   # test stills only
    total = sum(max(0, min(round(s["end"] * fps), f_to) - max(round(s["start"] * fps), f_from))
                for s in spec["sections"])
    done, t0 = 0, time.time()
    if args.no_overwrite:
        sc.render.use_overwrite = False
        done = sum(1 for f in range(f_from, f_to) if (frames_dir / f"f_{f:05d}.jpg").exists())
    skipped = done
    if args.stills:
        return render_stills(spec, sc, bg, glare, curves, fps, n, frames_dir, rng)
    print(f"vj: {len(spec['sections'])} sections, frames {f_from}-{f_to - 1} ({total}), {args.width}x{args.height}, "
          f"{args.samples} samples", flush=True)

    for si, sec in enumerate(spec["sections"]):
        a, b = max(round(sec["start"] * fps), f_from), min(round(sec["end"] * fps), f_to)
        if b <= a:
            continue
        clear_scene()
        plain_render(sc)
        # each section its own random stream: a render of part of the song (parallel jobs, --start) builds a
        # section exactly as the whole-song render does, whichever sections it skipped
        tpl = CLASSES.get(sec.get("template"), Particles)(sec, np.random.default_rng([int(spec.get("seed", 7)), si]))
        tpl.build()
        bpy.app.handlers.frame_change_pre.clear()
        bpy.app.handlers.frame_change_pre.append(frame_handler(tpl, sec, si, curves, fps, n, bg, bg_base, glare))
        sc.frame_start, sc.frame_end = a, b - 1
        sc.render.filepath = str(frames_dir / "f_#####")
        ts = time.time()

        def on_post(scene, depsgraph=None):
            nonlocal done
            done += 1
            if done % 120 == 0 or done == total:
                per = (time.time() - t0) / max(1, done - skipped)
                print(f"vj: frame {done}/{total} ({per:.2f}s/frame, ~{per * (total - done):.0f}s left)", flush=True)

        bpy.app.handlers.render_post.clear()
        bpy.app.handlers.render_post.append(on_post)
        bpy.ops.render.render(animation=True)
        print(f"vj: section {si + 1}/{len(spec['sections'])} {sec.get('name', '')} [{sec.get('template')}] "
              f"{(b - a)} frames in {time.time() - ts:.1f}s", flush=True)
    print(f"vj: done {total} frames in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
