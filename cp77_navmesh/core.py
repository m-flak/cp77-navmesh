"""Reads Cyberpunk 2077's navmesh straight from the game archives.

Pure Python (no dependencies). Decompression uses the game's own Oodle DLL
(bin\\x64\\oo2ext_7_win64.dll), so this runs on Windows only.

Command line:
    python core.py dump --game "T:\\...\\Cyberpunk 2077" --at X Y [--radius 40] [--out nav.json]

Format notes (patch 2.x):
  navigation_<..>.streamingsector  (listed in ...\\blocks\\all.streamingblock)
    worldNavigationTileResource  agentSize, tilesData[], tileBuffers[] (one Detour tile each)
    tilesData[i].offMeshConnections  worldOffMeshConnectionsData: the Detour
        off-mesh params (verts, radii, flags, areas, directions, ids) plus
        globalNodeIDs[] (ids[i] == globalNodeIDs[i].hash) and userData[] handles
        (worldOffMeshUserData / worldOffMeshSmartObjectUserData).
  Detour tile: header 100 bytes, verts, polys (20 bytes, 3 verts each), links,
    detail meshes, detail verts, detail tris, BV nodes, off-mesh connections
    (40 bytes: pos[6] f32, rad f32, poly u16, flags u8, side u8, userId u64).
  Detour vectors are (x, height, y) in game terms; the game and Blender are z-up.
"""
import ctypes
import glob
import json
import os
import struct
import sys

TILE = 32.4
FIXED_POINT = 1 << 17   # WorldPosition FixedPoint.Bits scale

# ----------------------------------------------------------------------------- hashing


def fnv1a64(s):
    h = 0xCBF29CE484222325
    for b in s.encode():
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def depot_hash(path):
    return fnv1a64(path.lower().replace("/", "\\"))


# ----------------------------------------------------------------------------- oodle


class Oodle:
    def __init__(self, game):
        dll = os.path.join(game, "bin", "x64", "oo2ext_7_win64.dll")
        if not os.path.isfile(dll):
            raise FileNotFoundError("Oodle DLL not found: " + dll)
        fn = ctypes.WinDLL(dll).OodleLZ_Decompress
        fn.restype = ctypes.c_int64
        fn.argtypes = ([ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p, ctypes.c_int64]
                       + [ctypes.c_int] * 3 + [ctypes.c_void_p] * 6 + [ctypes.c_int])
        self._fn = fn

    def segment(self, zsize, size, data):
        if zsize == size:
            return data
        if data[:4] != b"KARK":
            raise ValueError("compressed segment without KARK header")
        n = struct.unpack_from("<I", data, 4)[0]
        out = ctypes.create_string_buffer(n)
        got = self._fn(data[8:], len(data) - 8, out, n, 1, 0, 0, None, None, None, None, None, None, 3)
        if got != n:
            raise ValueError("Oodle decompression failed (%d of %d bytes)" % (got, n))
        return out.raw


# ----------------------------------------------------------------------------- archives


class Archive:
    def __init__(self, path):
        self.path = path
        self.fh = open(path, "rb")
        magic, _ver, ipos, _isize = struct.unpack("<IIQI", self.fh.read(20))
        if magic != 0x52414452:
            raise ValueError("not an RDAR archive: " + path)
        self.fh.seek(ipos)
        _a, _b, _crc, nfiles, nsegs, _ndeps = struct.unpack("<IIQIII", self.fh.read(28))
        raw = self.fh.read(56 * nfiles)
        self.files = {}
        for i in range(nfiles):
            h, _ts, _inl, s0, s1 = struct.unpack_from("<QqIII", raw, 56 * i)
            self.files[h] = (s0, s1)
        raw = self.fh.read(16 * nsegs)
        self.segs = [struct.unpack_from("<QII", raw, 16 * i) for i in range(nsegs)]

    def segments(self, h):
        s0, s1 = self.files[h]
        out = []
        for off, z, s in self.segs[s0:s1]:
            self.fh.seek(off)
            out.append((z, s, self.fh.read(z)))
        return out


class Game:
    def __init__(self, game_dir):
        self.dir = game_dir
        self.oodle = Oodle(game_dir)
        self.archives = []
        # ep1 first: its files override the base game's (e.g. blocksll.streamingblock)
        for sub in ("ep1", "content"):
            for p in sorted(glob.glob(os.path.join(game_dir, "archive", "pc", sub, "*.archive"))):
                self.archives.append(Archive(p))
        if not self.archives:
            raise FileNotFoundError("no archives under " + os.path.join(game_dir, "archive", "pc"))

    def has(self, path):
        h = depot_hash(path)
        return any(h in a.files for a in self.archives)

    def read_cr2w(self, path):
        h = depot_hash(path)
        for a in self.archives:
            if h in a.files:
                segs = [self.oodle.segment(*s) for s in a.segments(h)]
                return CR2W(segs[0], segs[1:])
        raise KeyError(path)


# ----------------------------------------------------------------------------- CR2W

PRIM = {"Int8": "b", "Uint8": "B", "Int16": "h", "Uint16": "H", "Int32": "i", "Uint32": "I",
        "Int64": "q", "Uint64": "Q", "Float": "f", "Double": "d", "Bool": "?"}


class Handle(int):
    """A handle: 1-based export index."""


class CR2W:
    def __init__(self, data, buffers):
        if data[:4] != b"CR2W":
            raise ValueError("not a CR2W file")
        tabs = [struct.unpack_from("<III", data, 40 + 12 * i) for i in range(10)]
        so, sl, _ = tabs[0]
        sb = data[so:so + sl]

        def s(o):
            return sb[o:sb.index(b"\0", o)].decode("utf-8", "replace")

        self.names = [s(struct.unpack_from("<I", data, tabs[1][0] + 8 * i)[0]) for i in range(tabs[1][1])]
        self.imports = [s(struct.unpack_from("<I", data, tabs[2][0] + 8 * i)[0]) for i in range(tabs[2][1])]
        self.exports = []   # (class name, {prop: (type, raw)}, trailing bytes)
        for i in range(tabs[4][1]):
            ci, _fl, _par, size, off, _t, _c = struct.unpack_from("<HHIIIiI", data, tabs[4][0] + 24 * i)
            props, end = self._props(data, off)
            self.exports.append((self.names[ci], props, data[end:off + size]))
        self.buffers = buffers

    def _props(self, data, off):
        if data[off] != 0:
            raise ValueError("unexpected class prefix at %d" % off)
        p, props = off + 1, {}
        while True:
            n = struct.unpack_from("<H", data, p)[0]
            p += 2
            if n == 0:
                return props, p
            t, size = struct.unpack_from("<HI", data, p)
            p += 6
            props[self.names[n]] = (self.names[t], data[p:p + size - 4])
            p += size - 4

    def value(self, typ, raw):
        """Decodes a property value into Python data (structs become dicts)."""
        if typ in PRIM:
            return struct.unpack("<" + PRIM[typ], raw)[0]
        if typ == "CName":
            return self.names[struct.unpack("<H", raw)[0]]
        if typ.startswith(("handle:", "whandle:")):
            return Handle(struct.unpack("<I", raw)[0])
        if typ.startswith(("rRef:", "raRef:")):
            i = struct.unpack("<H", raw)[0]
            return self.imports[i - 1] if 0 < i <= len(self.imports) else None
        if typ.startswith("array:"):
            inner = typ[6:]
            n = struct.unpack_from("<I", raw)[0]
            if inner in PRIM:
                return list(struct.unpack_from("<%d%s" % (n, PRIM[inner]), raw, 4))
            if inner == "DataBuffer":
                return list(struct.unpack_from("<%dI" % n, raw, 4))
            if inner.startswith(("handle:", "whandle:")):
                return [Handle(v) for v in struct.unpack_from("<%dI" % n, raw, 4)]
            if inner == "CName" or (n and len(raw) == 4 + 2 * n and raw[4] != 0):
                return [self.names[v] for v in struct.unpack_from("<%dH" % n, raw, 4)]
            out, p = [], 4
            for _ in range(n):
                props, p = self._props(raw, p)
                out.append(self.struct_value(props))
            return out
        if len(raw) == 2 and raw != b"\0\0":
            i = struct.unpack("<H", raw)[0]       # enum value, stored as a CName
            return self.names[i] if i < len(self.names) else i
        if raw[:1] == b"\0":
            return self.struct_value(self._props(raw, 0)[0])
        return {"$raw": raw.hex(), "$type": typ}

    def struct_value(self, props):
        out = {}
        for k, (t, r) in props.items():
            try:
                out[k] = self.value(t, r)
            except Exception:
                out[k] = {"$raw": r.hex(), "$type": t}
        return out

    def export(self, handle):
        cls, props = self.exports[handle - 1][:2]
        return cls, self.struct_value(props)

    def buffer(self, ref):
        """A DataBuffer property value (0x80000000 | 1-based buffer index)."""
        return self.buffers[(ref & 0x7FFFFFFF) - 1]


# ----------------------------------------------------------------------------- Detour tile

POLY_TYPES = {0: "ground", 1: "off-mesh connection", 2: "unknown (CDPR)", 3: "unknown"}
SIDES = {0: "+x", 1: "+x+y", 2: "+y", 3: "-x+y", 4: "-x", 5: "-x-y", 6: "-y", 7: "+x-y", 0xFF: "inside tile"}


def read_tile(b):
    h = struct.unpack_from("<4s14I", b, 0)
    if h[0] != b"VAND":
        raise ValueError("not a Detour tile")
    (_, version, x, y, layer, user_id, npoly, nvert, nlink, ndm, ndv, ndt, nbv, noff, off_base) = h
    signed = lambda v: v - (1 << 32) if v >= 1 << 31 else v
    f = struct.unpack_from("<10f", b, 60)
    t = dict(x=signed(x), y=signed(y), layer=layer, version=version, user_id=user_id,
             agent=list(f[0:3]), bmin=list(f[3:6]), bmax=list(f[6:9]), quant=f[9],
             off_mesh_base=off_base, max_links=nlink, size=len(b))
    p = 100
    t["verts"] = [struct.unpack_from("<3f", b, p + 12 * i) for i in range(nvert)]
    p += 12 * nvert
    polys = []
    for i in range(npoly):
        first_link, = struct.unpack_from("<I", b, p)
        vs = struct.unpack_from("<3H", b, p + 4)
        ns = struct.unpack_from("<3H", b, p + 10)
        flags, vc, at = struct.unpack_from("<HBB", b, p + 16)
        polys.append(dict(index=i, offset=p, first_link=first_link, verts=list(vs[:vc]), neis=list(ns[:vc]),
                          flags=flags, area_and_type=at, area=at & 0x3F, type=at >> 6, vcount=vc))
        p += 20
    t["polys"] = polys
    p += 16 * nlink + 12 * ndm + 12 * ndv + 4 * ndt + 16 * nbv
    offs = []
    for i in range(noff):
        f7 = struct.unpack_from("<7f", b, p)
        poly, flags, side, uid = struct.unpack_from("<HBBQ", b, p + 28)
        offs.append(dict(index=i, offset=p, start=list(f7[0:3]), end=list(f7[3:6]), rad=f7[6], poly=poly,
                         flags=flags, side=side, user_id=uid, raw=b[p:p + 40].hex()))
        p += 40
    t["offmesh"] = offs
    if p != len(b):
        raise ValueError("tile size mismatch: read %d of %d bytes" % (p, len(b)))
    return t


def to_game(v):
    """Detour (x, height, y) -> game / Blender (x, y, z)."""
    return (v[0], v[2], v[1])


# ----------------------------------------------------------------------------- world lookup

BLOCKS = [r"base\worlds\03_night_city\_compiled\default\blocks\all.streamingblock"]  # EP1 ships the live copy


def navigation_sectors(game):
    """[(path, box min xyz, box max xyz)] for every navigation sector in the world blocks."""
    out = []
    for bp in BLOCKS:
        if not game.has(bp):
            continue
        f = game.read_cr2w(bp)
        block = f.struct_value(f.exports[0][1])
        for d in block.get("descriptors", []):
            path = d.get("data")
            if not path or "\\navigation_" not in path:
                continue
            box = d.get("streamingBox", {})
            mn = [box.get("Min", {}).get(k, 0.0) for k in "XYZ"]
            mx = [box.get("Max", {}).get(k, 0.0) for k in "XYZ"]
            out.append((path, mn, mx))
    return out


def _world_pos(wt):
    pos = (wt or {}).get("Position", {})
    return [pos.get(k, {}).get("Bits", 0) / FIXED_POINT for k in "xyz"]


def _resolve(f, v, depth=0):
    """Follows handles to their export objects (a few levels deep)."""
    if isinstance(v, Handle):
        if v == 0 or depth > 3:
            return None
        cls, props = f.export(v)
        return {"$class": cls, **{k: _resolve(f, x, depth + 1) for k, x in props.items()}}
    if isinstance(v, list):
        return [_resolve(f, x, depth) for x in v]
    if isinstance(v, dict):
        return {k: _resolve(f, x, depth) for k, x in v.items()}
    return v


def read_sector(game, path, want=None):
    """Decodes a navigation sector. want(tx, ty) -> bool picks tiles (None = all)."""
    f = game.read_cr2w(path)
    out = []
    for cls, props, _tail in f.exports:
        if cls != "worldNavigationTileResource":
            continue
        res = f.struct_value(props)
        agent = res.get("agentSize", "Human")
        refs = res.get("tileBuffers", [])
        for row in res.get("tilesData", []):
            tx, ty = row.get("tileX", 0), row.get("tileY", 0)
            if want and not want(tx, ty):
                continue
            bi = row.get("bufferIndex", 0)
            tile = read_tile(f.buffer(refs[bi]))
            tile.update(sector=path, agent=agent, tile_index=row.get("tileIndex", 0), buffer_index=bi)
            # sector-side off-mesh params, matched to the tile's records by id
            omc = row.get("offMeshConnections") or {}
            params = {}
            ids = omc.get("ids", [])
            for i, uid in enumerate(ids):
                g = lambda k, n=1: omc.get(k, [])[i * n:(i + 1) * n]
                ud = _resolve(f, omc["userData"][i]) if i < len(omc.get("userData", [])) else None
                if ud and "nodeTransform" in ud:
                    ud["nodePosition"] = _world_pos(ud["nodeTransform"])
                params[uid] = dict(param_index=i, verts=g("verts", 6), radius=(g("radii") or [None])[0],
                                   flags=(g("flags") or [None])[0], area=(g("areas") or [None])[0],
                                   direction=(g("directions") or [None])[0], tag_interval=g("tagIntervals", 2),
                                   global_node_id=(omc.get("globalNodeIDs", [])[i:i + 1] or [{}])[0].get("hash"),
                                   user_data=ud)
            for o in tile["offmesh"]:
                o["params"] = params.get(o["user_id"])
                if 0 <= o["poly"] < len(tile["polys"]):
                    pl = tile["polys"][o["poly"]]
                    o["poly_flags"], o["poly_area_and_type"] = pl["flags"], pl["area_and_type"]
            tile["unmatched_params"] = len(set(params) - {o["user_id"] for o in tile["offmesh"]})
            out.append(tile)
    return out


def tiles_around(game, x, y, radius=40.0, agents=("Human",), log=print):
    """Every navmesh tile (all layers) within radius of world (x, y)."""
    tx0, tx1 = int((x - radius) // TILE), int((x + radius) // TILE)
    ty0, ty1 = int((y - radius) // TILE), int((y + radius) // TILE)
    want = lambda tx, ty: tx0 <= tx <= tx1 and ty0 <= ty <= ty1
    cands = [s for s in navigation_sectors(game)
             if s[1][0] - radius <= x <= s[2][0] + radius and s[1][1] - radius <= y <= s[2][1] + radius]
    log("navigation sectors whose streaming box covers the spot: %d" % len(cands))
    tiles, seen = [], set()
    for path, _mn, _mx in cands:
        for t in read_sector(game, path, want):
            key = (t["agent"], t["x"], t["y"], t["layer"])
            if t["agent"] in agents and key not in seen:
                seen.add(key)
                tiles.append(t)
    log("tiles: %d" % len(tiles))
    return tiles


# ----------------------------------------------------------------------------- formatting (shared with Blender)


def bits(v, width, group=4):
    s = format(v, "0%db" % width)
    return " ".join(s[i:i + group] for i in range(0, width, group))


def file_bytes(v, size):
    return " ".join("%02X" % c for c in v.to_bytes(size, "little"))


def set_bits(v):
    return [i for i in range(64) if v >> i & 1]


def describe_u16(v):
    return ["file bytes: " + file_bytes(v, 2), "hex: 0x%04X" % v, "bits: " + bits(v, 16),
            "dec: %d  (lo %d, hi %d)" % (v, v & 0xFF, v >> 8), "set bits: %s" % set_bits(v)]


def describe_u8(v):
    return ["file byte: %02X" % v, "hex: 0x%02X" % v, "bits: " + bits(v, 8), "dec: %d" % v,
            "set bits: %s" % set_bits(v)]


def describe_area_type(v):
    area, typ = v & 0x3F, v >> 6
    return ["file byte: %02X" % v, "hex: 0x%02X" % v,
            "bits: %s | %s  (type | area)" % (format(typ, "02b"), format(area, "06b")),
            "area: %d" % area, "type: %d  %s" % (typ, POLY_TYPES.get(typ, "?"))]


def describe_u64(v):
    return ["dec: %d" % v, "hex: 0x%016X" % v, "file bytes: " + file_bytes(v, 8)]


# ----------------------------------------------------------------------------- reference maps

MAP_KEY = "cp77nav"   # PNG tEXt key holding {"x0", "y1", "mpp", "z"}: world x of the left edge,
                      # world y of the top edge, metres per pixel, suggested plane height
MAP_AREA_COLOURS = {1: (70, 90, 160), 2: (255, 230, 0), 3: (90, 150, 90), 4: (120, 120, 150),
                    5: (160, 120, 80), 15: (140, 90, 150), 16: (0, 255, 255)}
MAP_TYPE2 = (255, 40, 40)
MAP_BACKGROUND = (18, 18, 22)


def write_png(path, width, height, rgb, text=None):
    import zlib
    raw = b"".join(b"\0" + bytes(rgb[3 * width * r:3 * width * (r + 1)]) for r in range(height))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    out = b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    for k, v in (text or {}).items():
        out += ch(b"tEXt", k.encode("latin-1") + b"\0" + v.encode("latin-1"))
    out += ch(b"IDAT", zlib.compress(raw, 6)) + ch(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(out)


def read_png_text(path):
    """tEXt chunks of a PNG as a dict ({} for other files)."""
    out = {}
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return out
    p = 8
    while p + 8 <= len(data):
        n, t = struct.unpack_from(">I4s", data, p)
        if t == b"tEXt":
            k, _, v = data[p + 8:p + 8 + n].partition(b"\0")
            out[k.decode("latin-1")] = v.decode("latin-1")
        if t == b"IEND":
            break
        p += 12 + n
    return out


def render_map(game, x, y, zmin, zmax, path, half=60.0, px=600, log=print):
    """Top-down PNG of the game's Human navmesh around (x, y), polys whose centre
    height is in [zmin, zmax): coloured by area, type 2 in red, lighter = higher.
    The PNG carries its georeference (MAP_KEY), so the add-on places it exactly."""
    mpp = 2 * half / px
    x0, y1 = x - half, y + half
    img = bytearray(bytes(MAP_BACKGROUND) * px * px)
    zbuf = [-1e18] * (px * px)
    n = 0
    for t in tiles_around(game, x, y, half * 1.42, ("Human",), log=lambda m: None):
        for p in t["polys"]:
            if p["type"] == 1:
                continue
            pts = [to_game(t["verts"][v]) for v in p["verts"]]
            if not zmin <= sum(q[2] for q in pts) / 3 < zmax:
                continue
            n += 1
            col = MAP_TYPE2 if p["type"] == 2 else MAP_AREA_COLOURS.get(p["area"], (200, 200, 200))
            P = [((qx - x0) / mpp, (y1 - qy) / mpp, qz) for qx, qy, qz in pts]
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = P
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if d == 0:
                continue
            for yy in range(max(0, int(min(ay, by, cy))), min(px - 1, int(max(ay, by, cy)) + 1) + 1):
                for xx in range(max(0, int(min(ax, bx, cx))), min(px - 1, int(max(ax, bx, cx)) + 1) + 1):
                    u, v = xx + .5, yy + .5
                    l1 = ((by - cy) * (u - cx) + (cx - bx) * (v - cy)) / d
                    l2 = ((cy - ay) * (u - cx) + (ax - cx) * (v - cy)) / d
                    l3 = 1 - l1 - l2
                    if l1 < 0 or l2 < 0 or l3 < 0:
                        continue
                    z = l1 * az + l2 * bz + l3 * cz
                    i = yy * px + xx
                    if z > zbuf[i]:
                        zbuf[i] = z
                        k = 0.65 + 0.35 * (z - zmin) / max(1e-3, zmax - zmin)
                        img[3 * i:3 * i + 3] = bytes(min(255, int(c * k)) for c in col)
    meta = json.dumps(dict(x0=x0, y1=y1, mpp=mpp, z=zmin))
    write_png(path, px, px, img, {MAP_KEY: meta})
    log("map: %d polys, %.2f m per pixel" % (n, mpp))
    return n


def describe_nei(n):
    if n == 0:
        return "wall"
    if n & 0x8000:
        side = n & 0xFF
        return "portal %s  (0x%04X)" % (SIDES.get(side, "side %d" % side), n)
    return "poly %d  (0x%04X)" % (n - 1, n)


# ----------------------------------------------------------------------------- CLI


def _json_default(o):
    if isinstance(o, tuple):
        return list(o)
    return str(o)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dump", help="decode the navmesh around a world position to JSON")
    d.add_argument("--game", required=True)
    d.add_argument("--at", nargs=2, type=float, required=True, metavar=("X", "Y"))
    d.add_argument("--radius", type=float, default=40.0)
    d.add_argument("--vehicle", action="store_true", help="include the Vehicle agent's tiles too")
    d.add_argument("--out", help="JSON file (default: summary only)")
    a = ap.parse_args(argv)
    game = Game(a.game)
    agents = ("Human", "Vehicle") if a.vehicle else ("Human",)
    tiles = tiles_around(game, a.at[0], a.at[1], a.radius, agents)
    for t in tiles:
        types = {}
        for p in t["polys"]:
            k = (p["flags"], p["area"], p["type"])
            types[k] = types.get(k, 0) + 1
        print("%s tile (%d, %d) layer %d: %d polys, %d off-mesh  %s  [%s]" % (
            t["agent"], t["x"], t["y"], t["layer"], len(t["polys"]), len(t["offmesh"]),
            " ".join("f%d/a%d/t%d x%d" % (k + (v,)) for k, v in sorted(types.items())),
            t["sector"].rsplit("\\", 1)[-1]))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(tiles, fh, default=_json_default, indent=1)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
