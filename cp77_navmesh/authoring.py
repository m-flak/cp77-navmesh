"""Turns hand-authored navmesh into a mod (no Blender dependency).

Input is in game coordinates (x, y, z; z up), the same as Blender's:
  tris:  [((x, y, z), (x, y, z), (x, y, z), dict(area, flags, type)), ...]
  links: [((x, y, z), (x, y, z), dict(area, flags, bidir, rad)), ...]

Triangles are wound the game's way (clockwise seen from above), cut on the
game's 32.4 m tile grid, built into Detour tiles on a layer of their own, and
packaged as a navigation sector + ArchiveXL streaming block. The tile and sector
writing is done by the cyberpunk-navmesh-framework's tools (detour, navmod,
rdar), loaded from a local clone; links need its add_offmesh().
"""
import math
import os
import sys

TILE = 32.4
DEFAULT_SURFACE = dict(area=3, flags=3, type=0)        # the game's ordinary floor
DEFAULT_LINK = dict(area=10, flags=3, bidir=1, rad=1.0)  # the game's plain door links
# Every area number seen on the game's links. A plain link stores no
# worldOffMeshConnectionType, only an area and flags. The game's own ladder, jump and
# elevator links nearly always have a smart object too, which the framework doesn't
# write, so here they are for experiments. All use flags 3, so only the area changes
# between tests (the game mostly gives ladders and jumps flags 0, elevators 2).
# (key, label, description, area, flags)
LINK_KINDS = (
    ("DOOR", "Door (10)", "The game's plain door link", 10, 3),
    ("FLOOR", "Floor (3)", "Joins navmesh islands. Area 3 for this is a guess: it's the ordinary floor's area", 3, 3),
    ("LADDER", "Ladder (11)", "Experiment: exported without the smart object the game's ladders have", 11, 3),
    ("JUMP", "Jump (12)", "Experiment: exported without the smart object the game's jumps have", 12, 3),
    ("ELEVATOR", "Elevator (14)", "Experiment: exported without the smart object the game's elevators have", 14, 3),
    ("AREA_16", "Unknown (16)", "The game has a few of these; meaning unknown", 16, 3),
    ("AREA_17", "Unknown (17)", "The game has a few of these; meaning unknown", 17, 3),
)
CLIMB = 0.6                                              # Human agent's walkable climb


def link_kind(area, flags):
    """The LINK_KINDS entry with this area and flags, or None. Area 0 is an edge
    nobody has set (one just drawn), which exports as the default door link."""
    if area == 0:
        area, flags = DEFAULT_LINK["area"], DEFAULT_LINK["flags"]
    return next((k for k in LINK_KINDS if k[3:] == (area, flags)), None)


def load_framework(tools_dir):
    """Imports the framework's detour, navmod and rdar modules from its tools folder."""
    tools_dir = os.path.abspath(tools_dir)
    if os.path.basename(tools_dir) != "tools":
        tools_dir = os.path.join(tools_dir, "tools")
    if not os.path.isfile(os.path.join(tools_dir, "navmod.py")):
        raise FileNotFoundError("navmesh framework tools not found in " + tools_dir)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import detour
    import navmod
    import rdar
    return detour, navmod, rdar


# ----------------------------------------------------------------------------- geometry


def signed_area(a, b, c):
    """Twice the signed area in x/y: > 0 counter-clockwise seen from above."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])


def clockwise(a, b, c):
    return (a, b, c) if signed_area(a, b, c) <= 0 else (a, c, b)


def slope_deg(a, b, c):
    u = [b[k] - a[k] for k in range(3)]
    v = [c[k] - a[k] for k in range(3)]
    n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    ln = math.sqrt(sum(x * x for x in n))
    return 90.0 if ln == 0 else math.degrees(math.acos(min(1.0, abs(n[2]) / ln)))


def _cut(p, q, axis, value):
    """Where edge p-q crosses axis = value. Computed from the endpoints in a fixed
    order, so the two triangles sharing an edge get the identical point."""
    a, b = (p, q) if p <= q else (q, p)
    t = (value - a[axis]) / (b[axis] - a[axis])
    r = [a[k] + (b[k] - a[k]) * t for k in range(3)]
    r[axis] = value
    return tuple(r)


def _clip(poly, axis, value, keep_above):
    out = []
    for i, p in enumerate(poly):
        q = poly[(i + 1) % len(poly)]
        pin = p[axis] >= value if keep_above else p[axis] <= value
        qin = q[axis] >= value if keep_above else q[axis] <= value
        if pin:
            out.append(p)
        if pin != qin:
            out.append(_cut(p, q, axis, value))
    return out


def split_on_grid(tris):
    """{(tx, ty): [(a, b, c, surface), ...]}: triangles cut at tile borders,
    clockwise from above."""
    tiles = {}
    for a, b, c, surf in tris:
        xs, ys = (a[0], b[0], c[0]), (a[1], b[1], c[1])
        for tx in range(math.floor(min(xs) / TILE), math.floor(max(xs) / TILE) + 1):
            for ty in range(math.floor(min(ys) / TILE), math.floor(max(ys) / TILE) + 1):
                x0, y0 = tx * TILE, ty * TILE
                poly = [a, b, c]
                for axis, value, above in ((0, x0, True), (0, x0 + TILE, False),
                                           (1, y0, True), (1, y0 + TILE, False)):
                    poly = _clip(poly, axis, value, above) if poly else poly
                for i in range(1, len(poly) - 1):
                    t = clockwise(poly[0], poly[i], poly[i + 1])
                    if abs(signed_area(*t)) > 1e-6:
                        tiles.setdefault((tx, ty), []).append(t + (surf,))
    return tiles


def _closest_on_tri_xy(p, a, b, c):
    """Closest point to p (x/y) on triangle a-b-c, with the triangle's height there."""
    d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
    if d == 0:
        return None
    l1 = ((b[1] - c[1]) * (p[0] - c[0]) + (c[0] - b[0]) * (p[1] - c[1])) / d
    l2 = ((c[1] - a[1]) * (p[0] - c[0]) + (a[0] - c[0]) * (p[1] - c[1])) / d
    l3 = 1 - l1 - l2
    if min(l1, l2, l3) >= 0:
        return (p[0], p[1], l1 * a[2] + l2 * b[2] + l3 * c[2])
    best = None
    for u, v in ((a, b), (b, c), (c, a)):
        ex, ey = v[0] - u[0], v[1] - u[1]
        ll = ex * ex + ey * ey
        t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p[0] - u[0]) * ex + (p[1] - u[1]) * ey) / ll))
        q = (u[0] + ex * t, u[1] + ey * t, u[2] + (v[2] - u[2]) * t)
        d2 = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
        if best is None or d2 < best[0]:
            best = (d2, q)
    return best[1]


def lands_on(p, tris, rad=1.0, climb=CLIMB):
    """Detour's landing test for an off-mesh end: a polygon within rad (x/y) and
    climb (height) of p. Returns (distance, height difference) or None."""
    best = None
    for t in tris:
        q = _closest_on_tri_xy(p, t[0], t[1], t[2])
        if q is None:
            continue
        dxy = math.hypot(q[0] - p[0], q[1] - p[1])
        dz = p[2] - q[2]
        if dxy <= rad and abs(dz) <= climb and (best is None or dxy < best[0]):
            best = (dxy, dz)
    return best


def open_edges(t, tol=0.01, near=0.05):
    """Problems in a built tile's wall edges (edges with no neighbour and no portal),
    which NPCs treat as walls: (t_junctions, near_seams), each a list of game points.
    t_junction: a vertex lying inside a wall edge (an edge split on one side only,
    e.g. by a knife or boolean cut). near_seam: two wall edges with their ends within
    `near` m of each other but not merged (Merge by Distance fixes it)."""
    v = t.verts                                   # Detour order: x, height, y
    walls = []
    for p in t.polys:
        if p["type"] == 1:
            continue
        vs = p["verts"]
        for j in range(len(vs)):
            if p["neis"][j] == 0:
                walls.append((vs[j], vs[(j + 1) % len(vs)]))
    cell = 1.0
    grid = {}
    for i, (x, _h, y) in enumerate(v):
        grid.setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(i)

    def near_verts(x, y):
        cx, cy = math.floor(x / cell), math.floor(y / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                yield from grid.get((cx + dx, cy + dy), ())

    tj, seams = [], []
    ends = {}
    for a, b in walls:
        ends.setdefault(a, []).append((a, b))
        ends.setdefault(b, []).append((a, b))
    for a, b in walls:
        pa, pb = v[a], v[b]
        d = [pb[k] - pa[k] for k in range(3)]
        ll = sum(x * x for x in d)
        if ll == 0:
            continue
        cand = set()
        steps = max(1, int(math.sqrt(ll) / cell) + 1)
        for s_ in range(steps + 1):
            f = s_ / steps
            cand.update(near_verts(pa[0] + d[0] * f, pa[2] + d[2] * f))
        for c in cand:
            if c in (a, b):
                continue
            pc = v[c]
            tt = sum((pc[k] - pa[k]) * d[k] for k in range(3)) / ll
            if not 0.001 < tt < 0.999:
                continue
            q = [pa[k] + d[k] * tt for k in range(3)]
            if math.dist(q, pc) < tol:
                tj.append((pc[0], pc[2], pc[1]))
        # a wall edge running back along this one, ends close but not shared
        for c in near_verts(pa[0], pa[2]):
            if c == a or c not in ends or math.dist(v[c], pa) > near:
                continue
            for e in ends[c]:
                o = e[1] if e[0] == c else e[0]
                if o != b and math.dist(v[o], pb) <= near:
                    seams.append((pa[0], pa[2], pa[1]))
    return sorted(set(tj)), sorted(set(seams))


# ----------------------------------------------------------------------------- build


def _pts(ps, n=3):
    return "; ".join("%.2f, %.2f, %.2f" % p for p in ps[:n]) + (" ..." if len(ps) > n else "")


def tile_of(p):
    return (math.floor(p[0] / TILE), math.floor(p[1] / TILE))


def game_tris_lookup(core, game, radius=4.0):
    """A function p -> the game's own ground triangles near p (core: this package's
    core module, game: core.Game)."""
    def lookup(p):
        out = []
        for t in core.tiles_around(game, p[0], p[1], radius, ("Human",), log=lambda m: None):
            for poly in t["polys"]:
                if poly["type"] != 1:
                    out.append(tuple(core.to_game(t["verts"][v]) for v in poly["verts"]))
        return out
    return lookup


def safe_name(mod_name):
    """The export name as used in node refs ($/<name>/#...) and depot paths
    (mod\\<name>\\navmesh\\...). It namespaces every ID the export makes, so two
    exports must never share one."""
    return "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in mod_name.lower()) or "navmesh"


def build_mod(tris, links, mod_name, out_dir, framework_dir, layer=1, game_tris=None, log=print):
    """Builds the mod. game_tris: optional p -> game triangles near p, to check that
    link ends land on the game's navmesh. Returns a report dict; raises ValueError
    on blocking problems."""
    detour, navmod, rdar = load_framework(framework_dir)
    safe = safe_name(mod_name)
    mod_dir = "mod\\%s\\navmesh" % safe
    warnings = []

    steep = sum(1 for a, b, c, _ in tris if slope_deg(a, b, c) > 45.0)
    if steep:
        warnings.append("%d triangles are steeper than 45 degrees" % steep)
    by_tile = split_on_grid(tris)
    if not by_tile:
        raise ValueError("no walkable triangles to export")

    tiles = {}
    for key, ts in sorted(by_tile.items()):
        t = detour.tile_from_triangles(key[0], key[1], [x[:3] for x in ts], agent=detour.HUMAN, layer=layer)
        for poly, x in zip(t.polys, ts):
            poly["area"], poly["flags"], poly["type"] = x[3]["area"], x[3]["flags"], x[3]["type"]
        tiles[key] = t
        tj, seams = open_edges(t)
        if tj:
            warnings.append("tile %s: %d T-junction(s) (a vertex inside another face's edge: NPCs see "
                            "an invisible wall there), e.g. at %s" % (key, len(tj), _pts(tj)))
        if seams:
            warnings.append("tile %s: %d unmerged seam(s) (edges within 5 cm but not joined: "
                            "Merge by Distance), e.g. at %s" % (key, len(seams), _pts(seams)))

    link_report = []
    if links:
        if not hasattr(detour, "add_offmesh"):
            raise ValueError("this navmesh framework has no add_offmesh(): use the offmesh-link-writer branch")
        for i, (p, q, opt) in enumerate(links):
            # the start is whichever end is nearer the authored navmesh (p if equal): next to
            # a small floor, the game's end can be within rad of it too
            on_p = lands_on(p, by_tile.get(tile_of(p), []), opt["rad"])
            on_q = lands_on(q, by_tile.get(tile_of(q), []), opt["rad"])
            near = lambda hit: (hit[0], abs(hit[1]))
            if on_p and (not on_q or near(on_p) <= near(on_q)):
                start, end, on_end = p, q, on_q
            elif on_q:
                start, end, on_end = q, p, on_p
            else:
                raise ValueError("link %d: neither end is within %.1f m of the authored navmesh" % (i, opt["rad"]))
            sk = tile_of(start)
            # snap the start onto the nearest authored triangle of its tile
            best = None
            for tri in by_tile[sk]:
                c = _closest_on_tri_xy(start, *tri[:3])
                if c is not None:
                    d = math.hypot(c[0] - start[0], c[1] - start[1]) + abs(c[2] - start[2])
                    if best is None or d < best[0]:
                        best = (d, c)
            start = best[1]
            ref = "$/%s/#navmesh_link_%d" % (safe, i)
            uid = navmod.node_ref_hash(ref)
            detour.add_offmesh(tiles[sk], start, end, uid, rad=opt["rad"], area=opt["area"],
                               flags=opt["flags"], bidir=bool(opt["bidir"]))
            where = "authored navmesh" if on_end else None
            if game_tris is not None and (on_end is None or on_end[0] > 0.0):
                hit = lands_on(end, game_tris(end), opt["rad"])
                if hit and (on_end is None or near(hit) < near(on_end)):
                    where = "game navmesh (%.2f m away, %.2f m above)" % hit
            if where is None:
                msg = "link %d: end %.2f, %.2f, %.2f lands on no navmesh%s" % (
                    (i,) + tuple(end) + ("" if game_tris else " of ours (game not checked)",))
                warnings.append(msg)
                where = "NOTHING"
            # the game also lists a link's params in the tile its end lands in (when that
            # tile is another of ours), as shipped tiles do for links crossing a tile edge
            ek = tile_of(end)
            if ek != sk and ek in tiles:
                tiles[ek].offmesh_params.append(dict(tiles[sk].offmesh_params[-1]))
            link_report.append(dict(index=i, ref=ref, user_id=uid, start=start, end=end, lands_on=where))
        for t in tiles.values():
            if t.offmesh:
                detour.finish(t)

    sector_path = mod_dir + "\\%s.streamingsector" % safe
    block_path = mod_dir + "\\%s.streamingblock" % safe
    resources = navmod.split_resources(tiles, mod_dir + "\\%s_{rx}_{ry}_0.navmesh" % safe)
    for i, r in enumerate(resources):
        r["ref"] = "$/%s/#navmesh_node_%d" % (safe, i)
    sec, centre, _half = navmod.build_sector(safe, resources)
    blk = navmod.build_block([(sector_path, centre)])
    files = []
    for path, f in ((sector_path, sec), (block_path, blk)):
        data, bufs = f.segments()
        files.append((path, data, bufs))
    os.makedirs(out_dir, exist_ok=True)
    archive = os.path.join(out_dir, safe + ".archive")
    rdar.write(archive, files)
    with open(os.path.join(out_dir, safe + ".archive.xl"), "w", newline="\r\n") as fh:
        fh.write("streaming:\n  blocks:\n    - " + block_path + "\n")
    for path, f in ((sector_path, sec), (block_path, blk)):
        p = os.path.join(out_dir, "raw", *path.split("\\"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(f.write())
    report = dict(archive=archive, sector=sector_path, tiles=sorted(tiles), layer=layer,
                  triangles=sum(len(v) for v in by_tile.values()), source_triangles=len(tris),
                  links=link_report, warnings=warnings, node=centre)
    for w in warnings:
        log("WARNING: " + w)
    return report
