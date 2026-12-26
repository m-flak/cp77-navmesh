"""Blender side of navmesh authoring: reference maps, author objects, export."""
import json
import math
import os
import tempfile

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import authoring, core

AUTHOR = "author"
LINKS = "author_links"


def _prefs(context):
    return context.preferences.addons[__package__].preferences


def _int_attr(me, name, domain, value):
    a = me.attributes.get(name) or me.attributes.new(name, "INT", domain)
    a.data.foreach_set("value", [value] * len(a.data))


def _collection(context):
    c = bpy.data.collections.get("CP77 Nav Authoring")
    if c is None:
        c = bpy.data.collections.new("CP77 Nav Authoring")
        context.scene.collection.children.link(c)
    return c


# ----------------------------------------------------------------------------- reference planes


def place_reference(context, path, centre=None, width=None, z=None, rotation=0.0):
    """Adds an image as a textured plane. A PNG rendered by this add-on places
    itself (georeference in its MAP_KEY text chunk); otherwise centre, width (m)
    and rotation (degrees) are used."""
    img = bpy.data.images.load(path, check_existing=True)
    w, h = img.size
    if not w or not h:
        raise ValueError("could not read image size: " + path)
    meta = core.read_png_text(path).get(core.MAP_KEY) if path.lower().endswith(".png") else None
    if meta:
        m = json.loads(meta)
        width, height = w * m["mpp"], h * m["mpp"]
        centre = (m["x0"] + width / 2, m["y1"] - height / 2)
        z = m["z"] if z is None else z
        rotation = 0.0
    else:
        height = width * h / w
    z = (z or 0.0) - 0.05   # just under the floor you will draw, so it doesn't z-fight
    r = math.radians(rotation)
    co, si = math.cos(r), math.sin(r)
    corners = [(-width / 2, -height / 2), (width / 2, -height / 2), (width / 2, height / 2), (-width / 2, height / 2)]
    verts = [(centre[0] + x * co - y * si, centre[1] + x * si + y * co, z) for x, y in corners]
    name = "ref " + os.path.basename(path)
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], [(0, 1, 2, 3)])
    uv = me.uv_layers.new(name="UVMap")
    for loop, co_uv in zip(uv.data, ((0, 0), (1, 0), (1, 1), (0, 1))):
        loop.uv = co_uv
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.nodes.active = tex
    me.materials.append(mat)
    ob = bpy.data.objects.new(name, me)
    ob["cp77_kind"] = "reference"
    ob.hide_select = True
    _collection(context).objects.link(ob)
    return ob, width, height


class CP77NAV_OT_reference_image(bpy.types.Operator, ImportHelper):
    bl_idname = "cp77nav.reference_image"
    bl_label = "Add Reference Image"
    bl_description = ("Add an image as a to-scale plane. PNGs rendered by this add-on place themselves; "
                      "other images use the centre, width and rotation given here")
    bl_options = {"REGISTER", "UNDO"}
    filter_glob: StringProperty(default="*.png;*.jpg;*.jpeg;*.webp;*.bmp", options={"HIDDEN"})
    centre_x: FloatProperty(name="Centre X")
    centre_y: FloatProperty(name="Centre Y")
    z: FloatProperty(name="Height (Z)")
    width: FloatProperty(name="Width", default=50.0, min=0.1, unit="LENGTH")
    rotation: FloatProperty(name="Rotation (deg)", default=0.0)

    def invoke(self, context, event):
        c = context.scene.cursor.location
        self.centre_x, self.centre_y, self.z = c.x, c.y, c.z
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            ob, w, h = place_reference(context, self.filepath, (self.centre_x, self.centre_y), self.width, self.z,
                                       self.rotation)
        except Exception as e:
            self.report({"ERROR"}, "%s: %s" % (type(e).__name__, e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%s: %.1f x %.1f m (Solid shading > Color: Texture to see it)" % (ob.name, w, h))
        return {"FINISHED"}


class CP77NAV_OT_render_reference(bpy.types.Operator):
    bl_idname = "cp77nav.render_reference"
    bl_label = "Render Game Navmesh Map"
    bl_description = "Render the game's navmesh around a spot to a to-scale PNG and add it as a reference plane"
    bl_options = {"REGISTER", "UNDO"}
    x: FloatProperty(name="X")
    y: FloatProperty(name="Y")
    zmin: FloatProperty(name="Z from")
    zmax: FloatProperty(name="Z to")
    half: FloatProperty(name="Half size", default=60.0, min=5.0, max=500.0, unit="LENGTH")
    px: IntProperty(name="Pixels", default=800, min=100, max=4096)

    def invoke(self, context, event):
        c = context.scene.cursor.location
        self.x, self.y, self.zmin, self.zmax = c.x, c.y, c.z - 2.0, c.z + 3.0
        return context.window_manager.invoke_props_dialog(self, width=360)

    def execute(self, context):
        game_dir = _prefs(context).game_dir
        if not game_dir:
            self.report({"ERROR"}, "Set the Cyberpunk 2077 folder in the add-on preferences")
            return {"CANCELLED"}
        folder = bpy.path.abspath("//cp77nav_maps") if bpy.data.filepath else os.path.join(tempfile.gettempdir(), "cp77nav_maps")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "navmap_%.0f_%.0f_z%.0f-%.0f.png" % (self.x, self.y, self.zmin, self.zmax))
        try:
            game = core.Game(bpy.path.abspath(game_dir))
            core.render_map(game, self.x, self.y, self.zmin, self.zmax, path, self.half, self.px,
                            log=lambda m: self.report({"INFO"}, m))
            ob, w, h = place_reference(context, path)
        except Exception as e:
            self.report({"ERROR"}, "%s: %s" % (type(e).__name__, e))
            return {"CANCELLED"}
        self.report({"INFO"}, "%s (%.0f m): green area 3, blue-grey area 4, red type 2" % (ob.name, w))
        return {"FINISHED"}


# ----------------------------------------------------------------------------- author objects


class CP77NAV_OT_new_navmesh(bpy.types.Operator):
    bl_idname = "cp77nav.new_navmesh"
    bl_label = "New Navmesh Floor"
    bl_description = ("Add a flat navmesh floor at the 3D cursor to cut up: knife, delete faces, extrude, "
                      "move verts. Faces carry area / flags / type (default 3 / 3 / 0, the game's ordinary floor)")
    bl_options = {"REGISTER", "UNDO"}
    size: FloatProperty(name="Size", default=10.0, min=0.5, unit="LENGTH")

    def execute(self, context):
        c = context.scene.cursor.location
        h = self.size / 2
        me = bpy.data.meshes.new("navmesh")
        me.from_pydata([(c.x - h, c.y - h, c.z), (c.x + h, c.y - h, c.z), (c.x + h, c.y + h, c.z), (c.x - h, c.y + h, c.z)],
                       [], [(0, 1, 2, 3)])
        for k, v in authoring.DEFAULT_SURFACE.items():
            _int_attr(me, k, "FACE", v)
        ob = bpy.data.objects.new("navmesh", me)
        ob["cp77_kind"] = AUTHOR
        ob.color = (0.3, 0.8, 0.4, 1.0)
        _collection(context).objects.link(ob)
        for o in context.selected_objects:
            o.select_set(False)
        ob.select_set(True)
        context.view_layer.objects.active = ob
        return {"FINISHED"}


class CP77NAV_OT_new_links(bpy.types.Operator):
    bl_idname = "cp77nav.new_links"
    bl_label = "New Links Object"
    bl_description = ("Add an object for off-mesh links (doors): each edge is a link, one end on your navmesh, "
                      "the other on navmesh to connect to (yours or the game's), within 1 m")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        c = context.scene.cursor.location
        me = bpy.data.meshes.new("navmesh links")
        me.from_pydata([(c.x, c.y, c.z), (c.x + 1.5, c.y, c.z)], [(0, 1)], [])
        for k in ("area", "flags", "bidir"):
            _int_attr(me, k, "EDGE", authoring.DEFAULT_LINK[k])
        ob = bpy.data.objects.new("navmesh links", me)
        ob["cp77_kind"] = LINKS
        _collection(context).objects.link(ob)
        return {"FINISHED"}


class CP77NAV_OT_set_surface(bpy.types.Operator):
    bl_idname = "cp77nav.set_surface"
    bl_label = "Set Surface"
    bl_description = "Set area, flags and type on the selected faces"
    bl_options = {"REGISTER", "UNDO"}
    area: IntProperty(name="Area", default=3, min=0, max=63)
    flags: IntProperty(name="Flags", default=3, min=0, max=0xFFFF)
    type: IntProperty(name="Type", default=0, min=0, max=3)
    ask: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        ob = context.edit_object
        return ob is not None and ob.get("cp77_kind") == AUTHOR

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self) if self.ask else self.execute(context)

    def execute(self, context):
        ob = context.edit_object
        bm = bmesh.from_edit_mesh(ob.data)
        n = 0
        for k in ("area", "flags", "type"):
            layer = bm.faces.layers.int.get(k) or bm.faces.layers.int.new(k)
            for f in bm.faces:
                if f.select:
                    f[layer] = getattr(self, k)
        n = sum(1 for f in bm.faces if f.select)
        bmesh.update_edit_mesh(ob.data)
        self.report({"INFO"}, "%d faces: area %d, flags %d (%s), type %d" % (n, self.area, self.flags,
                                                                           core.bits(self.flags, 16), self.type))
        return {"FINISHED"}


class CP77NAV_OT_set_link(bpy.types.Operator):
    bl_idname = "cp77nav.set_link"
    bl_label = "Set Link Type (Area #)"
    bl_description = "Set the type of the selected links: their area number and flags"
    bl_options = {"REGISTER", "UNDO"}
    kind: EnumProperty(name="Type", items=[k[:3] for k in authoring.LINK_KINDS])

    @classmethod
    def poll(cls, context):
        ob = context.edit_object
        return ob is not None and ob.get("cp77_kind") == LINKS

    def execute(self, context):
        ob = context.edit_object
        _, label, _, area, flags = next(k for k in authoring.LINK_KINDS if k[0] == self.kind)
        bm = bmesh.from_edit_mesh(ob.data)
        # make every layer before reading any: adding one invalidates the others
        for k in ("area", "flags", "bidir"):
            if bm.edges.layers.int.get(k) is None:
                bm.edges.layers.int.new(k)
        la, lf, lb = (bm.edges.layers.int[k] for k in ("area", "flags", "bidir"))
        sel = [e for e in bm.edges if e.select]
        if not sel:
            self.report({"WARNING"}, "Select at least one link (edge)")
            return {"CANCELLED"}
        for e in sel:
            if e[la] == 0:   # never set: it exports as the default, so keep the default's direction
                e[lb] = authoring.DEFAULT_LINK["bidir"]
            e[la], e[lf] = area, flags
        bmesh.update_edit_mesh(ob.data)
        self.report({"INFO"}, "%d link(s): %s, flags %d" % (len(sel), label, flags))
        return {"FINISHED"}


class CP77NAV_OT_tile_grid(bpy.types.Operator):
    bl_idname = "cp77nav.tile_grid"
    bl_label = "Show Tile Grid"
    bl_description = "Draw the game's 32.4 m navmesh tile grid around the 3D cursor (triangles get cut there)"
    bl_options = {"REGISTER", "UNDO"}
    reach: IntProperty(name="Tiles each way", default=3, min=1, max=20)

    def execute(self, context):
        c = context.scene.cursor.location
        T = authoring.TILE
        tx, ty = math.floor(c.x / T), math.floor(c.y / T)
        x0, x1 = (tx - self.reach) * T, (tx + self.reach + 1) * T
        y0, y1 = (ty - self.reach) * T, (ty + self.reach + 1) * T
        verts, edges = [], []
        for k in range(tx - self.reach, tx + self.reach + 2):
            verts += [(k * T, y0, c.z), (k * T, y1, c.z)]
            edges.append((len(verts) - 2, len(verts) - 1))
        for k in range(ty - self.reach, ty + self.reach + 2):
            verts += [(x0, k * T, c.z), (x1, k * T, c.z)]
            edges.append((len(verts) - 2, len(verts) - 1))
        old = bpy.data.objects.get("tile grid")
        if old:
            bpy.data.objects.remove(old)
        me = bpy.data.meshes.new("tile grid")
        me.from_pydata(verts, edges, [])
        ob = bpy.data.objects.new("tile grid", me)
        ob["cp77_kind"] = "grid"
        ob.hide_select = True
        ob.show_in_front = True
        _collection(context).objects.link(ob)
        return {"FINISHED"}


# ----------------------------------------------------------------------------- export


def collect(context):
    """World-space triangles and links from the visible author objects."""
    dg = context.evaluated_depsgraph_get()
    tris, links = [], []
    for ob in context.scene.objects:
        kind = ob.get("cp77_kind")
        if kind not in (AUTHOR, LINKS) or ob.type != "MESH" or not ob.visible_get():
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            mw = ob.matrix_world
            co = [tuple(mw @ v.co) for v in me.vertices]
            get = lambda name, dom: [a.value for a in me.attributes[name].data] if name in me.attributes and \
                me.attributes[name].domain == dom else None
            if kind == AUTHOR:
                area, flags, typ = get("area", "FACE"), get("flags", "FACE"), get("type", "FACE")
                me.calc_loop_triangles()
                for lt in me.loop_triangles:
                    i = lt.polygon_index
                    a = area[i] if area else 0
                    f = flags[i] if flags else 0
                    surf = dict(authoring.DEFAULT_SURFACE) if a == 0 and f == 0 else \
                        dict(area=a, flags=f, type=typ[i] if typ else 0)
                    tris.append(tuple(co[v] for v in lt.vertices) + (surf,))
            else:
                area, flags, bidir = get("area", "EDGE"), get("flags", "EDGE"), get("bidir", "EDGE")
                for e in me.edges:
                    i = e.index
                    opt = dict(authoring.DEFAULT_LINK)
                    if area and area[i]:
                        opt["area"], opt["flags"] = area[i], flags[i] if flags else opt["flags"]
                        opt["bidir"] = bidir[i] if bidir else 1
                    links.append((co[e.vertices[0]], co[e.vertices[1]], opt))
        finally:
            ev.to_mesh_clear()
    return tris, links


def _registry_path():
    return os.path.join(bpy.utils.user_resource("CONFIG", path="cp77_navmesh", create=True), "export_names.json")


def claim_name(safe, blend):
    """Each export name (which namespaces the node refs, link userIds and depot
    paths) belongs to one .blend. Returns the other .blend if the name is taken."""
    path = _registry_path()
    try:
        with open(path) as fh:
            reg = json.load(fh)
    except (OSError, ValueError):
        reg = {}
    owner = reg.get(safe)
    if owner and os.path.normcase(owner) != os.path.normcase(blend) and os.path.isfile(owner):
        return owner
    reg[safe] = blend
    with open(path, "w") as fh:
        json.dump(reg, fh, indent=1, sort_keys=True)
    return None


class CP77NAV_OT_export(bpy.types.Operator):
    bl_idname = "cp77nav.export_navmesh"
    bl_label = "Export Navmesh Mod"
    bl_description = ("Build the visible navmesh floors and links into a mod: tiles cut on the 32.4 m grid, "
                      "a navigation sector on its own layer, and an ArchiveXL streaming block")
    bl_options = {"REGISTER"}
    mod_name: StringProperty(name="Mod name", default="my_navmesh")
    out_dir: StringProperty(name="Output folder", subtype="DIR_PATH", default="//navmesh_out")
    layer: IntProperty(name="Detour layer", default=1, min=1, max=255,
                       description="1+: your own layer, so the game's layer-0 navmesh is left alone")
    check_game: BoolProperty(name="Check link ends on game navmesh", default=True)

    def invoke(self, context, event):
        if bpy.data.filepath and self.mod_name == "my_navmesh":
            self.mod_name = bpy.path.display_name_from_filepath(bpy.data.filepath).replace(" ", "_")
        return context.window_manager.invoke_props_dialog(self, width=420)

    def execute(self, context):
        prefs = _prefs(context)
        if not prefs.framework_dir:
            self.report({"ERROR"}, "Set the navmesh framework folder in the add-on preferences")
            return {"CANCELLED"}
        if not bpy.data.filepath:
            self.report({"ERROR"}, "Save the .blend first: the export name is tied to it, so it can't clash with another export")
            return {"CANCELLED"}
        safe = authoring.safe_name(self.mod_name)
        owner = claim_name(safe, bpy.path.abspath(bpy.data.filepath))
        if owner:
            self.report({"ERROR"}, "Export name '%s' already belongs to %s. Its node refs, link IDs and depot paths "
                                   "would clash: pick another name" % (safe, owner))
            return {"CANCELLED"}
        tris, links = collect(context)
        game_tris = None
        if self.check_game and links and prefs.game_dir:
            game_tris = authoring.game_tris_lookup(core, core.Game(bpy.path.abspath(prefs.game_dir)))
        lines = []
        try:
            rep = authoring.build_mod(tris, links, self.mod_name, bpy.path.abspath(self.out_dir),
                                      bpy.path.abspath(prefs.framework_dir), self.layer, game_tris,
                                      log=lines.append)
        except Exception as e:
            self.report({"ERROR"}, "%s: %s" % (type(e).__name__, e))
            return {"CANCELLED"}
        lines = ["archive: " + rep["archive"], "sector: " + rep["sector"],
                 "tiles (layer %d): %s" % (rep["layer"], rep["tiles"]),
                 "triangles: %d drawn -> %d after cutting at tile borders" % (rep["source_triangles"], rep["triangles"])]
        lines += ["link %d -> %s  (userId %d, %s)" % (l["index"], l["lands_on"], l["user_id"], l["ref"]) for l in rep["links"]]
        lines += ["WARNING: " + w for w in rep["warnings"]]
        lines.append("Install: copy the .archive and .archive.xl into <game>\\archive\\pc\\mod")
        txt = bpy.data.texts.get("cp77nav export report") or bpy.data.texts.new("cp77nav export report")
        txt.from_string("\n".join(lines))
        for ln in lines:
            print(ln)
        self.report({"WARNING"} if rep["warnings"] else {"INFO"},
                    "exported %d tiles, %d links%s (see text 'cp77nav export report')" % (
                        len(rep["tiles"]), len(rep["links"]), ", %d warnings" % len(rep["warnings"]) if rep["warnings"] else ""))
        return {"FINISHED"}


# ----------------------------------------------------------------------------- panel


class CP77NAV_PT_author(bpy.types.Panel):
    bl_label = "Navmesh Authoring"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CP77 Nav"

    def draw(self, context):
        lay = self.layout
        col = lay.column(align=True)
        col.label(text="Reference")
        col.operator(CP77NAV_OT_render_reference.bl_idname, icon="IMAGE_DATA")
        col.operator(CP77NAV_OT_reference_image.bl_idname, icon="IMAGE_REFERENCE")
        col.operator(CP77NAV_OT_tile_grid.bl_idname, icon="MESH_GRID")
        col.separator()
        col.label(text="Draw")
        col.operator(CP77NAV_OT_new_navmesh.bl_idname, icon="MESH_PLANE")
        col.operator(CP77NAV_OT_new_links.bl_idname, icon="LINKED")
        col.separator()
        col.operator(CP77NAV_OT_export.bl_idname, icon="EXPORT")
        ob = context.edit_object
        if ob is None:
            ob = context.active_object
            if ob is not None and ob.get("cp77_kind") == LINKS:
                lay.box().label(text="Edit Mode: select links to set their type")
            return
        if ob.get("cp77_kind") == LINKS:
            self.draw_links(lay.box(), ob)
            return
        if ob.get("cp77_kind") != AUTHOR:
            return
        bm = bmesh.from_edit_mesh(ob.data)
        f = bm.faces.active if bm.faces.active and bm.faces.active.select else next((f for f in bm.faces if f.select), None)
        box = lay.box()
        if f is None:
            box.label(text="Select faces to see / set their surface")
            return
        vals = {k: (f[bm.faces.layers.int[k]] if bm.faces.layers.int.get(k) is not None else 0) for k in ("area", "flags", "type")}
        box.label(text="Active face: area %d, flags %d (%s), type %d" % (vals["area"], vals["flags"],
                                                                         core.bits(vals["flags"], 16), vals["type"]))
        if vals["area"] == 0 and vals["flags"] == 0:
            box.label(text="(0 / 0 exports as the default 3 / 3 / 0)")
        op = box.operator(CP77NAV_OT_set_surface.bl_idname, text="Set selected: floor 3 / 3 / 0")
        op.area, op.flags, op.type = 3, 3, 0
        box.operator(CP77NAV_OT_set_surface.bl_idname, text="Set selected...").ask = True

    def draw_links(self, box, ob):
        bm = bmesh.from_edit_mesh(ob.data)
        la, lf = bm.edges.layers.int.get("area"), bm.edges.layers.int.get("flags")
        vals = {(e[la] if la is not None else 0, e[lf] if lf is not None else 0) for e in bm.edges if e.select}
        if not vals:
            box.label(text="Select links (edges) to see / set their type")
            return
        kinds = {authoring.link_kind(*v) for v in vals}
        kind = kinds.pop() if len(kinds) == 1 else None
        if kind:
            text = kind[1]
        elif len(vals) == 1:
            text = "Other (area %d, flags %d)" % next(iter(vals))
        else:
            text = "Mixed"
        box.label(text="Link Type (Area #)")
        box.operator_menu_enum(CP77NAV_OT_set_link.bl_idname, "kind", text=text)


classes = (CP77NAV_OT_reference_image, CP77NAV_OT_render_reference, CP77NAV_OT_new_navmesh, CP77NAV_OT_new_links,
           CP77NAV_OT_set_surface, CP77NAV_OT_set_link, CP77NAV_OT_tile_grid, CP77NAV_OT_export, CP77NAV_PT_author)
