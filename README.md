# cp77-navmesh

Imports Cyberpunk 2077's navmesh into Blender **straight from the game's archives**,
keeping every raw field, so the unknown parts of the format can be reversed by looking
at them in context.

- One mesh per Detour tile. Faces are the polys. Every face has `poly_index`, `flags`,
  `area_and_type`, `area`, `type` and `poly_offset` attributes, and every corner has a
  `nei` attribute.
  `nav_colour` colours faces by flags + areaAndtype (Solid shading > Color: Attribute).
- Off-mesh links are edges, one object per tile, with every record and its sector-side
  params kept as JSON on the object.
- Smart-object links (vaults, jumps, ...) get an empty at the owning node's transform.
- The sidebar has a **CP77 Nav** tab (N panel). In edit mode it shows the active face or
  link field by field: file bytes, hex, bit string and decimal. `userId` shows in decimal,
  the way WolvenKit prints it.

Decompression uses the game's own `bin\x64\oo2ext_7_win64.dll`, so this runs on Windows only.

## Install

```
blender --command extension build --source-dir cp77_navmesh
```
Then use Edit > Preferences > Get Extensions > Install from Disk with the zip, and set the
game folder in the add-on's preferences. To import, use File > Import > Cyberpunk 2077
Navmesh. X and Y default to the 3D cursor, because game coordinates and Blender
coordinates are the same (z-up, metres).

## Command line

```
python cp77_navmesh/core.py dump --game "T:\...\Cyberpunk 2077" --at X Y --radius 40 --out nav.json
```

## Format findings (patch 2.x)

- Tiles are stock Detour `dtMeshTile` data with these differences: version 8, 3 verts
  per poly, 64-bit poly refs, and 40-byte off-mesh records.
- Off-mesh record layout: `pos[6] f32, rad f32, poly u16, flags u8, side u8, userId u64`.
  `userId` is a `worldGlobalNodeID` hash. The navigation sector's
  `tilesData[].offMeshConnections` (`worldOffMeshConnectionsData`) holds the Detour build
  params (`verts`, `radii`, `flags`, `areas`, `directions`, `ids`, `tagIntervals`),
  plus `globalNodeIDs[i].hash == ids[i]` and a `userData[i]` handle:
  - `worldOffMeshUserData` (no fields), or
  - `worldOffMeshSmartObjectUserData`, which holds `nodeTransform`, local trajectory
    start and end, `smartObjectDefinition -> gameSmartObjectResource` (for example
    `vault_100cm_sprint.smartobject`) and `type` (`worldOffMeshConnectionType`, for
    example `Jump`).
- Poly `areaAndtype` keeps Detour's packing: area in the low 6 bits, type in the top 2.
  Types seen are 0 (ground), 1 (off-mesh) and **2 (not in stock Detour)**.
- Off-mesh poly area follows the link kind: 11 = Ladder, 12 = Jump (vaults), 14 = Elevator
  (smart-object links). Plain links use 3, 10, 16 and 17.
- Poly `flags` is a bitfield, and only bits 0-2 are ever set. Ground polys have bits 0+1,
  except area 2 (bit 1 only) and area 16 (bit 2 only). Jump and Ladder links have no bits. Elevator links
  have bit 1 only. Plain links mostly have bits 0+1.
- Every shipped tile header has version 8, layer 0 and userId 0.

Format groundwork:
[alainachrest/cyberpunk-navmesh-framework](https://github.com/alainachrest/cyberpunk-navmesh-framework)
(docs/navmesh-format.md). This repo's readers are written independently.
