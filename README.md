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

Requires Blender 4.2 or later (tested on 5.3), on Windows.

1. Build the zip from the repo folder:
   ```
   cd T:\src\cp77-navmesh
   "C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" --command extension build --source-dir cp77_navmesh
   ```
   This writes `cp77_navmesh-<version>.zip` (git-ignored).
2. In Blender: Edit > Preferences > Get Extensions, then the ⌄ menu at the top right >
   **Install from Disk…** and pick the zip.
3. In Preferences > Add-ons, expand **Cyberpunk 2077 Navmesh** and set:
   - **Game folder:** the Cyberpunk 2077 install, the folder that holds `bin` and
     `archive`. Importing and the link check read from it.
   - **Navmesh framework folder:** a local clone of
     _cyberpunk-navmesh-framework_ - **[Use my fork with off link writer](https://github.com/m-flak/cyberpunk-navmesh-framework/tree/offmesh-link-writer)**
     Export builds with it. Links need its `offmesh-link-writer` branch until that's
     merged.

Where things show up:
- **File > Import > Cyberpunk 2077 Navmesh:** imports the game's navmesh around the 3D
  cursor. X and Y default to the cursor, because game coordinates and Blender
  coordinates are the same (z-up, metres).
- **N sidebar > CP77 Nav tab:** the metadata panel for imported navmesh, and
  **Navmesh Authoring** (see below).

To update, rebuild the zip, install it over the old one and restart Blender.

Save the .blend before exporting: export refuses an unsaved file, and the mod name
defaults to the .blend's file name.

## Drawing your own navmesh

Open the **CP77 Nav** sidebar tab, panel **Navmesh Authoring**:

1. **Reference.** *Render Game Navmesh Map* draws the game's navmesh around the 3D
   cursor, in a height range you choose, to a PNG and places it as a to-scale plane.
   The PNG carries its georeference, so it lands exactly. *Add Reference Image* places
   any other image (a screenshot, a floor plan) by centre, width in metres and
   rotation. Use Solid shading > Color: Texture to see it. *Show Tile Grid* draws the
   game's 32.4 m tile borders.

   For an interior of your own, the best reference is its real geometry. Convert the
   mod's `.streamingsector` files to JSON in WolvenKit, export the meshes they use,
   then in Blender use File > Import > Cyberpunk StreamingSector (the
   [Cyberpunk Blender IO Suite](https://github.com/WolvenKit/Cyberpunk-Blender-add-on))
   and pick the project's `.cdmodproj`. It places every node at its world position
   (metres, z up), the same space as this add-on, so draw straight on the floors with
   face/vertex snapping. Importing the game's navmesh at the doorway is a quick sanity
   check: the street tiles should sit on the imported pavement.
2. **Draw.** *New Navmesh Floor* adds a plane at the cursor. Knife it, delete faces,
   extrude and move verts until it covers the walkable floor, kept about 0.3 m in from
   walls (the agent radius). Faces carry `area` / `flags` / `type`. The default is
   3 / 3 / 0, the game's ordinary floor, and *Set Surface* changes it. New faces with
   0 / 0 export as the default.
3. **Links.** *New Links Object* adds an edge object. Each edge is an off-mesh link,
   like the game's doors (area 10, flags 3, two-way). One end goes on your floor, the
   other within 1 m (and 0.6 m in height) of navmesh to join: the street, another
   floor, another tile. In Edit Mode, select links and pick their **Link Type (Area #)**
   in the panel: Door (10, the default), Floor (3), Ladder (11), Jump (12), Elevator (14),
   Unknown (16) or Unknown (17). These are all the area numbers seen on the game's links.
   Ladder, Jump and Elevator export without the smart object the game gives them, so treat
   them as experiments. Floor is meant for joining navmesh islands; its area number is a
   guess, not tested in game yet.
4. **Export.** *Export Navmesh Mod* triangulates, fixes the winding, cuts triangles
   at the tile grid (keeping portals between tiles), builds the tiles on a Detour
   layer of their own (1 by default, which leaves the game's navmesh alone), checks
   that each link's end lands on navmesh, and writes `<mod>.archive` +
   `<mod>.archive.xl` (copy both to `archive\pc\mod`). A report goes to the text
   block `cp77nav export report`.

   The mod name namespaces everything the export makes: node refs
   (`$/<mod>/#navmesh_link_<n>`, hashed to the links' userIds) and depot paths
   (`mod\<mod>\navmesh\...`). Two exports sharing a name would replace each other's
   sector in game, so each name belongs to one saved .blend (kept in the add-on's
   config folder), and exporting another .blend under a taken name is refused.
   Everything visible in the scene exports together, so several interiors can share
   one .blend and one mod.

Building uses a local clone of
_cyberpunk-navmesh-framework_, **[Use my fork with off link writer](https://github.com/m-flak/cyberpunk-navmesh-framework/tree/offmesh-link-writer)**, 
set in the add-on preferences. Links need its `add_offmesh()`, which is on the
`offmesh-link-writer` branch until that's merged.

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
