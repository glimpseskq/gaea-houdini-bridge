# GH-Bridge — Gaea ⇄ Houdini bridge

**English** | [Русский](README.ru.md)

Houdini nodes that send a HeightField to **Gaea 3**, build the Gaea project with
`Gaea.Swarm.exe` (Gaea never opens) and bring the result back into Houdini: the
terrain with its masks (Erosion2, Erosion, Wizard2, Thermal2, Dunes, Glaciation, Craggy, Fracture, Outcrops,
RockNoise, Rockscape) or a
color map (Colorize).

```
HeightField ─▶ input_height.exr ─▶ Gaea: Import ─▶ Erosion2 / Dunes / Colorize ... ─▶ Export nodes
Terrain + masks / color ◀── output/output_*.exr ◀──────────────────────────────────────┘
```

Requirements: **Houdini 19.5+** (Indie / FX / Core; Python 3.7+, Qt5 or Qt6),
**Gaea 3.0+** with `Gaea.Swarm.exe`, Windows. The last version for Gaea 2.3 is the
`v1.0.0` tag.

## Features

- **One button**: Build (export > Gaea > import), in the background; **Build Chain**
  builds every bridge node above in order, unchanged ones straight from the cache.
- **Terrain nodes with masks**: Erosion2 / Erosion / Wizard2: Terrain, Flow, Wear,
  Sediment; Thermal2: Terrain, Wear, Deposits; Dunes: Terrain, Wear, Sand;
  Glaciation: Terrain, Flow, Wear; Craggy, Fracture, Outcrops, RockNoise, Rockscape:
  Terrain. Masks are ready for HeightField nodes. Results land exactly on the input
  HeightField (position, size, resolution), whatever Gaea builds at.
- **Colorize node**: the color map as a textured mesh (or point colors) and as
  `color_r/g/b` HeightField layers. Parameters are laid out like Gaea's panel and
  show only where Gaea shows them. **Choose Palette...** shows Gaea's palette
  library as thumbnails. The second input is the **Texture Guide** (Colorize's
  Tex Guide port): any mask, e.g. Dunes Sand or Erosion Flow, or a Houdini noise.
- **The Gaea node's parameters in Houdini**: change them and rebuild; the Gaea
  project itself is never modified (a copy is built).
- **Mask input**: the second input limits where Gaea works (any mask or geometry).
- **1:1 scale**, export resolution Full–1/4, build resolution up to 16K, build cache.

## Installation

1. Make the module visible to Houdini: add to `houdini.env`
   (`<Documents>/houdiniXX.X/houdini.env`, each Houdini version has its own)
   ```
   PYTHONPATH = "C:/path/to/BridgeHGH;$PYTHONPATH"
   ```
   or copy `houdini_gaea_bridge.py` into `<Documents>/houdiniXX.X/scripts/python/`.
   Restart Houdini after editing `houdini.env`.
2. Build the HDAs from Houdini's Python Shell (run again after updates):
   ```python
   exec(open(r"C:/path/to/BridgeHGH/build_gaea_bridge_hda.py").read())
   ```
   Twelve nodes appear in the SOP Tab menu: **Gaea Erosion2 Bridge**, **Gaea Erosion
   Bridge**, **Gaea Wizard2 Bridge**, **Gaea Thermal2 Bridge**, **Gaea Craggy
   Bridge**, **Gaea Dunes Bridge**, **Gaea Glaciation Bridge**, **Gaea Fracture Bridge**, **Gaea
   Outcrops Bridge**, **Gaea RockNoise Bridge**, **Gaea Rockscape Bridge** and
   **Gaea Colorize Bridge**. They work the same;
   each exposes its own Gaea node's parameters (Craggy: also its Combine's).

## Gaea project (once)

Projects saved in Gaea 3. `Import` node (any path; the bridge sets it) → the node →
Export nodes named:

| Gaea output | Export node |
|-------------|-------------|
| Erosion2 / Erosion / Wizard Out / Flow / Wear / Deposits | `output_height` / `output_flow` / `output_wear` / `output_sediment` |
| Thermal Out / Wear / Deposits (no Flow) | `output_height` / `output_wear` / `output_sediment` |
| Dunes Out / Wear / Sand | `output_height` / `output_wear` / `output_sand` |
| Craggy / Fracture / Outcrops / RockNoise / Rockscape → Combine (In ← terrain Import, Input 2 ← Craggy, Mask ← mask Import) Out | `output_height` |
| Glaciation Out / Wear / Flow | `output_height` / `output_wear` / `output_flow` |
| Colorize Out | `output_colorize` |
| Colorize Texture port (Tex Guide) ← second `Import` node | loads `<Bridge Dir>/input_mask.exr` (node input 2; unwired: port left empty) |
| Mask / AreaMask port ← second `Import` node | loads `<Bridge Dir>/input_mask.exr` (node input 2) |
| Thermal SedimentRemoval port ← third `Import` node | loads `<Bridge Dir>/input_sediment_removal.exr` (node input 3) |

The sample projects are in `GaeaTerrain/`. Export format EXR. The bridge builds a
copy of the project and sets every path in it (Import nodes, Export locations, EXR
format), so the saved project is never modified and never has to point at the
bridge folder. Each bridge node works in its own folder
(`C:/Temp/gh_bridge/<node name>` by default).

## Usage

1. Connect a HeightField (and optionally a mask) to the node.
2. **Paths** tab, once: **Gaea Exe** = `Gaea.Swarm.exe` of Gaea 3 (shared by every
   bridge node). Each node finds its project by itself (`erosion2.terrain`,
   `erosion.terrain`, `wizard2.terrain`, `thermal2.terrain`, `craggy.terrain`,
   `dunes.terrain`, `glaciation.terrain`, `fracture.terrain`,
   `outcrops.terrain`, `rocknoise.terrain`, `rockscape.terrain`, `colorize.terrain`, else any project with that node) in the
   scene folder or next to `houdini_gaea_bridge.py`, subfolders included. Set
   **Gaea Project** only to pick a specific file. **Check Paths** shows what is in use.
3. Press **Build**. With several bridge nodes in a row, press **Build Chain** on the
   last one.

Tabs (each has the same Build | Build Chain | Cancel row and Status):

- **Bridge** — export and build resolution (**Apply to Chain** copies both to every
  bridge node above), mask input layer; *Gaea GUI Workflow*
  (Export / Open in Gaea / Import, Auto Import) for building in the Gaea window;
  **Clear Unused** deletes the bridge folders of nodes no longer in the scene;
  **Clear All** deletes every bridge folder (imports are cleared). Both list the
  folders and ask first; only files the bridge writes are deleted.
- **Erosion** / **Wizard2** / **Thermal2** / **Craggy** / **Dunes** / **Glaciation** /
  **Fracture** / **Outcrops** / **RockNoise** / **Rockscape** / **Colorize** —
  *Use ... Template* exposes the parameters of the project's Gaea node; **Read from
  Project** loads its values; *Auto Build on Change* rebuilds after every edit (the
  node is locked until the import). Dunes: Emission and Removal stay greyed out, as in
  Gaea, because they need the Emitter / Removal ports, which the bridge leaves empty.
  Glaciation and Colorize show each value only in the modes where Gaea shows it.
- **Colorize palette** — in CLUT and Sat Maps modes: *Palette Id*, a preview strip
  and **Choose Palette...**: every palette of Gaea's library
  (`<Gaea>/Resources/Color/Gradients.json`) as a thumbnail, filtered by category or
  number; a click picks it.
- **Gaea Layers** (terrain nodes) — Show Mask preview, per-mask Normalize / Range /
  Gamma / Blur, Keep Input Resolution.
- **Color** (Colorize) — output 1 is the HeightField as polygons with the color map
  as a texture (*Color Mode: Texture*, a Principled Shader inside the node) or as
  point colors (*Point Color*); *Mesh Resolution* caps the polygons per axis. Output 2
  is the HeightField with `color_r` / `color_g` / `color_b` layers.

## Upgrading from v1 (Gaea 2.3)

- Open each of your own projects once in Gaea 3 and save it.
- SuperColor and Tint are gone in Gaea 3: Colorize replaces both. A SuperColor
  bridge node in an old scene becomes a Colorize bridge after the rebuild. Press
  **Read from Project**.
- Rebuild the HDAs (Installation, step 2).

## Tests

```powershell
& "C:\Program Files\Side Effects Software\Houdini XX.X.XXX\bin\hython.exe" tests/test_bridge_logic.py
```

Plain `python` runs everything except two tests that need `hou`.

## Limitations

- The Gaea graph itself is edited in Gaea; Houdini only changes the node's values.
- The `.terrain` format isn't a public API; a future Gaea version may need an update.
- Colorize: Gradient mode uses the gradient saved in the project; the Height and
  Custom ports are not driven from Houdini yet.

---

Not affiliated with QuadSpinner or SideFX. Gaea and Houdini are trademarks of their
respective owners.
