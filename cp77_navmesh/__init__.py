"""Blender add-on: import Cyberpunk 2077 navmesh with all its raw metadata.

File > Import > Cyberpunk 2077 Navmesh. Reads tiles straight from the game's
archives around a world position (game and Blender are both z-up, metres, so
the 3D cursor is a game position). The sidebar tab "CP77 Nav" (N panel) shows
the active face / off-mesh link's fields as file bytes, hex, bits and decimal.
"""
bl_info = {
    "name": "Cyberpunk 2077 Navmesh Import",
    "author": "Matthew Kehrer",
    "version": (0, 1, 0),
    "blender": (4, 2, 0),
    "location": "File > Import > Cyberpunk 2077 Navmesh; View3D > Sidebar > CP77 Nav",
    "description": "Imports the game's navmesh tiles and off-mesh links with their raw flags",
    "category": "Import-Export",
}

import json

import bmesh
import bpy
from bpy.props import BoolProperty, FloatProperty, StringProperty

from . import core, ui_author

# ----------------------------------------------------------------------------- building


def _colour(key):
    h = core.fnv1a64(repr(key))
    return (0.25 + (h & 0xFF) / 340, 0.25 + (h >> 8 & 0xFF) / 340, 0.25 + (h >> 16 & 0xFF) / 340, 1.0)


def _attr(me, name, typ, domain, values):
    a = me.attributes.new(name, typ, domain)
    a.data.foreach_set("value", values)


def _child(parent, name):
    c = bpy.data.collections.new(name)
    parent.children.link(c)
    return c


def build_tile(t, coll):
    ground = [p for p in t["polys"] if p["vcount"] >= 3]
    used = sorted({v for p in ground for v in p["verts"]})
    remap = {v: i for i, v in enumerate(used)}
    name = "nav %s %d_%d L%d" % (t["agent"][0], t["x"], t["y"], t["layer"])
    me = bpy.data.meshes.new(name)
    me.from_pydata([core.to_game(t["verts"][v]) for v in used], [],
                   [[remap[v] for v in p["verts"]] for p in ground])
    me.update()
    _attr(me, "vert_index", "INT", "POINT", used)
    for key in ("index", "flags", "area_and_type", "area", "type", "offset"):
        _attr(me, "poly_" + key if key in ("index", "offset") else key, "INT", "FACE", [p[key] for p in ground])
    _attr(me, "nei", "INT", "CORNER", [n for p in ground for n in p["neis"]])
    col = me.color_attributes.new("nav_colour", "BYTE_COLOR", "CORNER")
    col.data.foreach_set("color", [c for p in ground for _ in p["neis"]
                                   for c in _colour((p["flags"], p["area_and_type"]))])
    me.color_attributes.active_color = col
    ob = bpy.data.objects.new(name, me)
    ob["cp77_kind"] = "tile"
    ob["cp77_tile"] = json.dumps({k: t[k] for k in ("sector", "agent", "x", "y", "layer", "version", "user_id",
                                                     "agent", "bmin", "bmax", "quant", "off_mesh_base",
                                                     "max_links", "size", "tile_index", "buffer_index")})
    coll.objects.link(ob)
    return ob


def build_links(t, coll, so_coll):
    if not t["offmesh"]:
        return None
    name = "links %s %d_%d L%d" % (t["agent"][0], t["x"], t["y"], t["layer"])
    verts, edges = [], []
    for o in t["offmesh"]:
        verts += [core.to_game(o["start"]), core.to_game(o["end"])]
        edges.append((len(verts) - 2, len(verts) - 1))
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, edges, [])
    me.update()
    _attr(me, "link_index", "INT", "EDGE", list(range(len(edges))))
    ob = bpy.data.objects.new(name, me)
    ob["cp77_kind"] = "links"
    ob["cp77_tile"] = json.dumps({k: t[k] for k in ("sector", "agent", "x", "y", "layer", "off_mesh_base")})
    # u64 ids don't fit Blender ints: keep everything as JSON, ids as strings
    ob["cp77_links"] = json.dumps(t["offmesh"], default=str)
    coll.objects.link(ob)
    for o in t["offmesh"]:
        ud = (o.get("params") or {}).get("user_data") or {}
        if "nodePosition" not in ud:
            continue
        res = ((ud.get("smartObjectDefinition") or {}).get("resource") or "").rsplit("\\", 1)[-1]
        e = bpy.data.objects.new("so %s %s" % (ud.get("type", "?"), res.replace(".smartobject", "")), None)
        e.empty_display_type = "ARROWS"
        e.empty_display_size = 0.5
        e.location = ud["nodePosition"]
        q = (ud.get("nodeTransform") or {}).get("Orientation") or {}
        e.rotation_mode = "QUATERNION"
        e.rotation_quaternion = (q.get("r", 1.0), q.get("i", 0.0), q.get("j", 0.0), q.get("k", 0.0))
        e["cp77_user_id"] = str(o["user_id"])
        e["cp77_link"] = "%s #%d" % (name, o["index"])
        so_coll.objects.link(e)
    return ob


def import_navmesh(game_dir, x, y, radius, vehicle, report):
    game = core.Game(game_dir)
    agents = ("Human", "Vehicle") if vehicle else ("Human",)
    tiles = core.tiles_around(game, x, y, radius, agents, log=lambda m: report({"INFO"}, m))
    if not tiles:
        report({"WARNING"}, "no navmesh tiles near %.1f, %.1f" % (x, y))
        return 0
    root = _child(bpy.context.scene.collection, "CP77 Nav %.0f %.0f" % (x, y))
    for agent in agents:
        ts = [t for t in tiles if t["agent"] == agent]
        if not ts:
            continue
        ac = _child(root, "%s (%.0f %.0f)" % (agent, x, y))
        lc = _child(ac, "off-mesh links %s" % agent)
        sc = _child(ac, "smart objects %s" % agent)
        for t in ts:
            build_tile(t, ac)
            build_links(t, lc, sc)
    return len(tiles)


# ----------------------------------------------------------------------------- operators


class CP77NAV_Prefs(bpy.types.AddonPreferences):
    bl_idname = __package__
    game_dir: StringProperty(name="Cyberpunk 2077 folder", subtype="DIR_PATH",
                             description="Game install folder (holds bin and archive)")
    framework_dir: StringProperty(name="Navmesh framework folder", subtype="DIR_PATH",
                                  description="Local clone of cyberpunk-navmesh-framework (needs add_offmesh "
                                              "for links), used to build exported navmesh")

    def draw(self, context):
        self.layout.prop(self, "game_dir")
        self.layout.prop(self, "framework_dir")


def _prefs(context):
    return context.preferences.addons[__package__].preferences


class CP77NAV_OT_import(bpy.types.Operator):
    bl_idname = "cp77nav.import_navmesh"
    bl_label = "Import Cyberpunk 2077 Navmesh"
    bl_description = "Import navmesh tiles and off-mesh links around a world position"
    bl_options = {"REGISTER", "UNDO"}

    game_dir: StringProperty(name="Game folder", subtype="DIR_PATH")
    x: FloatProperty(name="X", description="World X (game coordinates)")
    y: FloatProperty(name="Y", description="World Y (game coordinates)")
    radius: FloatProperty(name="Radius", default=40.0, min=1.0, max=500.0, unit="LENGTH")
    vehicle: BoolProperty(name="Include Vehicle agent", default=False)

    def invoke(self, context, event):
        self.game_dir = self.game_dir or _prefs(context).game_dir
        cur = context.scene.cursor.location
        if not (self.x or self.y):
            self.x, self.y = cur.x, cur.y
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "game_dir")
        row = col.row()
        row.prop(self, "x")
        row.prop(self, "y")
        col.prop(self, "radius")
        col.prop(self, "vehicle")
        col.label(text="X/Y default to the 3D cursor (game coords = Blender coords).")

    def execute(self, context):
        game_dir = self.game_dir or _prefs(context).game_dir
        if not game_dir:
            self.report({"ERROR"}, "Set the Cyberpunk 2077 folder (add-on preferences or here)")
            return {"CANCELLED"}
        if not _prefs(context).game_dir:
            _prefs(context).game_dir = game_dir
        try:
            n = import_navmesh(bpy.path.abspath(game_dir), self.x, self.y, self.radius, self.vehicle, self.report)
        except Exception as e:  # surface archive / format errors in the UI
            self.report({"ERROR"}, "%s: %s" % (type(e).__name__, e))
            return {"CANCELLED"}
        self.report({"INFO"}, "imported %d tiles" % n)
        return {"FINISHED"}


class CP77NAV_OT_copy(bpy.types.Operator):
    bl_idname = "cp77nav.copy"
    bl_label = "Copy"
    bl_description = "Copy this value to the clipboard"
    text: StringProperty()

    def execute(self, context):
        context.window_manager.clipboard = self.text
        self.report({"INFO"}, "copied " + self.text)
        return {"FINISHED"}


def menu_import(self, context):
    self.layout.operator(CP77NAV_OT_import.bl_idname, text="Cyberpunk 2077 Navmesh")


# ----------------------------------------------------------------------------- sidebar

_links_cache = {}


def _links(ob):
    raw = ob.get("cp77_links", "[]")
    key = (ob.name, len(raw))
    if key not in _links_cache:
        _links_cache.clear()
        _links_cache[key] = json.loads(raw)
    return _links_cache[key]


def _block(layout, title, lines, copy=None):
    box = layout.box()
    row = box.row()
    row.label(text=title)
    if copy is not None:
        row.operator(CP77NAV_OT_copy.bl_idname, text="", icon="COPYDOWN").text = str(copy)
    col = box.column(align=True)
    for ln in lines:
        col.label(text=ln)


def _active_face(bm):
    f = bm.faces.active
    if f is None or not f.select:
        f = next((f for f in bm.faces if f.select), None)
    return f


def _active_edge(bm):
    e = bm.select_history.active
    if isinstance(e, bmesh.types.BMEdge):
        return e
    return next((e for e in bm.edges if e.select), None)


def draw_face(layout, ob):
    bm = bmesh.from_edit_mesh(ob.data)
    f = _active_face(bm)
    if f is None:
        layout.label(text="Select a face")
        return
    L = bm.faces.layers.int
    get = lambda n: f[L[n]] if L.get(n) is not None else None
    tile = json.loads(ob.get("cp77_tile", "{}"))
    off = get("poly_offset")
    _block(layout, "Poly %s" % get("poly_index"), [
        "tile (%s, %s) layer %s  %s" % (tile.get("x"), tile.get("y"), tile.get("layer"), tile.get("agent")),
        "record @ tile buffer 0x%X (flags @ 0x%X)" % (off, off + 16) if off is not None else "",
        "buffer #%s in %s" % (tile.get("buffer_index"), (tile.get("sector") or "").rsplit("\\", 1)[-1]),
    ])
    _block(layout, "flags (u16)", core.describe_u16(get("flags")))
    _block(layout, "areaAndtype (u8)", core.describe_area_type(get("area_and_type")))
    nl = bm.loops.layers.int.get("nei")
    vl = bm.verts.layers.int.get("vert_index")
    lines = []
    for i, lp in enumerate(f.loops):
        a, b = lp.vert, lp.link_loop_next.vert
        lines.append("edge %d (v%s-v%s): %s" % (i, a[vl] if vl else "?", b[vl] if vl else "?",
                                                core.describe_nei(lp[nl]) if nl else "?"))
    _block(layout, "neis (u16 x3)", lines)


def draw_link(layout, ob):
    bm = bmesh.from_edit_mesh(ob.data)
    e = _active_edge(bm)
    if e is None:
        layout.label(text="Select a link (edge)")
        return
    li = bm.edges.layers.int.get("link_index")
    links = _links(ob)
    o = links[e[li]] if li is not None else links[e.index]
    tile = json.loads(ob.get("cp77_tile", "{}"))
    uid = int(o["user_id"])
    _block(layout, "Off-mesh link %d" % o["index"], [
        "record @ tile buffer 0x%X  (tile %s, %s L%s)" % (o["offset"], tile.get("x"), tile.get("y"), tile.get("layer")),
        "start %.2f, %.2f, %.2f" % core.to_game(o["start"]),
        "end   %.2f, %.2f, %.2f" % core.to_game(o["end"]),
        "rad %.3f" % o["rad"],
        "poly %d  (off-mesh poly %d)" % (o["poly"], o["poly"] - tile.get("off_mesh_base", 0)),
    ])
    _block(layout, "userId (u64)", core.describe_u64(uid), copy=uid)
    _block(layout, "flags (u8)", core.describe_u8(o["flags"]) + ["bit 0 = Detour BIDIR"])
    _block(layout, "side (u8)", core.describe_u8(o["side"]) + ["= " + core.SIDES.get(o["side"], "?")])
    if o.get("poly_flags") is not None:
        _block(layout, "link poly flags (u16)", core.describe_u16(o["poly_flags"]))
        _block(layout, "link poly areaAndtype (u8)", core.describe_area_type(o["poly_area_and_type"]))
    p = o.get("params")
    if p:
        _block(layout, "sector offMeshConnections[%d]" % p["param_index"], [
            "area: %s" % p["area"], "flags: %s  (0x%04X)" % (p["flags"], p["flags"] or 0),
            "direction: %s" % p["direction"], "tagInterval: %s" % p["tag_interval"],
            "globalNodeID: %s" % p["global_node_id"],
            "globalNodeID == userId: %s" % (str(p["global_node_id"]) == str(uid)),
        ])
        ud = p.get("user_data") or {}
        if ud:
            so = (ud.get("smartObjectDefinition") or {}).get("resource")
            lines = ["class: %s" % ud.get("$class")]
            if "type" in ud:
                lines.append("type: %s" % ud["type"])
            if so:
                lines.append("smartObject: %s" % so)
            if "nodePosition" in ud:
                lines.append("node at %.2f, %.2f, %.2f" % tuple(ud["nodePosition"]))
            for k in ("localSpaceTrajectoryStartPoint", "localSpaceTrajectoryEndPoint"):
                if k in ud:
                    v = ud[k]
                    lines.append("%s: %.2f, %.2f, %.2f" % (k.replace("localSpaceTrajectory", "traj "),
                                                            v.get("X", 0), v.get("Y", 0), v.get("Z", 0)))
            _block(layout, "userData", lines, copy=so)
    else:
        layout.label(text="no sector params matched this userId")
    raw = o["raw"].upper()
    _block(layout, "raw record (40 bytes)", [" ".join(raw[i:i + 2] for i in range(j, min(j + 24, 80), 2))
                                             for j in range(0, 80, 24)], copy=o["raw"])


class CP77NAV_PT_sidebar(bpy.types.Panel):
    bl_label = "CP77 Navmesh"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CP77 Nav"

    def draw(self, context):
        lay = self.layout
        lay.operator(CP77NAV_OT_import.bl_idname, icon="IMPORT")
        ob = context.active_object
        if ob is None:
            return
        kind = ob.get("cp77_kind")
        if ob.get("cp77_user_id"):
            _block(lay, "Smart object node", core.describe_u64(int(ob["cp77_user_id"])) + [ob.get("cp77_link", "")],
                   copy=ob["cp77_user_id"])
        if kind not in ("tile", "links"):
            return
        if context.mode != "EDIT_MESH":
            t = json.loads(ob.get("cp77_tile", "{}"))
            _block(lay, ob.name, ["%s: %s" % (k, v) for k, v in t.items()] +
                   ["Edit mode: select a face / link for details",
                    "Solid shading > Color: Attribute colours by flags+areaAndtype"])
            return
        (draw_face if kind == "tile" else draw_link)(lay, ob)


classes = (CP77NAV_Prefs, CP77NAV_OT_import, CP77NAV_OT_copy, CP77NAV_PT_sidebar) + ui_author.classes


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
