# GH-Bridge — Gaea ⇄ Houdini bridge

**English** | [Русский](README.ru.md)

Houdini nodes that send a HeightField to **Gaea 2**, build the Gaea project with
`Gaea.Swarm.exe` (Gaea never opens) and bring the result back into Houdini: the eroded
terrain with its masks (Erosion2 / Erosion) or a color map (SuperColor).

```
HeightField ─▶ input_height.exr ─▶ Gaea: File ─▶ Erosion2 / SuperColor ─▶ Export nodes
Terrain + masks / color ◀── output/output_*.exr ◀───────────────────────────┘
```

## Features

- **One button**: Build (export > Gaea > import), in the background; **Build Chain**
  builds every bridge node above in order, unchanged ones straight from the cache.
- **Erosion nodes, four outputs**: Terrain, Flow, Wear, Sediment (masks ready for
  HeightField nodes); Thermal2 has three: Terrain, Wear, Deposits. Results land
  exactly on the input HeightField (position, size, resolution), whatever Gaea
  builds at.
- **SuperColor node**: the color map as a textured mesh (or point colors) and as
  `color_r/g/b` HeightField layers; the chosen Gaea palette is previewed in Houdini.
- **The Gaea node's parameters in Houdini**: change them and rebuild; the Gaea
  project itself is never modified (a copy is built).
- **Mask input**: the second input limits where Gaea erodes (any mask or geometry).
- **1:1 scale**, export resolution Full–1/4, build resolution up to 16K, build cache.
- Houdini 19.5+ (tested on 20.5), Gaea 2.3, Windows.

## Installation

1. Make the module visible to Houdini: add to `houdini.env`
   ```
   PYTHONPATH = "C:/path/to/BridgeHGH;$PYTHONPATH"
   ```
   or copy `houdini_gaea_bridge.py` into `<Documents>/houdiniXX.X/scripts/python/`.
2. Build the HDA from Houdini's Python Shell (run again after updates):
   ```python
   exec(open(r"C:/path/to/BridgeHGH/build_gaea_bridge_hda.py").read())
   ```
   Six nodes appear in the SOP Tab menu: **Gaea Erosion2 Bridge**, **Gaea Erosion
   Bridge** (the older Erosion node), **Gaea Wizard2 Bridge**, **Gaea Thermal2 Bridge**,
   **Gaea Craggy Bridge** and **Gaea SuperColor Bridge**. They work the same; each
   exposes its own Gaea node's parameters (Craggy: also its Combine's).

## Gaea project (once)

`File` (any path; the bridge sets it) → **Erosion2** / **Erosion** / **Wizard2** /
**Thermal2** / **SuperColor** → Export nodes named:

| Gaea output | Export node |
|-------------|-------------|
| Erosion2 / Erosion / Wizard2 Out / Flow / Wear / Deposits | `output_height` / `output_flow` / `output_wear` / `output_sediment` |
| Thermal2 Out / Wear / Deposits (no Flow) | `output_height` / `output_wear` / `output_sediment` |
| Craggy → Combine (In ← terrain File, Input 2 ← Craggy, Mask ← mask File) Out | `output_height` |
| color map (Tint nodes → Combine), optional | `output_tint_combine` |
| SuperColor Out | `output_supercolor` |
| Mask / AreaMask / Texture port ← second `File` node | loads `<Bridge Dir>/input_mask.exr` (node input 2) |
| Thermal2 SedimentRemoval port ← third `File` node | loads `<Bridge Dir>/input_sediment_removal.exr` (node input 3) |

Export format EXR. The bridge builds a copy of the project and sets every path in it
(input File, mask File, Export locations), so the saved project is never modified and
never has to point at the bridge folder. Each bridge node works in its own folder
(`C:/Temp/gh_bridge/<node name>` by default).

## Usage

1. Connect a HeightField (and optionally a mask) to the node.
2. **Paths** tab, once: **Gaea Exe** (shared by every bridge node). Each node finds its
   project by itself (`erosion2.terrain` / `erosion.terrain` / `wizard2.terrain` /
   `thermal2.terrain` / `craggy.terrain` / `supercolor.terrain`, else
   any project with that node) in the scene folder or next to `houdini_gaea_bridge.py`,
   subfolders included;
   set **Gaea Project** only to pick a specific file. **Check Paths** shows what is in
   use.
3. Press **Build**. With several bridge nodes in a row, press **Build Chain** on the
   last one.

Tabs (each has the same Build | Build Chain | Cancel row and Status):

- **Bridge** — export and build resolution (**Apply to Chain** copies both to every
  bridge node above), mask input layer; *Gaea GUI Workflow*
  (Export / Open in Gaea / Import, Auto Import) for building in the Gaea window;
  **Clear Unused** deletes the bridge folders of nodes no longer in the scene;
  **Clear All** deletes every bridge folder (imports are cleared). Both list the
  folders and ask first; only files the bridge writes are deleted.
- **Erosion** / **Wizard2** / **Thermal2** / **Craggy** / **SuperColor** — *Use ... Template* exposes all parameters of the
  project's Gaea node; *Auto Build on Change* rebuilds after every edit (the node is
  locked until the import). SuperColor shows the chosen palette (read from Gaea's
  `Resources/Color/*.clut`); **Choose Palette...** opens a window with every palette
  of the Library as a thumbnail, a click picks it.
- **Tint** (Erosion2 / Erosion / Wizard2) — *Build Tint* (off by default) builds `output_tint_combine`
  with the project's own Tint settings; off, the tint nodes are left out of the build
  entirely. **Show / Hide Tint** turns the Terrain output into the same colored mesh as
  the SuperColor node (*Color Mode*, *Mesh Resolution*); hidden, it is the plain
  HeightField.
- **Gaea Layers** (erosion nodes) — Show Mask preview, per-mask Normalize / Range /
  Gamma / Blur, Keep Input Resolution.
- **Color** (SuperColor) — output 1 is the HeightField as polygons with the color map
  as a texture (*Color Mode: Texture*, a Principled Shader inside the node) or as
  point colors (*Point Color*); *Mesh Resolution* caps the polygons per axis. Output 2
  is the HeightField with `color_r` / `color_g` / `color_b` layers.

## Tests

```powershell
& "C:\Program Files\Side Effects Software\Houdini XX.X.XXX\bin\hython.exe" tests/test_bridge_logic.py
```

`tools/houdini_compat_check.py` checks a Houdini version for everything the bridge uses.

## Limitations

- The Gaea graph itself is edited in Gaea; Houdini only changes the erosion node's values.
- The `.terrain` format isn't a public API; a future Gaea version may need an update.

---

Not affiliated with QuadSpinner or SideFX. Gaea and Houdini are trademarks of their
respective owners.
