"""GH-Bridge: file-based procedural bridge between Houdini and QuadSpinner Gaea 2.0.

This module automates the round trip between Houdini and Gaea:

    1. Export a HeightField SOP to an input EXR (+ a manifest describing the job).
    2. Build the Gaea project: either in the Gaea GUI (F8), or from Houdini through
       Gaea's official command-line builder, Gaea.Swarm.exe.
    3. Import the resulting EXR maps back into Houdini as HeightField layers.

It talks to Gaea only through plain files on disk and Gaea's own executables (the
GUI and Gaea.Swarm.exe). It never touches licensing or protection: whatever the
installed Gaea edition allows or refuses applies unchanged.

Design notes
------------
* Everything that needs Houdini imports ``hou`` lazily, so the pure-logic helpers
  (config, hashing, manifest, cache, cleanup) can be unit-tested without Houdini.
* Node type / parameter names are resolved from candidate lists, so the module keeps
  working across SideFX Labs and native HeightField node naming.

Quick use from a Houdini shelf tool::

    import houdini_gaea_bridge as ghb
    ghb.run_from_selection()        # step 1: export
    # ... build in Gaea GUI, press F8 ...
    ghb.import_from_selection()     # step 3: import
"""

import json
import os
import hashlib
import itertools
import shutil
import subprocess
import time
from dataclasses import dataclass, field, asdict


# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #

# Working directory for the on-disk exchange. Override per-machine via
# gh_bridge_config.json next to this file, or the Bridge Dir parameter on the HDA.
DEFAULT_BRIDGE_DIR = r"C:/Temp/gh_bridge"
DEFAULT_INPUT_NAME = "input_height.exr"
# Mask from the node's second input, read in Gaea by the File node wired into a
# "Mask" port (e.g. Erosion2's). Without a mask input it's all white (no masking).
DEFAULT_MASK_INPUT_NAME = "input_mask.exr"
DEFAULT_OUTPUT_SUBDIR = "output"
MANIFEST_NAME = "gh_bridge_manifest.json"
CONFIG_NAME = "gh_bridge_config.json"

# Houdini layer name -> exact filename configured on the matching Gaea Export node.
# Missing files are skipped on import with a warning (not an error), so you can keep
# this list broad and only wire up the Export nodes you actually need in Gaea.
DEFAULT_OUTPUT_MAPS = {
    "height": "output_height.exr",
    "flow": "output_flow.exr",
    "wear": "output_wear.exr",
    "sediment": "output_sediment.exr",
}

# Color map of the Gaea Tint chain (Tint nodes -> Combine -> this Export). Shown
# on the terrain on request (Tint tab), never imported as a layer.
DEFAULT_TINT_OUTPUT = "output_tint_combine.exr"

# Color bridges (Gaea Colorize Bridge): the project writes one RGB map instead
# of height + masks, from its Export node output_colorize. It is shown as a
# texture on a polygon mesh and split into color_r / color_g / color_b
# HeightField layers; never a height.
COLOR_OUTPUT_MAPS = {"colorize": "output_colorize.exr"}
COLOR_LAYERS = tuple(COLOR_OUTPUT_MAPS)
# Thermal2 (talus erosion) has no Flow: Out, Wear and Deposits only.
THERMAL_OUTPUT_MAPS = {layer: DEFAULT_OUTPUT_MAPS[layer]
                       for layer in ("height", "wear", "sediment")}
# Dunes (Gaea 3): Out, Wear and Sand (the sand layer, its own mask).
DUNES_OUTPUT_MAPS = {"height": DEFAULT_OUTPUT_MAPS["height"],
                     "wear": DEFAULT_OUTPUT_MAPS["wear"], "sand": "output_sand.exr"}
# Surface nodes (Craggy ...) change the height only: one output, no masks.
HEIGHT_ONLY_OUTPUT_MAPS = {"height": DEFAULT_OUTPUT_MAPS["height"]}
# Node kind -> the Export nodes its bridge expects (other kinds: DEFAULT_OUTPUT_MAPS).
# Glaciation (Gaea 3): Out, Wear, Flow.
GLACIATION_OUTPUT_MAPS = {layer: DEFAULT_OUTPUT_MAPS[layer]
                          for layer in ("height", "flow", "wear")}
KIND_OUTPUT_MAPS = {"Colorize": COLOR_OUTPUT_MAPS, "Dunes": DUNES_OUTPUT_MAPS,
                    "Glaciation": GLACIATION_OUTPUT_MAPS,
                    "Thermal2": THERMAL_OUTPUT_MAPS, "Craggy": HEIGHT_ONLY_OUTPUT_MAPS,
                    "Fracture": HEIGHT_ONLY_OUTPUT_MAPS,
                    "Outcrops": HEIGHT_ONLY_OUTPUT_MAPS,
                    "RockNoise": HEIGHT_ONLY_OUTPUT_MAPS,
                    "Rockscape": HEIGHT_ONLY_OUTPUT_MAPS}

# Mask layers (everything but height) are normalized to 0..1 on import, and one of
# them can be copied into the "mask" layer, which Houdini draws in the viewport and
# which HeightField nodes use by default.
DEFAULT_MASK_LAYER = "flow"
MASK_LAYERS = ("flow", "wear", "sediment", "sand")

# Gaea terrain definition (Project > Terrain Definition). Gaea maps a 0..1 height
# value to 0..Height metres over a Width-metre wide terrain. Used when the size can't
# be read from the .terrain file and isn't set explicitly.
GAEA_DEFAULT_WIDTH = 5000.0
GAEA_DEFAULT_HEIGHT = 2500.0

# Node-type and parameter candidates (native + SideFX Labs variants).
HEIGHTFIELD_OUTPUT_NODE_TYPES = ("heightfield_output", "labs::heightfield_output")
HEIGHTFIELD_FILE_NODE_TYPES = ("heightfield_file", "labs::heightfield_file")
OUTPUT_FILE_PARM_CANDIDATES = ("output", "output_file", "filename", "file")
OUTPUT_EXECUTE_PARM_CANDIDATES = ("execute", "savetodisk", "render")
FILE_PARM_CANDIDATES = ("file", "filename")


# --------------------------------------------------------------------------- #
# Configuration (pure logic, no hou dependency)
# --------------------------------------------------------------------------- #

@dataclass
class BridgeConfig:
    """All paths and options for one bridge job."""

    bridge_dir: str = DEFAULT_BRIDGE_DIR
    input_name: str = DEFAULT_INPUT_NAME
    output_subdir: str = DEFAULT_OUTPUT_SUBDIR
    output_maps: dict = field(default_factory=lambda: dict(DEFAULT_OUTPUT_MAPS))
    # Export resolution relative to the source HeightField: 1 = full, 2 = 1/2,
    # 3 = 1/3, 4 = 1/4 of its voxel resolution (the world size stays the same).
    downsample: int = 1
    # Path to the Gaea project (.terrain in Gaea 2.0): opened in the GUI, built by
    # Swarm, and the source of the Gaea world size.
    gaea_project: str = ""
    # Path to the installed Gaea executable, for the optional "open in GUI" action.
    gaea_exe: str = ""
    # Gaea's command-line builder. "" = Gaea.Swarm.exe next to gaea_exe.
    gaea_swarm: str = ""
    # Swarm build options: resolution override (0 = the project's), ignore Gaea's
    # baked cache, and show Swarm's console window instead of hiding it.
    build_resolution: int = 0
    ignore_cache: bool = False
    show_console: bool = False
    # Erosion template mode: gaea_project is a template whose Erosion2 node feeds
    # the Export nodes. Swarm then builds a copy with these Erosion2 values
    # ({Gaea property name: value}); the original project stays untouched.
    use_template: bool = False
    erosion_node: str = ""  # erosion node name; "" = the only one in the project
    erosion_params: dict = field(default_factory=dict)
    # Which Gaea erosion node the project uses: "Erosion2" or the older "Erosion"
    # (one bridge HDA per kind; each has its own parameter set). With gaea_project
    # empty, the project is found by kind in the scene and module folders.
    erosion_kind: str = "Erosion2"
    # Tint (Tint tab): the Export node writing the project's color map, only shown
    # on the terrain (Show / Hide Tint), never output as a layer. The Tint settings
    # are the project's own. With build_tint off, the build copy leaves out that
    # Export and the nodes feeding only it, so Gaea doesn't compute them.
    tint_output_name: str = DEFAULT_TINT_OUTPUT
    build_tint: bool = False

    @property
    def builds_copy(self):
        """Swarm always builds a copy of the project: the bridge's input/mask/
        export paths are set in it (the saved project is never modified), the
        Erosion2 values come from Houdini with use_template, and the tint chain
        is left out with build_tint off."""
        return True
    # Gaea world size in metres. 0 = read it from gaea_project, else the defaults.
    gaea_width: float = 0.0
    gaea_height: float = 0.0
    # Imported layer to copy into the "mask" layer ("" = leave mask alone).
    mask_layer: str = DEFAULT_MASK_LAYER
    # Mask sent to Gaea from the node's second input.
    mask_input_name: str = DEFAULT_MASK_INPUT_NAME
    # Layer of the mask input to use: "auto" (mask, else height, else the only
    # volume) or a layer name.
    mask_input_layer: str = "auto"
    # Whether the node's second input is wired. Kinds in DETACH_UNWIRED_MASK
    # leave their mask port empty in the build copy when it is not.
    mask_connected: bool = True

    # -- derived paths ----------------------------------------------------- #

    @property
    def input_path(self):
        return os.path.join(self.bridge_dir, self.input_name)

    @property
    def mask_input_path(self):
        return os.path.join(self.bridge_dir, self.mask_input_name)

    @property
    def extra_mask_paths(self):
        """{name: path} of the node kind's extra mask inputs (Thermal2:
        sediment_removal -> <Bridge Dir>/input_sediment_removal.exr)."""
        return {spec[0]: os.path.join(self.bridge_dir, spec[3])
                for spec in extra_mask_inputs(self.erosion_kind)}

    @property
    def output_dir(self):
        return os.path.join(self.bridge_dir, self.output_subdir)

    @property
    def manifest_path(self):
        return os.path.join(self.bridge_dir, MANIFEST_NAME)

    def output_path(self, layer_name):
        return os.path.join(self.output_dir, self.output_maps[layer_name])

    @property
    def primary_output(self):
        """The one Export the project must have: "height", or the first map of
        a color bridge ("colorize")."""
        return primary_output(self.output_maps)

    # -- serialization ----------------------------------------------------- #

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        known = {f for f in cls.__dataclass_fields__}  # noqa: N806
        clean = {k: v for k, v in (data or {}).items() if k in known}
        return cls(**clean)

    @classmethod
    def load(cls, path=None, overrides=None):
        """Build a config from defaults, an optional JSON file, and overrides.

        Precedence (low -> high): dataclass defaults -> JSON file -> ``overrides``.
        The JSON file defaults to ``gh_bridge_config.json`` next to this module.
        """
        data = {}
        if path is None:
            here = os.path.dirname(os.path.abspath(__file__))
            candidate = os.path.join(here, CONFIG_NAME)
            path = candidate if os.path.isfile(candidate) else None
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as handle:
                data.update(json.load(handle) or {})
        if overrides:
            data.update({k: v for k, v in overrides.items() if v is not None})
        return cls.from_dict(data)


def output_maps_for_kind(kind):
    """The output maps a bridge for Gaea node ``kind`` imports."""
    return dict(KIND_OUTPUT_MAPS.get(kind, DEFAULT_OUTPUT_MAPS))


def mask_layers_for_kind(kind):
    """The mask layers (outputs besides height) of an erosion-type bridge, in
    MASK_LAYERS order: flow, wear, sediment for Erosion2 / Erosion; wear,
    sediment for Thermal2."""
    maps = output_maps_for_kind(kind)
    return tuple(layer for layer in MASK_LAYERS if layer in maps)


def primary_output(output_maps):
    if "height" in output_maps:
        return "height"
    return next(iter(output_maps), "height")


# --------------------------------------------------------------------------- #
# Hashing, manifest & cache (pure logic, no hou dependency)
# --------------------------------------------------------------------------- #

def _normalise_dict(data):
    """Stable JSON text for a dict, so the signature is order-independent."""
    return json.dumps(data or {}, sort_keys=True, ensure_ascii=False)


def compute_file_hash(path, chunk_size=1 << 20):
    """SHA-1 of a file's bytes, or ``None`` if the file is missing."""
    if not path or not os.path.isfile(path):
        return None
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_signature(input_path, downsample, output_maps, content_hash=None):
    """One hash over the input plus the settings that affect a rebuild.

    If any of these change, the Gaea result is stale and should be rebuilt. The
    input is identified by ``content_hash`` when given (the export passes a hash of
    the HeightField's heights: the EXR file itself embeds a write timestamp, so its
    bytes differ on every export), else by the input file's bytes.
    """
    digest = hashlib.sha1()
    input_id = content_hash or compute_file_hash(input_path)
    digest.update((input_id or "no-input").encode("utf-8"))
    digest.update(str(downsample).encode("utf-8"))
    digest.update(_normalise_dict(dict(output_maps or {})).encode("utf-8"))
    return digest.hexdigest()


def read_manifest(config):
    """Return the stored manifest dict, or ``None`` if there is none/invalid."""
    path = config.manifest_path
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (ValueError, OSError):
        return None


def write_manifest(config, signature, extra=None):
    """Persist the job manifest next to the input EXR.

    ``extra`` adds informational keys (e.g. the source ``height_range``); they are
    not part of the signature.
    """
    import time

    os.makedirs(config.bridge_dir, exist_ok=True)
    manifest = {
        "signature": signature,
        "downsample": config.downsample,
        "input": config.input_name,
        "output_dir": config.output_subdir,
        "output_maps": dict(config.output_maps),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    manifest.update(extra or {})
    with open(config.manifest_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, ensure_ascii=False)
    return manifest


# --------------------------------------------------------------------------- #
# Height scale matching (pure logic, no hou dependency)
# --------------------------------------------------------------------------- #

def _find_terrain_definition(data):
    """Depth-first search for the dict holding Gaea's terrain Width/Height."""
    if isinstance(data, dict):
        if {"Width", "Height", "Ratio"} <= set(data):
            return data
        children = data.values()
    elif isinstance(data, list):
        children = data
    else:
        return None
    for child in children:
        found = _find_terrain_definition(child)
        if found is not None:
            return found
    return None


def read_gaea_terrain_size(path):
    """Return ``(width, height)`` in metres from a Gaea 2 ``.terrain`` file, or None."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (ValueError, OSError):
        return None
    definition = _find_terrain_definition(data)
    if definition is None:
        return None
    try:
        width, height = float(definition["Width"]), float(definition["Height"])
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def gaea_world_size(config):
    """Resolve the Gaea world size: explicit config -> .terrain file -> defaults.

    Returns ``(width, height, source)`` where source is "config", "project" or
    "default".
    """
    if config.gaea_width > 0 and config.gaea_height > 0:
        return float(config.gaea_width), float(config.gaea_height), "config"
    from_project = read_gaea_terrain_size(config.gaea_project)
    if from_project:
        return from_project[0], from_project[1], "project"
    return GAEA_DEFAULT_WIDTH, GAEA_DEFAULT_HEIGHT, "default"


def height_encoding(low, high, houdini_width, gaea_width, gaea_height):
    """How to store Houdini heights in a 0..1 image so Gaea shows them 1:1.

    Gaea displays value ``v`` as ``v * gaea_height`` metres on a ``gaea_width``-wide
    terrain. To keep the Houdini height/width proportions, one Gaea unit (1.0) must
    equal ``span = houdini_width * gaea_height / gaea_width`` Houdini units:

        v = (h - offset) / span          (export)
        h = v * span + offset            (import)

    ``max_value`` > 1 means the relief is taller than Gaea's Height allows and will
    be clamped unless Gaea's File node has "Allow Unclamped" on.
    """
    if houdini_width <= 0 or gaea_width <= 0 or gaea_height <= 0:
        raise ValueError("Sizes must be positive")
    span = float(houdini_width) * float(gaea_height) / float(gaea_width)
    return {
        "offset": float(low),
        "span": span,
        "max_value": (float(high) - float(low)) / span,
    }


def downsampled_resolution(res_x, res_y, downsample):
    """Export image size for a HeightField of ``res_x`` x ``res_y`` voxels.

    ``downsample`` 1 = full, 2 = 1/2, 3 = 1/3, 4 = 1/4 ... (rounded, at least 1 px).
    """
    try:
        factor = int(downsample)
    except (TypeError, ValueError):
        raise ValueError("downsample must be a positive integer, got {!r}".format(
            downsample))
    if factor < 1:
        raise ValueError("downsample must be >= 1, got {}".format(factor))
    return (max(1, int(round(res_x / float(factor)))),
            max(1, int(round(res_y / float(factor)))))


def downsample_label(downsample):
    return "full" if int(downsample) == 1 else "1/{}".format(int(downsample))


def find_output_file(config, layer_name):
    """Path of the Gaea output for ``layer_name``, or None if there is none.

    Tries the exact name first, then any file in the output folder whose name
    matches ignoring case and surrounding spaces (a Gaea Export node named
    " output_flow" writes " output_flow.exr"). Empty files don't count.
    """
    return _find_named_output(config, config.output_maps[layer_name])


def find_tint_file(config):
    """Path of the Gaea Tint color map, or None."""
    return _find_named_output(config, config.tint_output_name)


TINT_DISPLAY_SUBDIR = "tint_display"
_FRESH_COUNTER = itertools.count()


def tint_display_path(config, source, fresh=False):
    """The Tint map under a name unique to this build (see display_path).
    ``fresh``: a name never used before (Show / Hide Tint)."""
    return display_path(config, source, "tint_", fresh)


def display_path(config, source, prefix, fresh=False):
    """A map under a name unique to this build, for display as a texture.

    Gaea rewrites output_*.exr under the same name, and Houdini's viewport keeps
    showing the texture it loaded for a path. So the display uses
    <Bridge Dir>/tint_display/<prefix><build stamp>.exr: a hard link to the
    output (no copy, no extra space), or a copy where links are not possible.
    Older maps with the same prefix are removed (if Windows still holds one
    open, it is left for next time). Falls back to ``source`` on any error.
    """
    try:
        info = os.stat(source)
        folder = os.path.join(config.bridge_dir, TINT_DISPLAY_SUBDIR)
        os.makedirs(folder, exist_ok=True)
        name = "{}{}_{}".format(prefix, info.st_mtime_ns, info.st_size)
        if fresh:  # never reused in a session, even within the same millisecond
            name += "_r{}_{}".format(time.time_ns(), next(_FRESH_COUNTER))
        name += ".exr"
        target = os.path.join(folder, name).replace("\\", "/")  # a texture path
        if not os.path.isfile(target):
            try:
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
        for old in os.listdir(folder):
            if old.startswith(prefix) and old != name:
                try:
                    os.remove(os.path.join(folder, old))
                except OSError:
                    pass
        return target
    except OSError:
        return source


def _find_named_output(config, filename):
    def usable(path):
        return os.path.isfile(path) and os.path.getsize(path) > 0

    exact = os.path.join(config.output_dir, filename)
    if usable(exact):
        return exact
    wanted = filename.strip().casefold()
    try:
        names = sorted(os.listdir(config.output_dir))
    except OSError:
        return None
    for name in names:
        if name.strip().casefold() == wanted:
            path = os.path.join(config.output_dir, name)
            if usable(path):
                return path
    return None


def outputs_present(config):
    """True if at least one configured output map exists (missing ones are skipped
    on import, so a partial set of Gaea Export nodes is a valid result)."""
    return any(find_output_file(config, name) for name in config.output_maps)


def import_postprocess_snippet(encoding, mask_peaks, mask_layer):
    """VEX for the Volume Wrangle that finishes an import.

    * ``encoding``: convert ``height`` from Gaea's 0..1 back to Houdini units.
    * ``mask_peaks``: ``{layer: max value}``; each mask is divided by its peak so it
      spans 0..1 (Gaea writes e.g. wear as 0..0.05). Peaks <= 0 are left alone.
    * ``mask_layer``: copy that layer into ``mask`` (shown in the viewport).
    """
    lines = ["// Written by houdini_gaea_bridge on import."]
    if encoding:
        lines.append("f@height = f@height * {!r} + {!r};".format(
            float(encoding["span"]), float(encoding["offset"])))
    for layer in sorted(mask_peaks):
        peak = float(mask_peaks[layer])
        if peak > 0:
            lines.append("f@{0} = clamp(f@{0} / {1!r}, 0, 1);".format(layer, peak))
    if mask_layer:
        lines.append("f@mask = f@{};".format(mask_layer))
    return "\n".join(lines) + "\n"


def is_cache_valid(config, content_hash=None):
    """True if the current input + settings match the manifest and outputs exist.

    When this is true a fresh Gaea build is unnecessary: the maps on disk already
    correspond to the current input and settings.
    """
    manifest = read_manifest(config)
    if not manifest or not os.path.isfile(config.input_path):
        return False
    signature = compute_signature(
        config.input_path, config.downsample, config.output_maps, content_hash
    )
    if manifest.get("signature") != signature:
        return False
    return outputs_present(config)


# --------------------------------------------------------------------------- #
# Temp-file management (pure logic, no hou dependency)
# --------------------------------------------------------------------------- #

def _is_within(child, parent):
    """True if ``child`` resolves to a path inside ``parent`` (or equal to it)."""
    parent_real = os.path.realpath(parent)
    child_real = os.path.realpath(child)
    try:
        return os.path.commonpath([parent_real, child_real]) == parent_real
    except ValueError:
        # Different drives on Windows raise ValueError.
        return False


CACHE_DISPLAY_PREFIXES = ("tint_",) + tuple(layer + "_" for layer in COLOR_LAYERS)


def _stem_key(name):
    """" Output_Flow.exr" -> "output_flow": how Gaea's Export names are matched."""
    return os.path.splitext(name)[0].strip().casefold()


def cache_files(config):
    """Every file the bridge wrote into its folder: the exported input and mask,
    the manifest, the build copy of the project, Gaea's outputs (the configured
    Export names, any format) and the display copies of color maps. Files that
    aren't the bridge's (other names, other folders) are never listed."""
    paths = [config.input_path, config.mask_input_path, config.manifest_path,
             template_build_path(config)] + sorted(config.extra_mask_paths.values())
    wanted = {_stem_key(name) for name in config.output_maps.values()}
    wanted.add(_stem_key(config.tint_output_name))
    for folder, keep in ((config.output_dir, lambda name: _stem_key(name) in wanted),
                         (os.path.join(config.bridge_dir, TINT_DISPLAY_SUBDIR),
                          lambda name: name.startswith(CACHE_DISPLAY_PREFIXES))):
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        paths += [os.path.join(folder, name) for name in names if keep(name)]
    return [path for path in paths
            if os.path.isfile(path) and _is_within(path, config.bridge_dir)]


def cache_size(paths):
    """Bytes taken by ``paths``; hard links (display copies) are counted once."""
    seen, total = set(), 0
    for path in paths:
        try:
            info = os.stat(path)
        except OSError:
            continue
        key = (info.st_dev, info.st_ino) if info.st_ino else path
        if key not in seen:
            seen.add(key)
            total += info.st_size
    return total


def remove_empty_bridge_dirs(bridge_dir, output_subdir=DEFAULT_OUTPUT_SUBDIR,
                             keep_root=False):
    """Remove the bridge's own folders once empty: the display copies, the
    output folder, then the Bridge Dir itself (unless ``keep_root``). A folder
    that still holds anything (files of the user's, a file in use) stays.
    Returns the folders removed."""
    removed = []
    folders = [os.path.join(bridge_dir, TINT_DISPLAY_SUBDIR),
               os.path.join(bridge_dir, output_subdir)]
    if not keep_root:
        folders.append(bridge_dir)
    for folder in folders:
        try:
            os.rmdir(folder)  # only when empty
            removed.append(folder)
        except OSError:
            pass
    return removed


# Every output any bridge kind writes, and its extra mask inputs: what a folder
# left behind by any bridge node (also a deleted or renamed one) can hold.
ALL_OUTPUT_MAPS = dict(DEFAULT_OUTPUT_MAPS, **COLOR_OUTPUT_MAPS, **DUNES_OUTPUT_MAPS)
# Files only a bridge writes: a folder holding none of them is not a bridge's.
BRIDGE_MARKER_FILES = (DEFAULT_INPUT_NAME, MANIFEST_NAME, "gaea_template_build.terrain")


def folder_cache_files(folder):
    """The bridge files in ``folder``, whichever bridge kind wrote them; [] for
    a folder without a bridge's marker files (see BRIDGE_MARKER_FILES), so
    nothing of anyone else's is ever listed."""
    if not any(os.path.isfile(os.path.join(folder, name)) for name in BRIDGE_MARKER_FILES):
        return []
    config = BridgeConfig(bridge_dir=folder, output_maps=dict(ALL_OUTPUT_MAPS))
    paths = cache_files(config)
    for specs in EXTRA_MASK_INPUTS.values():
        for spec in specs:
            path = os.path.join(folder, spec[3])
            if os.path.isfile(path) and path not in paths:
                paths.append(path)
    return paths


def _is_empty_bridge_leftover(folder):
    """A folder a cleared bridge left: nothing in it but empty output / display
    folders."""
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    if not names:
        return True
    for name in names:
        path = os.path.join(folder, name)
        if name not in (DEFAULT_OUTPUT_SUBDIR, TINT_DISPLAY_SUBDIR) or \
                not os.path.isdir(path) or os.listdir(path):
            return False
    return True


def bridge_cache_folders(root):
    """``root`` (when it holds bridge files) and its subfolders that are bridge
    folders: with bridge files, or empty leftovers of a cleared one. Only one
    level deep; the default Bridge Dir is <root>/<node name>."""
    found = []
    if folder_cache_files(root):
        found.append(root)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return found
    for name in names:
        folder = os.path.join(root, name)
        if os.path.isdir(folder) and (folder_cache_files(folder)
                                      or _is_empty_bridge_leftover(folder)):
            found.append(folder)
    return found


def unused_cache_folders(root, used_dirs):
    """The bridge folders of ``root`` no bridge node uses: ``used_dirs`` are
    the Bridge Dirs of the scene's nodes."""
    used = {_norm_dir(path) for path in used_dirs}
    return [folder for folder in bridge_cache_folders(root)
            if _norm_dir(folder) not in used]


def _norm_dir(path):
    return os.path.normcase(os.path.normpath(path))


def clear_cache_folders(folders, root=None):
    """Delete the bridge files of ``folders`` (see folder_cache_files) and
    remove each folder once empty; ``root`` itself stays. A file Windows still
    holds open is reported in "failed" and left. Returns ``{"folders": n,
    "removed": [...], "failed": [...], "bytes": freed}``."""
    paths = [path for folder in folders for path in folder_cache_files(folder)]
    size = cache_size(paths)
    removed, failed = [], []
    for path in paths:
        try:
            os.remove(path)
            removed.append(path)
        except OSError:
            failed.append(path)
    for folder in folders:
        remove_empty_bridge_dirs(folder, keep_root=_same_path(folder, root))
    return {"folders": len(folders), "removed": removed, "failed": failed,
            "bytes": max(0, size - cache_size(failed))}


def format_size(size):
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return ("{:.0f} {}" if unit == "bytes" else "{:.1f} {}").format(size, unit)
        size /= 1024.0
    return "{:.1f} GB".format(size)


def cleanup_temp(config, remove_input=True, remove_outputs=False):
    """Delete bridge temp files to save SSD space.

    Only files inside ``config.bridge_dir`` are ever removed. Returns the list of
    deleted paths. ``remove_outputs`` defaults to False so results survive by default.
    """
    removed = []
    targets = []
    if remove_input:
        targets.append(config.input_path)
        targets.append(config.manifest_path)
    if remove_outputs:
        targets.extend(config.output_path(layer) for layer in config.output_maps)

    for path in targets:
        if os.path.isfile(path) and _is_within(path, config.bridge_dir):
            os.remove(path)
            removed.append(path)
    return removed


# --------------------------------------------------------------------------- #
# Building with Gaea.Swarm.exe (pure logic + subprocess, no hou dependency)
# --------------------------------------------------------------------------- #

SWARM_EXE_NAME = "Gaea.Swarm.exe"


def swarm_exe_path(config):
    """Gaea.Swarm.exe to use: the explicit setting, else the one next to Gaea.exe."""
    if config.gaea_swarm:
        return config.gaea_swarm
    if config.gaea_exe:
        return os.path.join(os.path.dirname(config.gaea_exe), SWARM_EXE_NAME)
    return ""


def swarm_command(config, project=None):
    """Argument list for a non-interactive Swarm build of ``project`` (default:
    ``config.gaea_project``)."""
    command = [swarm_exe_path(config), "--Filename", project or config.gaea_project,
               "--silent"]
    if config.build_resolution:
        command += ["--resolution", str(int(config.build_resolution))]
    if config.ignore_cache:
        command.append("--ignorecache")
    return command


def _same_path(a, b):
    def norm(path):
        return os.path.normcase(os.path.normpath(os.path.abspath(path.strip())))
    return bool(a) and bool(b) and norm(a) == norm(b)


# Gaea 3 renamed some node classes (its migration report: File -> Import,
# Thermal2 -> Thermal, Wizard2 -> Wizard). The bridge keeps the Gaea 2 kind
# names and matches either class, so projects of both versions work.
GAEA_NODE_CLASSES = {
    "File": ("File", "Import"),
    "Thermal2": ("Thermal2", "Thermal"),
    "Wizard2": ("Wizard2", "Wizard"),
}
# The path property of the input node: Gaea 3 Import "Filename", Gaea 2 File
# "FileName".
FILE_PATH_KEYS = ("Filename", "FileName")


def gaea_node_class(node):
    """Class name of a Gaea node dict: "Erosion2" for "QuadSpinner.Gaea.Nodes.
    Erosion2, Gaea.Nodes", "Colorize" for "...Nodes.Nodes.V3.Colorize, ..."."""
    node_type = str(node.get("$type", "")).split(",")[0].strip()
    return node_type.rsplit(".", 1)[-1] if ".Nodes." in node_type else ""


def node_file_path(node):
    """The file an input node (Gaea 2 File / Gaea 3 Import) loads, or ""."""
    for key in FILE_PATH_KEYS:
        if node.get(key):
            return str(node[key])
    return ""


def set_node_file_path(node, path):
    """Point an input node at ``path``, under the property its Gaea version
    reads (Import: "Filename", File: "FileName")."""
    key = "Filename" if gaea_node_class(node) == "Import" else "FileName"
    for other in FILE_PATH_KEYS:
        if other != key:
            node.pop(other, None)
    node[key] = path


def project_gaea_major(data):
    """Major Gaea version that last saved a parsed .terrain (Metadata
    ModifiedVersion, else Version): 2 when unknown."""
    meta = data.get("Metadata") if isinstance(data, dict) else None
    if isinstance(meta, dict):
        for key in ("ModifiedVersion", "Version"):
            try:
                return int(str(meta.get(key, "")).split(".")[0])
            except ValueError:
                continue
    return 2


def _collect_nodes(data, kind, found):
    """All Gaea node dicts of ``kind`` ("File", "Export") in a .terrain structure;
    Gaea 3's renamed classes count as their Gaea 2 kind (GAEA_NODE_CLASSES)."""
    classes = GAEA_NODE_CLASSES.get(kind, (kind,))
    if isinstance(data, dict):
        if gaea_node_class(data) in classes:
            found.append(data)
        for value in data.values():
            _collect_nodes(value, kind, found)
    elif isinstance(data, list):
        for value in data:
            _collect_nodes(value, kind, found)
    return found


# Erosion2 / Erosion "Mask", Colorize "Texture", Thermal2 "AreaMask": the main
# mask, from the bridge node's second input.
MASK_PORT_NAMES = ("mask", "texture", "areamask")

# Further mask ports some nodes have, each with its own input on the bridge node:
# (name, Gaea port (casefold), bridge input index, file, label). Gaea multiplies
# the port's map with the matching parameter, so an unconnected input is written
# all white: the same result as the port left empty (checked with Swarm).
EXTRA_MASK_INPUTS = {
    "Thermal2": (("sediment_removal", "sedimentremoval", 2,
                  "input_sediment_removal.exr", "Sediment Removal"),),
}
ALL_MASK_PORTS = MASK_PORT_NAMES + tuple(
    spec[1] for specs in EXTRA_MASK_INPUTS.values() for spec in specs)


def extra_mask_inputs(kind):
    """The extra mask inputs of a node kind (see EXTRA_MASK_INPUTS)."""
    return EXTRA_MASK_INPUTS.get(kind, ())


def mask_file_nodes(data, ports=MASK_PORT_NAMES):
    """File nodes of a .terrain that feed one of ``ports``; by default the main
    mask's: "Mask" (Erosion2's), "Texture" (Colorize's) or "AreaMask"
    (Thermal2's). They read the bridge's mask input."""
    sources = set()
    ports = tuple(port.casefold() for port in ports)

    def walk(value):
        if isinstance(value, dict):
            record = value.get("Record")
            if isinstance(record, dict) and str(record.get("ToPort", "")).strip() \
                    .casefold() in ports:
                sources.add(record.get("From"))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(data)
    return [node for node in _collect_nodes(data, "File", [])
            if node.get("Id") in sources]


def input_file_nodes(data, config):
    """File nodes of a .terrain that load the bridge's input terrain: every File
    not feeding a mask port when there is only one, else those whose file name
    is the input's (input_height.exr), whatever folder they point to."""
    masks = {id(node) for node in mask_file_nodes(data, ALL_MASK_PORTS)}
    files = [node for node in _collect_nodes(data, "File", []) if id(node) not in masks]
    if len(files) == 1:
        return files
    wanted = config.input_name.strip().casefold()
    return [node for node in files if os.path.basename(
        node_file_path(node).replace("\\", "/")).strip().casefold() == wanted]


def choose_mask_layer(ranges, preferred="auto"):
    """Pick the mask input's layer and the range that maps it to 0..1.

    ``ranges``: ``{volume name: (min, max)}`` of the mask input. Returns
    ``(layer, low, high)``: the bridge writes ``clamp(fit(layer, low, high, 0, 1))``.

    * ``preferred`` other than "auto" must exist.
    * "auto": ``mask`` if it holds anything (a HeightField always has a mask layer,
      empty unless something painted it), else ``height`` (e.g. a noise HeightField
      used as a mask), else the only volume.
    * A ``mask`` already within 0..1 is kept as is (0.3 stays 0.3); anything else
      is stretched from its min..max to 0..1. A constant layer maps to all 1
      (or all 0 when it is <= 0).
    """
    if not ranges:
        raise ValueError("The mask input has no volumes.")
    name = (preferred or "auto").strip()
    if name.casefold() != "auto":
        if name not in ranges:
            raise ValueError("The mask input has no layer {!r} (has: {}).".format(
                name, ", ".join(sorted(ranges))))
        layer = name
    elif "mask" in ranges and ranges["mask"][1] > 1e-6:
        layer = "mask"
    elif "height" in ranges and ranges["height"][1] - ranges["height"][0] > 1e-6:
        layer = "height"
    elif len(ranges) == 1:
        layer = next(iter(ranges))
    else:
        layer = "mask" if "mask" in ranges else sorted(ranges)[0]
    low, high = (float(v) for v in ranges[layer])
    if layer == "mask" and low >= -1e-6 and high <= 1.0 + 1e-6:
        return layer, 0.0, 1.0
    if high - low <= 1e-6:
        return (layer, high - 1.0, high) if high > 0 else (layer, high, high + 1.0)
    return layer, low, high


def _bridge_export_name(config, export):
    """Which bridge output a Gaea Export node writes ("height", "flow", ... or
    "tint"), matched on its name ignoring case and spaces; None for other exports."""
    name = str(export.get("Name", "")).strip().casefold()
    names = dict(config.output_maps, tint=config.tint_output_name)
    for key, filename in names.items():
        if os.path.splitext(filename)[0].strip().casefold() == name:
            return key
    return None


def _export_formats(export):
    """The formats an Export node declares: its "Format" (Gaea 2 default EXR)
    and, in Gaea 3, its SaveDefinition's "Format" when it has one."""
    formats = [str(export.get("Format", "EXR"))]
    save = export.get("SaveDefinition")
    if isinstance(save, dict) and "Format" in save:
        formats.append(str(save["Format"]))
    return formats


def _mask_port_targets(config):
    """[(ports, file the bridge writes, label)] for the main mask and the node
    kind's extra mask inputs."""
    targets = [(MASK_PORT_NAMES, config.mask_input_path, "Mask")]
    paths = config.extra_mask_paths
    for name, port, _, _, label in extra_mask_inputs(config.erosion_kind):
        targets.append(((port,), paths[name], label))
    return targets


def check_project_paths(config, fix_mask_paths=False):
    """Check that the saved Gaea project reads and writes the bridge's files.

    Swarm builds the project *as saved*, so its File node must load the input EXR
    and its Export nodes must write EXR files into the output folder. Returns a
    list of human-readable problems (empty when everything matches).
    """
    if not config.gaea_project:
        return ["No Gaea project: set Gaea Project, or put {} (or any project with "
                "an {} node) into the scene folder or next to houdini_gaea_bridge.py "
                "(subfolders are searched).".format(
                    project_name_for_kind(config.erosion_kind), config.erosion_kind)]
    if not os.path.isfile(config.gaea_project):
        return ["Gaea project not found: {!r}.".format(config.gaea_project)]
    try:
        with open(config.gaea_project, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (ValueError, OSError) as error:
        return ["Could not read the Gaea project: {}.".format(error)]

    problems = []
    masks = mask_file_nodes(data, ALL_MASK_PORTS)
    if not fix_mask_paths:  # template builds point them to the mask automatically
        for ports, path, what in _mask_port_targets(config):
            for node in mask_file_nodes(data, ports):
                if not _same_path(node_file_path(node), path):
                    problems.append(
                        "The File/Import node {!r} feeding the {} port should load {} "
                        "(loads {!r}); or turn on Use Erosion Template, which sets "
                        "it.".format(node.get("Name"), what, path, node_file_path(node)))
    file_nodes = [node for node in _collect_nodes(data, "File", [])
                  if node not in masks]
    if fix_mask_paths:  # build copies point the input File node to the input
        if not input_file_nodes(data, config):
            problems.append(
                "No File/Import node for the input terrain: the project needs one "
                "(besides the mask's) or one loading a file named {} (found: "
                "{}).".format(config.input_name, ", ".join(
                    repr(node_file_path(node)) for node in file_nodes) or "none"))
    elif not any(_same_path(node_file_path(node), config.input_path)
                 for node in file_nodes):
        problems.append("No File/Import node in the project loads {} (found: "
                        "{}).".format(config.input_path, ", ".join(
                            repr(node_file_path(node)) for node in file_nodes) or "none"))

    exports = _collect_nodes(data, "Export", [])
    matched = set()
    for node in exports:
        layer = _bridge_export_name(config, node)
        if layer is None:
            continue
        matched.add(layer)
        if fix_mask_paths:  # build copies fix Location/Output Path/Format
            continue
        name = str(node.get("Name", "")).strip()
        if node.get("Location") != "Custom" or not _same_path(
                node.get("OutputPath", ""), config.output_dir):
            problems.append("Export node {!r} should use Location 'Custom' with "
                            "Output Path {}.".format(name, config.output_dir))
        formats = _export_formats(node)
        if any(value != "EXR" for value in formats):
            problems.append("Export node {!r} should use Format EXR (is {}).".format(
                name, ", ".join(formats)))
    primary = config.primary_output
    if primary not in matched:
        problems.append("No Export node named {!r} in the project.".format(
            os.path.splitext(config.output_maps.get(primary, "output_height"))[0]))
    return problems


def updated_outputs(config, since):
    """Layers whose output file was (re)written at or after ``since`` (epoch s);
    a rewritten Tint map follows as "tint"."""
    layers = []
    for layer in config.output_maps:
        path = find_output_file(config, layer)
        if path is not None and os.path.getmtime(path) >= since - 1.0:
            layers.append(layer)
    tint = find_tint_file(config)
    if layers and tint is not None and os.path.getmtime(tint) >= since - 1.0:
        layers.append("tint")
    return layers


class SwarmBuild:
    """A Gaea.Swarm.exe build running in the background.

    Swarm needs a real console: with its output redirected it fails on start
    ("invalid handle"). So it gets its own console window, hidden unless
    ``config.show_console``. Its exit code is 0 even when it builds nothing, so
    success is judged by which output files were written (``updated_layers``).
    """

    def __init__(self, config, command=None):
        self.config = config
        self.command = command or swarm_command(config)
        self.started = time.time()
        self.note = ""
        self.on_done = None
        self._process = None

    def start(self):
        kwargs = {"cwd": os.path.dirname(self.command[0]) or None}
        if os.name == "nt":
            info = subprocess.STARTUPINFO()
            if not self.config.show_console:
                info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                info.wShowWindow = 0  # SW_HIDE
            kwargs["startupinfo"] = info
            kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
        self.started = time.time()
        self._process = subprocess.Popen(self.command, **kwargs)
        return self

    @property
    def elapsed(self):
        return time.time() - self.started

    def poll(self):
        """None while running, else Swarm's exit code."""
        return self._process.poll() if self._process else None

    def wait(self, timeout=None):
        return self._process.wait(timeout=timeout)

    def cancel(self):
        if self._process and self._process.poll() is None:
            self._process.kill()

    def updated_layers(self):
        return updated_outputs(self.config, self.started)

    def result_message(self):
        """Status line once the process has exited; ``(ok, message)``."""
        layers = self.updated_layers()
        if layers:
            return True, "Gaea build finished in {:.0f} s ({}).".format(
                self.elapsed, ", ".join(layers))
        return False, (
            "Gaea build ended after {:.0f} s (exit code {}) without writing new "
            "files to {}. Check the project paths, or turn on Show Build Window to "
            "see Swarm's messages.".format(self.elapsed, self.poll(),
                                           self.config.output_dir))


# --------------------------------------------------------------------------- #
# Erosion template: Erosion2 parameters driven from Houdini
# --------------------------------------------------------------------------- #

# Erosion2 parameters as declared by Gaea 2.3 (QuadSpinner.Gaea.Nodes.Erosion2):
# (property, label, group, type, default, min, max). Two-component properties
# (Slope, Altitude in Orographic Influence) are not exposed.
EROSION2_PARAMS = (
    ("Duration", "Duration", "General", "float", 10.0, 1.0, 200.0),
    ("Downcutting", "Downcutting", "General", "float", 0.25, 0.0, 1.0),
    ("ErosionScale", "Erosion Scale", "General", "float", 1000.0, 1.0, 20000.0),
    ("Seed", "Seed", "General", "int", 0, 0, 65535),
    ("NoErosion", "No Erosion", "General", "bool", False, 0, 1),
    ("SuspendedLoadDischargeAmount", "Suspended Load", "Sediment Discharge",
     "float", 1.0, 0.0, 1.0),
    ("SuspendedLoadDischargeAngle", "Suspended Discharge Angle", "Sediment Discharge",
     "float", 24.0, 0.0, 45.0),
    ("BedLoadDischargeAmount", "Bed Load", "Sediment Discharge", "float", 0.0, 0.0, 1.0),
    ("BedLoadDischargeAngle", "Bed Load Discharge Angle", "Sediment Discharge",
     "float", 15.0, 0.0, 45.0),
    ("CoarseSedimentsDischargeAmount", "Coarse Sediments", "Sediment Discharge",
     "float", 0.0, 0.0, 1.0),
    ("CoarseSedimentsDischargeAngle", "Coarse Discharge Angle", "Sediment Discharge",
     "float", 10.0, 0.0, 45.0),
    ("DepositionBoost", "Deposition Boost", "Sediment Discharge", "float", 0.0, 0.0, 1.0),
    ("Shape", "Shape", "Shape", "float", 0.2, 0.0, 1.0),
    ("ShapeSharpness", "Shape Sharpness", "Shape", "float", 0.6, 0.0, 1.0),
    ("ShapeDetailScale", "Shape Detail Scale", "Shape", "float", 0.25, 0.0, 1.0),
    ("Enable", "Enable", "Orographic Influence", "bool", False, 0, 1),
    ("DirectionalPrecipitation", "Directional Precipitation", "Orographic Influence",
     "bool", False, 0, 1),
    ("Direction", "Direction", "Orographic Influence", "int", 0, 0, 360),
    ("RainShadow", "Rain Shadow", "Orographic Influence", "float", 0.8, 0.0, 1.0),
    ("Reverse", "Reverse", "Orographic Influence", "bool", False, 0, 1),
)
EROSION2_DEFAULTS = {spec[0]: spec[4] for spec in EROSION2_PARAMS}
EROSION2_TYPES = {spec[0]: spec[3] for spec in EROSION2_PARAMS}
TEMPLATE_BUILD_NAME = "gaea_template_build.terrain"

# The older Erosion node (QuadSpinner.Gaea.Nodes.Erosion, Gaea 2.3), same layout;
# enums are (property, label, group, "enum", default, values, None). Only the
# Information block is skipped.
EROSION1_AREA_EFFECT = ("None", "ErosionStrength", "RockSoftness", "PrecipitationAmount")
EROSION1_BIAS_TYPE = ("Altitude", "Slope")
EROSION1_PARAMS = (
    ("Duration", "Duration", "Erosion", "float", 0.04, 0.0001, 1.0),
    ("RockSoftness", "Rock Softness", "Erosion", "float", 0.65, 0.05, 1.0),
    ("Strength", "Strength", "Erosion", "float", 0.5, 0.0001, 1.0),
    ("Downcutting", "Downcutting", "Downcutting", "float", 0.1, 0.0, 1.0),
    ("Inhibition", "Inhibition", "Downcutting", "float", 0.5, 0.0, 5.0),
    ("BaseLevel", "Base Level", "Downcutting", "float", 0.0, 0.0, 5.0),
    ("FeatureScale", "Feature Scale", "Scale", "int", 2000, 5, 20000),
    ("RealScale", "Real Scale", "Scale", "bool", True, 0, 1),
    ("TerrainScale", "Terrain Scale", "Scale", "int", 10000, 500, 20000),
    ("Verticality", "Verticality", "Scale", "int", 2000, 5, 20000),
    ("Debris", "Debris", "Flow", "float", 0.0, 0.0, 5.0),
    ("Volume", "Volume", "Flow", "float", 0.0, 0.0, 5.0),
    ("SedimentRemoval", "Sediment Removal", "Flow", "float", 0.0, 0.0, 1.0),
    ("AreaEffect", "Area Effect", "Selective Processing", "enum", "None",
     EROSION1_AREA_EFFECT, None),
    ("BiasType", "Bias Type", "Selective Processing", "enum", "Altitude",
     EROSION1_BIAS_TYPE, None),
    ("Bias", "Bias", "Selective Processing", "float", 0.7, 0.0, 1.0),
    ("Reverse", "Reverse", "Selective Processing", "bool", False, 0, 1),
    ("Seed", "Seed", "Other Settings", "int", 0, 0, 65535),
    ("AggressiveMode", "Aggressive Mode", "Other Settings", "bool", True, 0, 1),
    ("Deterministic", "Deterministic", "Other Settings", "bool", False, 0, 1),
)

# Thermal2 (QuadSpinner.Gaea.Nodes.Thermal2, Gaea 2.3): talus (thermal) erosion.
# Outputs Out, Wear, Deposits; mask port AreaMask. The SedimentRemoval input port
# is left to the project.
THERMAL2_PARAMS = (
    ("Duration", "Duration", "Erosion", "float", 0.04, 0.0001, 1.0),
    ("Strength", "Strength", "Erosion", "float", 0.25, 0.0001, 1.0),
    ("Anisotropy", "Anisotropy", "Erosion", "float", 0.25, 0.0, 1.0),
    ("Angle", "Angle", "Talus", "float", 32.0, 0.0, 90.0),
    ("SedimentRemoval", "Sediment Removal", "Talus", "float", 0.0, 0.0, 1.0),
    ("FeatureScale", "Feature Scale", "Scale", "float", 25.0, 1.0, 300.0),
)

# Wizard2 (QuadSpinner.Gaea.Nodes.Wizard2, Gaea 2.3): Gaea's one-node erosion
# preset, every control a Low / Med / High / Ultra step (enum Generic4). Same
# outputs as Erosion2 (Out, Flow, Wear, Deposits); the Mask port is the one
# every maskable Gaea node has.
WIZARD2_LEVELS = ("Low", "Med", "High", "Ultra")
WIZARD2_PARAMS = (
    ("Power", "Power", "Erosion", "enum", "Low", WIZARD2_LEVELS, None),
    ("Depth", "Depth", "Erosion", "enum", "Med", WIZARD2_LEVELS, None),
    ("Scale", "Scale", "Erosion", "enum", "High", WIZARD2_LEVELS, None),
    ("Deposits", "Deposits", "Erosion", "enum", "Med", WIZARD2_LEVELS, None),
    ("Flow", "Flow", "Erosion", "enum", "Low", WIZARD2_LEVELS, None),
    ("Shape", "Shape", "Erosion", "enum", "Med", WIZARD2_LEVELS, None),
    ("Detail", "Detail", "Erosion", "enum", "High", WIZARD2_LEVELS, None),
    ("Seed", "Seed", "Erosion", "int", 0, 0, 65535),
)

# Craggy (QuadSpinner.Gaea.Nodes.Craggy, Gaea 2.3, Surface category): rocky
# surface detail, ports In / Out only. Its bridge project blends it back with
# a Combine whose Mask port takes the bridge's mask (see COMPANION_NODES).
CRAGGY_PARAMS = (
    ("Size", "Size", "Craggy", "float", 1.5, 0.2, 2.0),
    ("Depth", "Depth", "Craggy", "float", 0.5, 0.0, 1.0),
    ("Shape", "Shape", "Craggy", "float", 0.5, 0.0, 1.0),
    ("Seed", "Seed", "Craggy", "int", 0, 0, 65535),
)

# Combine (QuadSpinner.Gaea.Nodes.Combine, Gaea 2.3). Left to the project: Add
# Input and Swap Inputs (editor buttons that rewire ports: a stored Swap
# Inputs changes nothing in a build, checked with Swarm) and PortCount.
# Where the Mask port is 0 the result is the In port; where it is 1, In and
# Input 2 combined by Mode and Ratio.
COMBINE_MODES = (
    "Blend", "Add", "Screen", "Subtract", "Difference", "Multiply", "Divide",
    "Divide2", "Max", "Min", "Hypotenuse", "Overlay", "Power", "Exclusion", "Dodge",
    "Burn", "SoftLight", "HardLight", "PinLight", "GrainMerge", "GrainExtract",
    "Reflect", "Glow", "Phoenix")
COMBINE_PARAMS = (
    ("Ratio", "Ratio", "Combine", "float", 0.5, 0.0, 1.0),
    ("Mode", "Mode", "Combine", "enum", "Blend", COMBINE_MODES, None),
    ("Clamp", "Output", "Combine", "enum", "Clamp", ("None", "Clamp", "Extend"), None),
    ("Enhance", "Enhance", "Combine", "enum", "None",
     ("None", "Autolevel", "Equalize"), None),
)

# Colorize (QuadSpinner.Gaea.Nodes.Nodes.V3.Colorize, Gaea 3.0): replaces
# SuperColor, Tint, CLUTer, SatMap ... Read from Gaea.Nodes.dll: names, types,
# groups, ranges and the defaults of its Parameter attributes. The bridge
# passes it only the height (port In; Texture, Height and Custom are left to
# the project). Left to the project: GradientData (the gradient editor's stops),
# Start / End (no default declared), LibraryItem (not a parameter),
# MaskModification (the Quick mask editor's state), Capture (a command).
# Defaults as Gaea 3.0 shows a new node (its panel, checked against a saved
# project): Mode Sat Maps, Height 0..1, Slope 0..90 (the attributes declare
# 0.45..0.65 and 0..30, the constructor wins); Swatch mid grey; Seed is random
# per node in Gaea. CLUT is the id (GUID) of the chosen SatMap / CLUT; "" = the
# project's (a "choice": never written when empty).
COLORIZE_MODES = ("Flat", "Gradient", "CLUT", "SatMaps")
COLORIZE_TEXTURE_SOURCES = ("A", "B", "C")
COLORIZE_STYLES = ("Default", "Natural", "Natural2", "Natural3")
COLORIZE_MASKS = ("None", "Quick", "Custom")
COLORIZE_ENHANCE = ("None", "Autolevel", "Equalize")
COLORIZE_PARAMS = (
    ("Mode", "Mode", "Color Production", "enum", "SatMaps", COLORIZE_MODES, None),
    ("Swatch", "Swatch", "Color Production", "color", (0.5, 0.5, 0.5), 0.0, 1.0),
    ("CLUT", "Palette Id", "Color Production", "choice", "", (), None),
    ("Range", "Range", "Color Production", "float2", (0.0, 1.0), 0.0, 1.0),
    ("Bias", "Bias", "Color Production", "float", 0.0, -1.0, 1.0),
    ("Reverse", "Reverse", "Color Production", "bool", False, 0, 1),
    ("Seed", "Seed", "Color Production", "int", 0, 0, 65535),
    ("TextureSource", "Texture Source", "Color Production", "enum", "A",
     COLORIZE_TEXTURE_SOURCES, None),
    ("Style", "Style", "Color Production", "enum", "Default", COLORIZE_STYLES, None),
    ("Scale", "Scale", "Color Production", "float", 0.5, 0.0, 1.0),
    ("Offset", "Offset", "Color Production", "float", 0.5, 0.0, 1.0),
    ("Chaos", "Chaos", "Color Production", "float", 0.5, 0.0, 1.0),
    ("Extra", "Extra", "Color Production", "bool", False, 0, 1),
    ("Mask", "Mask", "Blend with Previous", "enum", "Quick", COLORIZE_MASKS, None),
    ("Influence", "Influence", "Blend with Previous", "float", 1.0, 0.0, 1.0),
    ("Blend", "Blend", "Blend with Previous", "enum", "Blend", COMBINE_MODES, None),
    ("HeightRange", "Height", "Blend with Previous", "float2", (0.0, 1.0), 0.0, 1.0),
    ("HeightFalloff", "Falloff", "Blend with Previous", "float", 0.15,
     0.0001, 1.0),
    ("SlopeRange", "Slope", "Blend with Previous", "float2", (0.0, 90.0), 0.0, 90.0),
    ("SlopeFalloff", "Falloff", "Blend with Previous", "float", 15.0,
     0.0001, 90.0),
    ("WarpSize", "Warp", "Blend with Previous", "float", 0.5, 0.0, 1.0),
    ("WarpStrength", "Strength", "Blend with Previous", "float", 0.0, 0.0, 1.0),
    ("Enhance", "Enhance", "Post Process", "enum", "Autolevel", COLORIZE_ENHANCE, None),
    ("ColorByID", "Color by ID", "Post Process", "bool", False, 0, 1),
)
# Dunes (QuadSpinner.Gaea.Nodes.Dunes, Gaea 3.0, Simulate): wind-blown sand.
# Ports In, Mask (the bridge's mask), SandIn, Emitter, Removal (left to the
# project); outputs Out, Wear, Sand. Ranges and names from Gaea.Nodes.dll;
# defaults as a new node shows them in Gaea 3.0 (Sand Amount 0.01, Emission
# 0.25, Removal 1.0 differ from the dll's reset values 1, 0.5, 0.5). Feature
# Scale's new-node value is not known (100 = the dll's reset value). Emission
# works only with the Emitter port connected, Removal with the Removal port.
DUNES_SAND_IN = ("Added", "Included")
DUNES_PARAMS = (
    ("Duration", "Duration", "Dunes", "float", 0.05, 0.0, 1.0),
    ("FeatureScale", "Feature Scale", "Dunes", "float", 100.0, 1.0, 2000.0),
    ("ProfileAsymmetry", "Profile Asymmetry", "Dunes", "float", 0.5, 0.0001, 1.0),
    ("WindAzimuth", "Wind Azimuth", "Dunes", "float", 90.0, 0.0, 360.0),
    ("ReposeAngle", "Repose Angle", "Dunes", "float", 32.0, 0.0, 90.0),
    ("Amount", "Sand Amount", "Dunes", "float", 0.01, 0.0, 1.0),
    ("Emission", "Emission", "Dunes", "float", 0.25, 0.0001, 1.0),
    ("Removal", "Removal", "Dunes", "float", 1.0, 0.0001, 1.0),
    ("SandInMode", "Sand In", "Dunes", "enum", "Added", DUNES_SAND_IN, None),
)

# Kinds with defaults not all known for Gaea 3: their values are not pinned in
# build copies, so a value left alone keeps Gaea's own default.
UNPINNED_KINDS = ("Colorize", "Dunes", "Glaciation")

# Glaciation (QuadSpinner.Gaea.Nodes.Glaciation, Gaea 3.0, Simulate): glacial
# carving. Ports In, Mask (the bridge's mask), AreaMask (left to the project);
# outputs Out, Wear, Flow. Names, ranges and defaults from Gaea.Nodes.dll;
# Glaciation.UpdateUI shows Spread / Width / Depth in Glaciation mode, nine
# values in Crumble mode, Direction in both, and the last six in Flow Lines.
GLACIATION_MODES = ("Glaciation", "Crumble", "FlowLines")
GLACIATION_DIRECTIONS = ("X", "N", "E", "S", "W")
GLACIATION_DOWNCUTTING = ("Destructive", "Pits", "Flows", "Rivers", "Riversx2",
                          "Riversx4", "Flooding", "Floodingx2", "Flooding_x4")
GLACIATION_QUALITY = ("Quarter", "Third", "Half", "Full")
GLACIATION_PARAMS = (
    ("Mode", "Mode", "Glaciation", "enum", "Glaciation", GLACIATION_MODES, None),
    ("Strength", "Spread", "Glaciation", "float", 0.5, 0.0, 1.0),
    ("Scale", "Width", "Glaciation", "float", 0.5, 0.0, 1.0),
    ("Depth", "Depth", "Glaciation", "float", 0.3, 0.0, 1.0),
    ("Duration", "Duration", "Glaciation", "float", 0.25, 0.0, 1.0),
    ("CrumbleStrength", "Crumble Strength", "Glaciation", "float", 0.5, 0.0, 1.0),
    ("Coverage", "Coverage", "Glaciation", "float", 0.75, 0.0, 1.0),
    ("Horizontal", "Horizontal", "Glaciation", "float", 0.45, 0.0, 1.0),
    ("Vertical", "Vertical", "Glaciation", "float", 0.0, -1.0, 1.0),
    ("RockHardness", "Rock Hardness", "Glaciation", "float", 0.45, 0.0, 1.0),
    ("Edge", "Edge", "Glaciation", "float", 0.45, 0.0, 1.0),
    ("Downcutting", "Downcutting", "Glaciation", "float", 0.0, 0.0, 1.0),
    ("CrumbleDepth", "Crumble Depth", "Glaciation", "float", 0.2, 0.0, 1.0),
    ("Direction", "Direction", "Glaciation", "enum", "X", GLACIATION_DIRECTIONS, None),
    ("Impact", "Impact", "Glaciation", "float", 0.1, 0.0, 1.0),
    ("Width", "Width", "Glaciation", "float", 0.01, 0.0, 1.0),
    ("FlowDepth", "Flow Depth", "Glaciation", "float", 0.2, 0.0, 1.0),
    ("FlowDowncutting", "Flow Downcutting", "Glaciation", "enum", "Flows",
     GLACIATION_DOWNCUTTING, None),
    ("Quality", "Quality", "Glaciation", "enum", "Quarter", GLACIATION_QUALITY, None),
    ("SmoothEdges", "Smooth Edges", "Glaciation", "bool", True, 0, 1),
)

# Rocky nodes (Gaea 3, Surface > Rocky): each changes the terrain on its In
# port and is blended back by a Combine whose Mask is the bridge's mask, like
# Craggy (see COMPANION_NODES / MASKED_EFFECT_KINDS). Names, ranges and enums
# from Gaea.Nodes.dll (no UpdateUI: every value always shows); defaults as a
# new node shows them in Gaea 3.0 where the dll declares none or differs
# (Outcrops Height / Rotation).
FRACTURE_GUIDES = ("None", "Guided", "Inverted")
FRACTURE_PARAMS = (
    ("Size", "Size", "Fracture", "float", 0.25, 0.0, 1.0),
    ("Depth", "Depth", "Fracture", "float", 0.25, 0.0, 1.0),
    ("Gap", "Gap", "Fracture", "float", 0.0, 0.0, 1.0),
    ("Cohesion", "Cohesion", "Fracture", "float", 0.5, 0.0, 1.0),
    ("Stacks", "Stacks", "Fracture", "float", 0.5, 0.0, 1.0),
    ("Direction", "Direction", "Fracture", "float", 0.0, 0.0, 360.0),
    ("Shape", "Shape", "Fracture", "enum", "None", FRACTURE_GUIDES, None),
    ("Space", "Space", "Fracture", "enum", "None", FRACTURE_GUIDES, None),
    ("Seed", "Seed", "Fracture", "int", 0, 0, 65535),
)
OUTCROP_TYPES = ("A", "B", "C", "D")
OUTCROPS_PARAMS = (
    ("Type", "Type", "Outcrops", "enum", "A", OUTCROP_TYPES, None),
    ("Variations", "Variations", "Outcrops", "int", 3, 2, 10),
    ("Strata", "Strata", "Outcrops", "float", 0.1, 0.0, 1.0),
    ("Density", "Density", "Outcrops", "float", 0.2, 0.0, 1.0),
    ("Shape", "Shape", "Outcrops", "float", 0.0, -1.0, 1.0),
    ("Chipped", "Chipped", "Outcrops", "bool", True, 0, 1),
    ("Seed", "Seed", "Outcrops", "int", 0, 0, 65535),
    ("Size", "Size", "Variation Range", "float2", (0.65, 1.0), 0.0, 1.0),
    ("Height", "Height", "Variation Range", "float2", (0.45, 1.0), 0.0, 1.0),
    ("Rotation", "Rotation", "Variation Range", "float2", (0.22, 0.33), 0.0, 1.0),
)
ROCK_STYLES = ("A", "B", "C")
ROCKNOISE_PARAMS = (
    ("Size", "Size", "RockNoise", "float2", (0.2, 0.6), 0.0, 1.0),
    ("Variety", "Variety", "RockNoise", "int", 1, 1, 10),
    ("Octaves", "Octaves", "RockNoise", "int", 50, 2, 500),
    ("Seed", "Seed", "RockNoise", "int", 0, 0, 65535),
    ("Style", "Style", "RockNoise", "enum", "A", ROCK_STYLES, None),
)
ROCK_CLUSTERS = ("Off", "Large", "Small", "Shattered")
ROCK_RELIEF = ("Off", "Sharp", "Soft", "Stratified")
ROCKSCAPE_PARAMS = (
    ("Size", "Size", "Rockscape", "float", 0.5, 0.0, 1.0),
    ("Erosion", "Erosion", "Rockscape", "float", 0.5, 0.0, 1.0),
    ("Breakage", "Breakage", "Rockscape", "float", 0.25, 0.01, 1.0),
    ("Roughness", "Roughness", "Rockscape", "float", 0.7, 0.0, 1.0),
    ("Jitter", "Jitter", "Rockscape", "float", 0.5, 0.0, 1.0),
    ("Clusters", "Clusters", "Rockscape", "enum", "Off", ROCK_CLUSTERS, None),
    ("Relief", "Relief", "Rockscape", "enum", "Off", ROCK_RELIEF, None),
    ("Seed", "Seed", "Rockscape", "int", 0, 0, 65535),
)
ROCKY_KINDS = ("Fracture", "Outcrops", "RockNoise", "Rockscape")
UNPINNED_KINDS += ROCKY_KINDS

# Colorize's Texture port ("Tex Guide"): fed from the bridge's second input; with
# nothing wired the port is left empty in the build copy, as in Gaea, instead of
# getting an all-white guide.
DETACH_UNWIRED_MASK = ("Colorize",)

# Further Gaea nodes of a bridge's project whose values sit in the same tab:
# kind -> ((node kind, parameter name prefix, spec), ...). The prefix keeps the
# names of the two nodes apart (Combine_Ratio); the companion is the node of
# that kind the main node feeds (else the only one in the project).
COMPANION_NODES = {
    kind: (("Combine", "Combine_", COMBINE_PARAMS),)
    for kind in ("Craggy",) + ROCKY_KINDS
}


# Kinds whose effect the Combine applies through the bridge's mask: the main
# node must feed the Combine's Input 2 and the terrain under it its In, so the
# effect lands only where the mask is (see COMBINE_PARAMS). Build copies are
# rewired when the project has the two the other way round.
MASKED_EFFECT_KINDS = ("Craggy",) + ROCKY_KINDS


def _port_list(node):
    ports = node.get("Ports")
    if isinstance(ports, dict):
        ports = ports.get("$values")
    return [port for port in ports or () if isinstance(port, dict)]


def _port_named(node, name):
    for port in _port_list(node):
        if str(port.get("Name", "")).strip().casefold() == name:
            return port
    return None


def order_masked_effect(main_node, combine):
    """Wire the Combine ``combine`` as the bridge needs it: the terrain under
    the effect (what feeds ``main_node``'s In) on In, ``main_node`` on Input 2,
    so the Combine's Mask limits the effect. Handles a project with the two the
    other way round and one with Input 2 left empty (the Rocky projects).
    Returns True when the copy was rewired."""
    main_in = _port_named(main_node, "in")
    terrain = main_in.get("Record") if main_in else None
    first, second = _port_named(combine, "in"), _port_named(combine, "input2")
    if not isinstance(terrain, dict) or first is None or second is None:
        return False
    main_id, combine_id = main_node.get("Id"), combine.get("Id")
    wanted = {"In": (terrain.get("From"), terrain.get("FromPort", "Out")),
              "Input2": (main_id, "Out")}
    changed = False
    for port, (source, source_port) in ((first, wanted["In"]),
                                        (second, wanted["Input2"])):
        record = port.get("Record")
        if isinstance(record, dict) and record.get("From") == source and \
                record.get("FromPort", "Out") == source_port:
            continue
        port["Record"] = {"From": source, "To": combine_id,
                          "FromPort": source_port, "ToPort": port.get("Name"),
                          "IsValid": True}
        changed = True
    return changed


def _prefixed(prefix, specs):
    return tuple((prefix + spec[0],) + tuple(spec[1:]) for spec in specs)


# Gaea node kind (type name) -> its parameter spec: one bridge HDA per kind
# (companion nodes' parameters appended, prefixed).
EROSION_SPECS = {"Erosion2": EROSION2_PARAMS, "Erosion": EROSION1_PARAMS,
                 "Thermal2": THERMAL2_PARAMS,
                 "Wizard2": WIZARD2_PARAMS, "Colorize": COLORIZE_PARAMS,
                 "Dunes": DUNES_PARAMS, "Glaciation": GLACIATION_PARAMS}
for _kind, _params in (("Craggy", CRAGGY_PARAMS), ("Fracture", FRACTURE_PARAMS),
                       ("Outcrops", OUTCROPS_PARAMS), ("RockNoise", ROCKNOISE_PARAMS),
                       ("Rockscape", ROCKSCAPE_PARAMS)):
    EROSION_SPECS[_kind] = _params + _prefixed(
        "Combine_", COMPANION_NODES[_kind][0][2])


def spec_parts(kind):
    """[(Gaea node kind, prefix, spec)]: the main node's own parameters (prefix
    "") and each companion node's, unprefixed."""
    companions = COMPANION_NODES.get(kind, ())
    prefixes = tuple(prefix for _, prefix, _ in companions)
    main = tuple(spec for spec in erosion_spec(kind)
                 if not (prefixes and spec[0].startswith(prefixes)))
    return [(kind, "", main)] + [(ckind, prefix, specs)
                                 for ckind, prefix, specs in companions]


def find_companion_node(data, main_node, kind):
    """The ``kind`` node (e.g. Combine) that ``main_node`` feeds, else the only
    one of that kind in the project."""
    nodes = _collect_nodes(data, kind, [])
    linked = [node for node in nodes
              if any(source == main_node.get("Id") for _, source in _port_sources(node))]
    candidates = linked or nodes
    if not candidates:
        raise ValueError("The Gaea project has no {} node.".format(kind))
    if len(candidates) > 1:
        raise ValueError("The project has several {} nodes fed by {} ({}); keep "
                         "one.".format(kind, main_node.get("Name"), ", ".join(
                             repr(n.get("Name")) for n in candidates)))
    return candidates[0]


def bridge_nodes_of_project(data, kind, node_name=""):
    """[(Gaea node dict, prefix, spec)] a bridge of ``kind`` drives in a parsed
    project: its main node and its companions (see COMPANION_NODES)."""
    main = find_erosion_node(data, node_name, kind)
    found = []
    for part_kind, prefix, specs in spec_parts(kind):
        node = main if not prefix else find_companion_node(data, main, part_kind)
        found.append((node, prefix, specs))
    return found


def erosion_spec(kind):
    try:
        return EROSION_SPECS[kind]
    except KeyError:
        raise ValueError("Unknown erosion node kind {!r} (expected one of {}).".format(
            kind, ", ".join(EROSION_SPECS)))


def erosion_types(kind):
    return {spec[0]: spec[3] for spec in erosion_spec(kind)}


def erosion_defaults(kind):
    return {spec[0]: spec[4] for spec in erosion_spec(kind)}


def _coerce_kind(kind, value):
    if kind == "bool":
        return bool(value)
    if kind == "int":
        return int(round(float(value)))
    if kind == "color":
        if isinstance(value, dict):
            value = (value.get("R", 0.0), value.get("G", 0.0), value.get("B", 0.0))
        return tuple(float(component) for component in value)[:3]
    if kind in ("enum", "choice"):
        return "" if value is None else str(value).strip()
    if kind == "float2":
        if isinstance(value, dict):  # Gaea leaves out components equal to 0
            value = (value.get("X", 0.0), value.get("Y", 0.0))
        x, y = (float(component) for component in value)
        return (x, y)
    return float(value)


def _same_kind(kind, a, b):
    a, b = _coerce_kind(kind, a), _coerce_kind(kind, b)
    if kind == "float":
        return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))
    if kind in ("color", "float2"):
        return all(abs(x - y) <= 1e-6 for x, y in zip(a, b))
    return a == b


def _to_gaea(kind, value):
    """Value as Gaea stores it in a .terrain."""
    value = _coerce_kind(kind, value)
    if kind == "color":
        return {"R": value[0], "G": value[1], "B": value[2]}
    if kind == "float2":
        return {"X": value[0], "Y": value[1]}
    return value


def find_gaea_node(data, kind, node_name="", setting="Node"):
    """The ``kind`` node ("Erosion2", "Erosion") of a parsed .terrain. With
    several, pick by name."""
    nodes = _collect_nodes(data, kind, [])
    if not nodes:
        raise ValueError("The Gaea project has no {} node.".format(kind))
    if node_name:
        for node in nodes:
            if str(node.get("Name", "")).strip() == node_name.strip():
                return node
        raise ValueError("No {} node named {!r} (found: {}).".format(
            kind, node_name, ", ".join(repr(n.get("Name")) for n in nodes)))
    if len(nodes) > 1:
        raise ValueError("The project has several {} nodes ({}); set {} to the one "
                         "to drive.".format(kind, ", ".join(
                             repr(n.get("Name")) for n in nodes), setting))
    return nodes[0]


def find_erosion_node(data, node_name="", kind="Erosion2"):
    """The erosion node dict (``kind``: "Erosion2" or "Erosion") of a parsed
    .terrain. With several, pick by name."""
    erosion_spec(kind)  # validates the kind
    return find_gaea_node(data, kind, node_name, "Erosion Node")


def _port_sources(node):
    """[(port name, source node id)] of a Gaea node's connected input ports."""
    ports = node.get("Ports")
    if isinstance(ports, dict):
        ports = ports.get("$values")
    sources = []
    for port in ports if isinstance(ports, list) else ():
        record = port.get("Record") if isinstance(port, dict) else None
        if isinstance(record, dict) and record.get("From") is not None:
            sources.append((str(port.get("Name", "")), record.get("From")))
    return sources


def _nodes_by_id(data):
    nodes = {}

    def walk(value):
        if isinstance(value, dict):
            if "Id" in value and ".Nodes." in str(value.get("$type", "")):
                nodes[value["Id"]] = value
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(data)
    return nodes


def _upstream(by_id, start_ids):
    """Ids of ``start_ids`` and everything feeding them, through any port."""
    seen = set()
    stack = list(start_ids)
    while stack:
        node_id = stack.pop()
        if node_id in seen or node_id not in by_id:
            continue
        seen.add(node_id)
        stack.extend(source for _, source in _port_sources(by_id[node_id]))
    return seen


def strip_tint_exports(data, config):
    """Remove the Tint Export node(s) from a parsed .terrain together with every
    node that feeds nothing else (the Tint / Combine chain), so a build skips
    them. Nodes also feeding a remaining Export stay. Returns the removed names.

    Safe to do in the JSON: a node's "$id" is only referenced from its own ports
    and Erosion2's output ports don't record their consumers.
    """
    exports = _collect_nodes(data, "Export", [])
    dropped = [e.get("Id") for e in exports if _bridge_export_name(config, e) == "tint"]
    if not dropped:
        return []
    by_id = _nodes_by_id(data)
    keep = _upstream(by_id, [e.get("Id") for e in exports if e.get("Id") not in dropped])
    remove = _upstream(by_id, dropped) - keep
    removed = []

    def prune(value):
        if isinstance(value, dict):
            for key in list(value):
                child = value[key]
                if (isinstance(child, dict) and child.get("Id") in remove
                        and ".Nodes." in str(child.get("$type", ""))):
                    removed.append(str(child.get("Name", key)).strip())
                    del value[key]
                else:
                    prune(child)
        elif isinstance(value, list):
            for child in value:
                prune(child)

    prune(data)
    return removed


def read_node_params(node, specs):
    """Values of a Gaea node: stored values, Gaea defaults for the rest."""
    values = {}
    for spec in specs:
        name, kind, default = spec[0], spec[3], spec[4]
        try:
            values[name] = _coerce_kind(kind, node.get(name, default))
        except (TypeError, ValueError):
            values[name] = _coerce_kind(kind, default)
    return values


def apply_node_params(node, specs, values, pin=False):
    """Write the values that differ from the node's current ones; unknown names
    are skipped. Returns the names that changed.

    ``pin``: also store values the node leaves to its default. Gaea saves only
    values that differ from the default and the specs hold Gaea 2.3's defaults,
    which Gaea 3 changed for some properties (its migration writes e.g. Thermal
    Anisotropy 0.25 out): pinned, Gaea 3 builds the values Houdini shows."""
    known = {spec[0]: spec for spec in specs}
    changed = []
    for name, value in sorted(values.items()):
        spec = known.get(name)
        if spec is None:
            continue
        kind, default = spec[3], spec[4]
        if kind == "enum" and str(value) not in spec[5]:
            continue
        if kind == "choice" and not _coerce_kind(kind, value):
            continue  # "": the project's own value
        try:
            if _same_kind(kind, value, node.get(name, default)):
                if pin and name not in node:
                    node[name] = _to_gaea(kind, value)
                continue
            node[name] = _to_gaea(kind, value)
        except (TypeError, ValueError):
            continue
        changed.append(name)
    return changed


def _load_project(path):
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


# --------------------------------------------------------------------------- #
# Colorize palettes: Gaea 3's gradient library (Resources/Color/Gradients.json)
# --------------------------------------------------------------------------- #

# Gradients.json: {"Gradients": [{"Id": GUID, "Name": "0017", "Colors": base64 of
# 512 RGB8 stops, "Analysis": {"c": {category: score 0..1}, ...}}]}. Colorize's
# CLUT property is the Id of the chosen one (SatMaps and CLUT modes).
# UserGradients.json next to it holds the user's own, same layout.
CLUT_STRIP_WIDTH = 512  # each palette: 512 RGB8 stops
CLUT_ENTRY_SIZE = CLUT_STRIP_WIDTH * 3
GRADIENT_FILES = ("Gradients.json", "UserGradients.json")
# Gaea's own classification of each gradient (Analysis "c"), offered as filters.
GRADIENT_CATEGORIES = ("Rock", "Earthy", "Desert", "Vegetation", "Water", "SnowIce",
                       "Mineral", "Lava", "Warm", "Cool", "Muted", "Vivid",
                       "HighContrast", "Neutral")
_GRADIENT_CACHE = {}   # path -> ((size, mtime), [Gradient])


@dataclass
class Gradient:
    id: str
    name: str
    strip: bytes            # CLUT_ENTRY_SIZE bytes of sRGB stops
    scores: dict            # category -> 0..1 (Gaea's analysis)
    user: bool = False
    index: int = 0          # position in its file: Gaea's list number (016)

    @property
    def label(self):
        """The number Gaea's list shows on the chosen palette: "016" (the
        library's 17th, Name "0017"); user palettes "U003"."""
        return ("U{:03d}" if self.user else "{:03d}").format(self.index)


def gradient_library_paths(gaea_exe):
    """The gradient library files next to Gaea.exe (Resources/Color), or []."""
    if not gaea_exe:
        return []
    folder = os.path.join(os.path.dirname(gaea_exe), "Resources", "Color")
    return [os.path.join(folder, name) for name in GRADIENT_FILES]


def _read_gradient_file(path, user=False):
    import base64

    try:
        info = os.stat(path)
    except OSError:
        return []
    stamp = (info.st_size, info.st_mtime_ns)
    cached = _GRADIENT_CACHE.get(path)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            entries = (json.load(handle) or {}).get("Gradients") or []
    except (OSError, ValueError):
        return []
    gradients = []
    for entry in entries:
        try:
            strip = base64.b64decode(entry.get("Colors") or "")
        except (TypeError, ValueError):
            continue
        if len(strip) != CLUT_ENTRY_SIZE or not entry.get("Id"):
            continue
        scores = ((entry.get("Analysis") or {}).get("c") or {})
        gradients.append(Gradient(str(entry["Id"]).lower(), str(entry.get("Name", "")),
                                  strip, dict(scores), user, len(gradients)))
    _GRADIENT_CACHE[path] = (stamp, gradients)
    return gradients


def load_gradients(gaea_exe):
    """Every gradient of the Gaea install's library, then the user's; [] when
    Gaea Exe is not set or the files are missing."""
    gradients = []
    for index, path in enumerate(gradient_library_paths(gaea_exe)):
        gradients += _read_gradient_file(path, user=index > 0)
    return gradients


def find_gradient(gradients, gradient_id):
    """The gradient with that id (case ignored), or None."""
    wanted = str(gradient_id or "").strip().lower()
    for gradient in gradients:
        if gradient.id == wanted:
            return gradient
    return None


def filter_gradients(gradients, category="", text=""):
    """Gradients scoring at least 0.5 in ``category`` (best first), else all in
    library order; ``text`` keeps those whose number (016) contains it."""
    if category:
        gradients = sorted((g for g in gradients if g.scores.get(category, 0.0) >= 0.5),
                           key=lambda g: -g.scores.get(category, 0.0))
    text = str(text or "").strip().casefold()
    if text:
        gradients = [g for g in gradients if text in g.label.casefold()]
    return list(gradients)


def gradient_colors(strip, samples=16, reverse=False):
    """``samples`` evenly spaced stops of a gradient strip as linear (r, g, b)
    in 0..1 (sRGB bytes converted, as Houdini's ramps expect)."""
    samples = max(2, int(samples))
    colors = []
    for i in range(samples):
        pixel = int(round(i * (CLUT_STRIP_WIDTH - 1) / float(samples - 1)))
        if reverse:
            pixel = CLUT_STRIP_WIDTH - 1 - pixel
        colors.append(tuple(_srgb_to_linear(strip[pixel * 3 + c] / 255.0)
                            for c in range(3)))
    return colors


def _reverse_strip(strip):
    pixels = [strip[i:i + 3] for i in range(0, len(strip), 3)]
    return b"".join(reversed(pixels))


def _srgb_to_linear(value):
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def read_erosion_params(path, node_name="", kind="Erosion2"):
    """Erosion values of a project: stored values, Gaea defaults for the rest
    (Gaea only saves values that differ from the default)."""
    values = {}
    for node, prefix, specs in bridge_nodes_of_project(_load_project(path), kind,
                                                        node_name):
        values.update({prefix + name: value
                       for name, value in read_node_params(node, specs).items()})
    return values


def texture_guide_notes(wired, mask_info, coverage):
    """Status lines about what Colorize's Texture port (Tex Guide) gets.

    Without a guide Gaea textures the terrain's own height, so a guide that is
    the height again (Auto falls back to 'height' when the input's 'mask' layer
    is empty, e.g. a bridge's Terrain output) gives the very same pattern."""
    if not wired:
        return ["Texture Guide: not connected; Colorize uses the terrain itself."]
    layer = mask_info.get("layer")
    notes = ["Texture Guide: {} ({:.0%} non-zero).".format(
        "layer '{}'".format(layer) if layer else mask_info.get("source", "?"),
        coverage)]
    if layer == "height":
        notes.append(
            "WARNING: the Texture Guide is a height layer: with the same terrain "
            "the pattern is the same as without a guide. Connect a mask output "
            "(Erosion2 Flow / Wear / Deposits, Dunes Sand ...) or set Texture "
            "Guide Layer to a mask layer (flow, wear, sediment, sand).")
    elif coverage < 1e-4:
        notes.append("WARNING: the Texture Guide is empty (all 0) here.")
    return notes


def detach_mask_ports(data, config):
    """Disconnect the main mask port(s) of the bridge's Gaea node (Colorize:
    Texture). Returns the names of the ports that were connected."""
    node = find_erosion_node(data, config.erosion_node, kind=config.erosion_kind)
    ports = node.get("Ports", {})
    ports = ports.get("$values", []) if isinstance(ports, dict) else ports or []
    detached = []
    for port in ports:
        if isinstance(port, dict) and str(port.get("Name", "")).casefold() in \
                MASK_PORT_NAMES and port.get("Record"):
            port.pop("Record")
            detached.append(port.get("Name"))
    return detached


def write_template_copy(config, destination):
    """Write a copy of the template with the Houdini Erosion2 values.

    Only values that differ from the template are written; parameters the bridge
    doesn't know are left as they are. Returns the names that were changed.
    """
    data = _load_project(config.gaea_project)
    gaea3 = project_gaea_major(data) >= 3
    changed = []
    if config.use_template:
        parts = bridge_nodes_of_project(data, config.erosion_kind, config.erosion_node)
        prefixes = tuple(prefix for _, prefix, _ in parts if prefix)
        for node, prefix, specs in parts:
            if prefix:
                values = {name[len(prefix):]: value
                          for name, value in config.erosion_params.items()
                          if name.startswith(prefix)}
            else:
                values = {name: value for name, value in config.erosion_params.items()
                          if not (prefixes and name.startswith(prefixes))}
            pin = gaea3 and config.erosion_kind not in UNPINNED_KINDS
            changed += [prefix + name for name in
                        apply_node_params(node, specs, values, pin=pin)]
    if config.erosion_kind in MASKED_EFFECT_KINDS:
        parts = bridge_nodes_of_project(data, config.erosion_kind, config.erosion_node)
        if order_masked_effect(parts[0][0], parts[1][0]):
            changed.append("combine inputs ordered for the mask")
    if not config.build_tint:
        removed = strip_tint_exports(data, config)
        if removed:
            changed.append("tint skipped ({} nodes)".format(len(removed)))
    for node in input_file_nodes(data, config):
        if not _same_path(node_file_path(node), config.input_path):
            set_node_file_path(node, os.path.normpath(config.input_path))
            if "input file" not in changed:
                changed.append("input file")
    for ports, path, label in _mask_port_targets(config):
        for mask in mask_file_nodes(data, ports):
            if not _same_path(node_file_path(mask), path):
                set_node_file_path(mask, os.path.normpath(path))
                note = "mask file" if ports == MASK_PORT_NAMES else \
                    "{} file".format(label.lower())
                if note not in changed:
                    changed.append(note)
    # After the paths: the then unused Import still reads the bridge's mask file.
    if config.erosion_kind in DETACH_UNWIRED_MASK and not config.mask_connected:
        if detach_mask_ports(data, config):
            changed.append("mask port left empty (no input)")
    # The bridge's Export nodes must write EXR into the output folder.
    fixed = False
    for export in _collect_nodes(data, "Export", []):
        if _bridge_export_name(config, export) is None:
            continue
        if export.get("Location") != "Custom":
            export["Location"] = "Custom"
            fixed = True
        if not _same_path(export.get("OutputPath", ""), config.output_dir):
            export["OutputPath"] = os.path.normpath(config.output_dir)
            fixed = True
        # Gaea 3's default format is not known to be EXR: stated there.
        if export.get("Format", None if gaea3 else "EXR") != "EXR":
            export["Format"] = "EXR"
            fixed = True
        save = export.get("SaveDefinition")
        if isinstance(save, dict) and save.get("Format", "EXR") != "EXR":
            save["Format"] = "EXR"
            fixed = True
        if export.get("IfFileExists", "Overwrite") != "Overwrite":
            export["IfFileExists"] = "Overwrite"
            fixed = True
    if fixed:
        changed.append("export paths")
    folder = os.path.dirname(destination)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(destination, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    return changed


def template_build_path(config):
    return os.path.join(config.bridge_dir, TEMPLATE_BUILD_NAME)


def build_settings(config):
    """Everything besides the input heights that changes what Gaea produces:
    part of the export cache signature."""
    settings = {"build_resolution": int(config.build_resolution or 0)}
    if config.gaea_project and os.path.isfile(config.gaea_project):
        info = os.stat(config.gaea_project)  # a re-saved project means rebuild
        settings["project"] = [info.st_size, info.st_mtime_ns // 1000000]
    if config.use_template:
        settings["template"] = {"node": config.erosion_node,
                                "kind": config.erosion_kind,
                                "params": dict(config.erosion_params)}
    settings["build_tint"] = bool(config.build_tint)
    return settings


def validate_build(config):
    """Problems that stop a Swarm build before it starts (empty list = go)."""
    problems = []
    exe = swarm_exe_path(config)
    if not exe or not os.path.isfile(exe):
        problems.append("Gaea.Swarm.exe not found ({!r}). Set Gaea Exe or Gaea Swarm "
                        "Exe on the Paths tab.".format(exe))
    if not os.path.isfile(config.input_path):
        problems.append("No exported input yet: press Export first.")
    problems += check_project_paths(config, fix_mask_paths=config.builds_copy)
    if config.builds_copy and config.gaea_project and os.path.isfile(
            config.gaea_project):
        try:
            data = _load_project(config.gaea_project)
            if config.use_template:
                bridge_nodes_of_project(data, config.erosion_kind, config.erosion_node)
        except (ValueError, OSError) as error:
            problems.append(str(error))
    return problems


# --------------------------------------------------------------------------- #
# Houdini helpers (require hou)
# --------------------------------------------------------------------------- #

def _set_first_available_parm(node, candidates, value):
    """Set the first existing parameter from ``candidates`` and return its name."""
    for name in candidates:
        parm = node.parm(name)
        if parm is not None:
            parm.set(value)
            return name
    raise RuntimeError(
        "Node {} has none of the expected parameters: {}".format(
            node.path(), ", ".join(candidates)
        )
    )


def _find_parm_by_label(node, label):
    target_label = label.strip().casefold()
    for parm in node.parms():
        template = parm.parmTemplate()
        if template.label().strip().casefold() == target_label:
            return parm
    return None


def _press_first_available(node, candidates, labels):
    """Press the first matching button parm (by name, then by label)."""
    for name in candidates:
        parm = node.parm(name)
        if parm is not None:
            parm.pressButton()
            return name
    for label in labels:
        parm = _find_parm_by_label(node, label)
        if parm is not None:
            parm.pressButton()
            return parm.name()
    raise RuntimeError(
        "Could not find a save/execute button on {} (tried {} / {})".format(
            node.path(), ", ".join(candidates), ", ".join(labels)
        )
    )


def _create_node_from_candidates(parent, type_names, node_name):
    last_error = None
    for type_name in type_names:
        try:
            return parent.createNode(type_name, node_name=node_name)
        except Exception as error:  # hou.OperationFailed and friends
            last_error = error
    raise RuntimeError(
        "Could not create any of {} under {}: {}".format(
            ", ".join(type_names), parent.path(), last_error
        )
    )


# --------------------------------------------------------------------------- #
# Houdini version compatibility (19.5 and 20.x)
# --------------------------------------------------------------------------- #
# Known differences, checked against the SideFX docs of both versions:
# * hou.Volume.voxelSize() exists only from Houdini 20; indexToPos() exists in both.
# * hou.Volume.resolution() returns a hou.Vector3 of floats in 19.5, a tuple of
#   ints in 20.x.
# * HeightField Output's resolution toggle is "Use Resolution" in 19.5 and part of
#   "Resolution" in 20.x.
# Parameters are looked up from candidate names, and every export is read back
# and checked, so an unknown difference fails loudly instead of exporting a flat
# terrain. tools/houdini_compat_check.py reports what a given Houdini has.

HFOUT_FORMAT_PARMS = ("out_format", "format")
HFOUT_USE_RES_PARMS = ("specify_res", "use_res", "useres", "use_resolution",
                       "douseres")
HFOUT_CHANNEL_PARMS = {
    "layer": ("{}_channel", "{}channel", "{}_layer"),
    "range": ("{}_out_range", "{}_outrange", "{}_range_mode"),
    "from": ("{}_from_range", "{}_fromrange"),
    "to": ("{}_to_range", "{}_torange"),
}


def houdini_version_string():
    try:
        import hou
        return hou.applicationVersionString()
    except Exception:  # outside Houdini
        return "unknown"


def volume_resolution(prim):
    """``(x, y, z)`` voxel counts as ints (19.5 returns a hou.Vector3 of floats)."""
    return tuple(int(round(float(value))) for value in prim.resolution())


def _distance(a, b):
    return sum((float(b[i]) - float(a[i])) ** 2 for i in range(3)) ** 0.5


def volume_voxel_size(prim):
    """``(x, y)`` voxel size in world units along the volume's first two axes.

    Uses voxelSize() where it exists (Houdini 20+), else the distance between
    neighbouring voxel centres (indexToPos, available in 19.5 too), else the
    bounding box (a HeightField spans (res - 1) voxels between voxel centres).
    """
    voxel_size = getattr(prim, "voxelSize", None)
    if voxel_size is not None:
        try:
            size = voxel_size()
            return float(size[0]), float(size[1])
        except Exception:
            pass
    res = volume_resolution(prim)
    try:
        origin = prim.indexToPos((0, 0, 0))
        size_x = _distance(origin, prim.indexToPos((1, 0, 0))) if res[0] > 1 else 0.0
        size_y = _distance(origin, prim.indexToPos((0, 1, 0))) if res[1] > 1 else 0.0
        if size_x > 0 or size_y > 0:
            return (size_x or size_y), (size_y or size_x)
    except Exception:
        pass
    extent = prim.boundingBox().sizevec()
    horizontal = sorted((float(extent[0]), float(extent[1]), float(extent[2])))[1:]
    return (horizontal[1] / max(res[0] - 1, 1), horizontal[0] / max(res[1] - 1, 1))


def _find_parm(node, candidates, tuple_parm=False):
    lookup = node.parmTuple if tuple_parm else node.parm
    for name in candidates:
        parm = lookup(name)
        if parm is not None:
            return parm
    return None


def _missing_parm_error(node, what, candidates):
    return RuntimeError(
        "{} has no {} parameter (tried {}) in Houdini {}. Run "
        "tools/houdini_compat_check.py and report its output.".format(
            node.type().name(), what, ", ".join(candidates), houdini_version_string()))


def heightfield_footprint(prim):
    """Where a HeightField lies in the world: {"center": [x, z], "size": [x, z]},
    the size edge to edge (the voxel centers span one voxel less). Gaea's result
    is a square image stretched over exactly this area, so the import puts it
    back here; a terrain off the origin or not square then lines up again."""
    box = prim.boundingBox()
    voxel = volume_voxel_size(prim)
    center, size = box.center(), box.sizevec()
    # The bounding box is flat in Y; X and Z each gain one voxel (along X the
    # voxel size is voxel[0] or voxel[1], equal for HeightFields).
    step = float(max(voxel[0], voxel[1]))
    return {"center": [float(center[0]), float(center[2])],
            "size": [float(size[0]) + step, float(size[2]) + step]}


# Hidden parameters of the bridge HDAs holding the footprint (see import).
FOOTPRINT_PARMS = ("_fp_cx", "_fp_cz", "_fp_sx", "_fp_sz")


def footprint_from_manifest(manifest):
    """(center x, center z, size x, size z) recorded by the export; older
    manifests: centered square of the Houdini width (what imports assumed)."""
    footprint = (manifest or {}).get("footprint") or {}
    try:
        (cx, cz), (sx, sz) = footprint["center"], footprint["size"]
        return float(cx), float(cz), float(sx), float(sz)
    except (KeyError, TypeError, ValueError):
        width = float((manifest or {}).get("houdini_width") or 0.0)
        return 0.0, 0.0, width, width


def heightfield_info(source_node):
    """Measure the source's ``height`` layer.

    Returns ``{"min", "max", "width", "resolution"}``: height range, the size of the
    largest horizontal axis in Houdini units, and the voxel resolution ``(x, y)``.
    """
    geometry = source_node.geometry()
    if geometry is None:
        raise RuntimeError("{} has no geometry".format(source_node.path()))
    has_name = geometry.findPrimAttrib("name") is not None
    for prim in geometry.prims():
        if has_name and prim.attribValue("name") == "height":
            res = volume_resolution(prim)
            res_x, res_y = res[0], res[1]
            voxel = volume_voxel_size(prim)
            width = max(res_x * voxel[0], res_y * voxel[1])
            digest = hashlib.sha1(prim.allVoxelsAsString())
            digest.update(repr((res, tuple(round(v, 6) for v in voxel)))
                          .encode("utf-8"))
            return {
                "min": float(prim.volumeMin()),
                "max": float(prim.volumeMax()),
                "width": float(width),
                "resolution": (int(res_x), int(res_y)),
                "content_hash": digest.hexdigest(),
                "footprint": heightfield_footprint(prim),
            }
    raise RuntimeError(
        "{} has no 'height' layer. Connect a HeightField.".format(source_node.path())
    )


# --------------------------------------------------------------------------- #
# Input EXRs for Gaea: one channel, written once
# --------------------------------------------------------------------------- #

# heightfield_output writes three identical channels in "rgb"; "single" writes one
# (2.5x faster at 4K) but names it "A.A", which Gaea's File node ignores (a flat
# terrain). So the single file gets its channel renamed to "R" with Houdini's own
# oiiotool, after which Gaea's result is byte-identical to the RGB input's. When
# "single" or hoiiotool is missing, the RGB export is used as before.
HEIGHT_EXR_TYPE = "fp32"   # heights stay full float: half would terrace tall relief
MASK_EXR_TYPE = "fp16"     # a 0..1 mask: half float, ~5x smaller file
OIIOTOOL_NAMES = ("hoiiotool.exe", "hoiiotool", "oiiotool.exe", "oiiotool")
# Part of the reuse key of written inputs: a new layout rewrites them once.
EXPORT_LAYOUT = "single-R/1"
_VERIFIED_EXPORTS = set()   # (format, type) checked by reading back this session


def oiiotool_path():
    """Houdini's oiiotool ($HFS/bin/hoiiotool), or None."""
    try:
        import hou
        folder = hou.text.expandString("$HFS/bin")
    except Exception:  # outside Houdini
        return None
    for name in OIIOTOOL_NAMES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None


def _rename_channel_to_r(tool, source, target):
    """Rewrite single-channel ``source`` as ``target`` with the channel named R.
    True on success (``target`` exists, non-empty)."""
    kwargs = {"capture_output": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run([tool, source, "--chnames", "R", "--compression", "zip",
                                 "-o", target], **kwargs)
    except OSError:
        return False
    return result.returncode == 0 and os.path.isfile(target) and \
        os.path.getsize(target) > 0


def input_keys(height_hash, encoding, image_size, mask_hash, extra_hashes=None):
    """What each input EXR is written from: same key = same file, so an export
    whose height (or a mask) didn't change skips writing it again.
    ``extra_hashes``: {extra mask name: hash} (Thermal2's sediment_removal)."""
    def key(*parts):
        return hashlib.sha1(_normalise_dict({"parts": list(parts)}).encode(
            "utf-8")).hexdigest()
    size = [int(image_size[0]), int(image_size[1])]
    keys = {"height": key(EXPORT_LAYOUT, HEIGHT_EXR_TYPE, height_hash, encoding, size),
            "mask": key(EXPORT_LAYOUT, MASK_EXR_TYPE, mask_hash, size)}
    for name, value in (extra_hashes or {}).items():
        keys[name] = key(EXPORT_LAYOUT, MASK_EXR_TYPE, value, size)
    return keys


def reusable_inputs(manifest, keys, paths):
    """Names in ``keys`` ("height", "mask") whose file from the last export can
    be kept: the manifest recorded the same key and the file is still there."""
    recorded = (manifest or {}).get("input_keys") or {}
    return {name for name, value in keys.items()
            if recorded.get(name) == value and os.path.isfile(paths[name])
            and os.path.getsize(paths[name]) > 0}


def _configure_height_channels(export_node, encoding, layer="height", single=False):
    """Write ``layer`` as grayscale RGB (or one channel with ``single``), encoded
    for Gaea's world scale. Returns the format set ("rgb" or "single").

    heightfield_output leaves the channel layers empty by default and fills them with
    a constant 1.0 (a flat terrain in Gaea), so the layer is set explicitly. Heights
    are remapped from ``offset..offset+span`` to 0..1 (see ``height_encoding``).
    "single" takes the red channel's settings.
    """
    format_parm = _find_parm(export_node, HFOUT_FORMAT_PARMS)
    if format_parm is None:
        raise _missing_parm_error(export_node, "image Format", HFOUT_FORMAT_PARMS)
    chosen = "single" if single and "single" in format_parm.parmTemplate().menuItems() \
        else "rgb"
    format_parm.set(chosen)
    low = encoding["offset"]
    high = encoding["offset"] + encoding["span"]
    for channel in ("red", "green", "blue"):
        parms = {}
        for role, patterns in HFOUT_CHANNEL_PARMS.items():
            names = tuple(pattern.format(channel) for pattern in patterns)
            parm = _find_parm(export_node, names, tuple_parm=role in ("from", "to"))
            if parm is None:
                raise _missing_parm_error(
                    export_node, "{} channel '{}'".format(channel, role), names)
            parms[role] = parm
        fill = export_node.parm("fill_{}_channel".format(channel))
        if fill is not None:
            fill.set(1)
        parms["layer"].set(layer)
        parms["range"].set("manual")
        parms["from"].set((low, high))
        parms["to"].set((0.0, 1.0))
    return chosen


def _set_export_resolution(export_node, image_size):
    """Turn on the resolution override and set it (names differ across versions)."""
    toggle = _find_parm(export_node, HFOUT_USE_RES_PARMS)
    if toggle is None:
        toggle = _find_parm_by_label(export_node, "Use Resolution")
    if toggle is not None:
        toggle.set(1)
    size = _find_parm(export_node, ("resolution", "res"), tuple_parm=True)
    if size is not None and len(size) >= 2:
        size.set((int(image_size[0]), int(image_size[1])))
        return
    x_parm = _find_parm(export_node, ("resolutionx", "resx"))
    y_parm = _find_parm(export_node, ("resolutiony", "resy"))
    if x_parm is None or y_parm is None:
        raise _missing_parm_error(export_node, "Resolution", ("resolution",))
    x_parm.set(int(image_size[0]))
    y_parm.set(int(image_size[1]))


def _verify_export(parent, path, encoding, flat):
    """Read the exported EXR back and check it holds the encoded terrain.

    Guards against version differences that would silently write something else
    (an unassigned channel exports a constant 1.0, i.e. a flat terrain in Gaea).
    """
    reader = _create_node_from_candidates(
        parent, HEIGHTFIELD_FILE_NODE_TYPES, "gaea_bridge_export_check")
    try:
        _set_first_available_parm(reader, FILE_PARM_CANDIDATES, path)
        _set_parm_if_present(reader, "type", "heightfield")
        _set_parm_if_present(reader, "doclampmin", 0)
        _set_parm_if_present(reader, "doclampmax", 0)
        _set_parm_if_present(reader, "heightscale", 1.0)
        reader.cook(force=True)
        low = high = None
        for prim in reader.geometry().prims():
            if prim.attribValue("name") == "height":
                low, high = float(prim.volumeMin()), float(prim.volumeMax())
    finally:
        reader.destroy()
    if low is None:
        raise RuntimeError("Could not read back the exported EXR {}.".format(path))
    expected = encoding["max_value"]
    tolerance = 0.05 * max(expected, 0.01) + 0.002
    if flat:
        return
    # Downsampling smooths peaks, so only require: not constant, within 0..expected,
    # and reaching at least half of the expected peak.
    if (high - low < 1e-6 or low < -tolerance or high > expected + tolerance
            or high < 0.5 * expected):
        raise RuntimeError(
            "The exported EXR doesn't contain the terrain: values {:.4f}..{:.4f}, "
            "expected 0..{:.4f}. HeightField Output behaves differently in Houdini "
            "{}; run tools/houdini_compat_check.py and report its output.".format(
                low, high, expected, houdini_version_string()))


def _export_heightfield(source_node, input_path, encoding, image_size,
                        layer="height", verify=True, data_type="fp32",
                        allow_single=True):
    """Write the source's ``layer`` to ``input_path`` using ``encoding``.

    ``image_size`` is ``(x, y)`` in pixels; heightfield_output resamples the layer
    to it, so the exported terrain keeps its world size at a lower resolution.
    One channel named R (see EXPORT_LAYOUT) when possible, else RGB float.
    ``verify`` reads the file back, once per session for each format and type.
    Returns ``(format, type)`` written.
    """
    parent = source_node.parent()
    os.makedirs(os.path.dirname(input_path), exist_ok=True)
    tool = oiiotool_path() if allow_single else None
    single_path = input_path + ".single.exr"

    export_node = _create_node_from_candidates(
        parent, HEIGHTFIELD_OUTPUT_NODE_TYPES, "gaea_bridge_export"
    )
    try:
        export_node.setInput(0, source_node)
        image_format = _configure_height_channels(export_node, encoding, layer=layer,
                                                  single=tool is not None)
        if image_format == "single":
            type_parm = export_node.parm("output_type")
            if type_parm is not None and data_type in type_parm.parmTemplate().menuItems():
                type_parm.set(data_type)
            else:
                data_type = "fp32"
        else:
            data_type = "fp32"  # the RGB layout as it always was
        _set_export_resolution(export_node, image_size)
        target = single_path if image_format == "single" else input_path
        file_parm_name = None
        for name in OUTPUT_FILE_PARM_CANDIDATES:
            if export_node.parm(name) is not None:
                export_node.parm(name).set(target)
                file_parm_name = name
                break
        if file_parm_name is None:
            label_parm = _find_parm_by_label(export_node, "Filename")
            if label_parm is None:
                label_parm = _find_parm_by_label(export_node, "Output File")
            if label_parm is None:
                raise RuntimeError(
                    "Could not find the output-file parameter on {}".format(
                        export_node.path()
                    )
                )
            label_parm.set(target)

        check_disk_space(target, image_size, data_type)
        _press_first_available(
            export_node,
            OUTPUT_EXECUTE_PARM_CANDIDATES,
            ("Save to Disk", "Render", "Execute"),
        )
        # A failed write (a full disk, a locked file) is not an error of the
        # node, only a warning: without this the export would go on with a
        # truncated file that Gaea reads as a flat terrain.
        failure = write_failure(export_node.warnings() + export_node.errors())
        if failure:
            raise RuntimeError("Houdini could not write {}: {}".format(target, failure))
    finally:
        export_node.destroy()

    if image_format == "single":
        renamed = os.path.isfile(single_path) and _rename_channel_to_r(
            tool, single_path, input_path)
        try:
            os.remove(single_path)
        except OSError:
            pass
        if not renamed:  # oiiotool failed: write the RGB layout instead
            return _export_heightfield(source_node, input_path, encoding, image_size,
                                       layer=layer, verify=verify, allow_single=False)

    if not os.path.isfile(input_path):
        raise RuntimeError("Houdini did not create the input EXR: {}".format(input_path))
    if os.path.getsize(input_path) == 0:
        raise RuntimeError("Houdini created an empty input EXR: {}".format(input_path))
    flat = encoding["max_value"] < 1e-9
    if verify and tool is not None:
        # Every export: the values in the file (0.2 s at 4K with oiiotool).
        problem = check_values(_image_range(tool, input_path), encoding)
        if problem:
            raise RuntimeError("The exported {} is wrong: {}".format(
                os.path.basename(input_path), problem))
    key = (image_format, data_type, houdini_version_string())
    if verify and (tool is None or key not in _VERIFIED_EXPORTS):
        # The layout (which channel, orientation) read back by Houdini itself:
        # once per session, every time without oiiotool.
        _verify_export(parent, input_path, encoding, flat=flat)
        if not flat:  # a flat terrain proves nothing about the layout
            _VERIFIED_EXPORTS.add(key)
    return image_format, data_type


# While an input is written, up to ~4 copies of its uncompressed size are on
# disk at once (HeightField Output's file, OpenImageIO's scanline cache, the
# one-channel copy and the renamed file), plus a margin.
DISK_SPACE_FACTOR = 4
DISK_SPACE_MARGIN = 256 * 1024 * 1024
BYTES_PER_VALUE = {"fp32": 4, "fp16": 2, "i16": 2, "i8": 1}


def check_disk_space(path, image_size, data_type="fp32", free=None):
    """Raise a clear error when ``path``'s drive can't hold the file about to be
    written (see DISK_SPACE_FACTOR). ``free``: bytes free, for tests (default:
    the drive's)."""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    if free is None:
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
    need = int(image_size[0]) * int(image_size[1]) * DISK_SPACE_FACTOR * \
        BYTES_PER_VALUE.get(data_type, 4) + DISK_SPACE_MARGIN
    if free < need:
        raise RuntimeError(
            "Not enough disk space to export to {}: about {} needed, {} free. Free some "
            "space on that drive (Clear Unused frees the folders of bridge nodes no "
            "longer in the scene), or lower Export Resolution.".format(
                folder, format_size(need), format_size(free)))


def write_failure(messages):
    """The messages of a node that tell a file write failed ("" if none)."""
    bad = [str(m).strip() for m in messages
           if any(word in str(m).lower() for word in
                  ("render failed", "failed to", "no space", "could not create",
                   "error writing", "file output failed"))]
    return " ".join(" ".join(bad).split())[:400]


def _image_range(tool, path):
    """(min, max) of an image's first channel with oiiotool, or None."""
    kwargs = {"capture_output": True, "text": True}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run([tool, "--stats", path], **kwargs)
    except OSError:
        return None
    return parse_stats_range(result.stdout) if result.returncode == 0 else None


def parse_stats_range(text):
    """(min, max) of the first channel from ``oiiotool --stats`` output."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        for key in ("Min", "Max"):
            if line.startswith("Stats {}:".format(key)):
                try:
                    values[key] = float(line.split(":", 1)[1].split()[0])
                except (IndexError, ValueError):
                    pass
    if "Min" in values and "Max" in values:
        return values["Min"], values["Max"]
    return None


def check_values(value_range, encoding):
    """Why an exported height file can't be right ("" when it can): unreadable,
    constant though the terrain isn't flat, or outside the encoded 0..peak."""
    if value_range is None:
        return "it can't be read (truncated? check the free disk space)"
    low, high = value_range
    expected = float(encoding["max_value"])
    if expected < 1e-9:
        return ""  # a flat terrain is a constant
    tolerance = 0.05 * max(expected, 0.01) + 0.002
    if high - low < 1e-6:
        return ("all values are {:.4f} though the terrain isn't flat (a failed write; "
                "check the free disk space)".format(low))
    if low < -tolerance or high > expected + tolerance or high < 0.5 * expected:
        return "values {:.4f}..{:.4f}, expected 0..{:.4f}".format(low, high, expected)
    return ""


def _volume_ranges(geometry):
    """``({name: (min, max)}, {name: prim number})`` of the volumes in ``geometry``
    (unnamed volumes get "volume<N>")."""
    import hou

    ranges, numbers = {}, {}
    has_name = geometry.findPrimAttrib("name") is not None
    for index, prim in enumerate(geometry.prims()):
        if prim.type() != hou.primType.Volume:
            continue
        name = prim.attribValue("name") if has_name else ""
        name = name or "volume{}".format(index)
        if name not in ranges:
            ranges[name] = (float(prim.volumeMin()), float(prim.volumeMax()))
            numbers[name] = prim.number()
    return ranges, numbers


class MaskNetwork:
    """Temporary nodes that put the mask input onto the terrain's grid as "mask".

    Any mask works: a HeightField (its ``mask`` layer, or ``height`` for a
    procedural noise HeightField), any other volume, or plain geometry (polygons,
    curves...) turned into a mask with HeightField Mask by Object. Its resolution,
    size and position don't matter; outside its area the mask is 0. Without a mask
    input the mask is 1 everywhere (Gaea erodes the whole terrain).

    Use as a context manager: the nodes are deleted on exit.
    """

    def __init__(self, source_node, mask_node, preferred_layer="auto"):
        self.source = source_node
        self.mask_input = mask_node
        self.preferred = preferred_layer
        self.nodes = []
        self.output = None
        self.info = {}

    def _create(self, type_names, name, inputs):
        if isinstance(type_names, str):
            type_names = (type_names,)
        node = _create_node_from_candidates(self.source.parent(), type_names, name)
        self.nodes.append(node)
        for index, src in enumerate(inputs):
            node.setInput(index, src)
        return node

    def _wrangle(self, name, source, snippet):
        node = self._create("volumewrangle", name, (source,))
        _set_first_available_parm(node, ("snippet",), snippet)
        return node

    def build(self):
        mask = self.mask_input
        geometry = mask.geometry() if mask is not None else None
        if mask is None or geometry is None or not geometry.prims():
            self.output = self._wrangle("gaea_bridge_mask_full", self.source,
                                        "f@mask = 1;\n")
            self.info = {"source": "none (all white)"}
            return self
        ranges, numbers = _volume_ranges(geometry)
        if ranges:
            layer, low, high = choose_mask_layer(ranges, self.preferred)
            # 1. In the mask input: the chosen volume becomes "mask" (any other
            #    "mask" is dropped), mapped to 0..1. Its border is set to constant
            #    0: HeightField height layers use "streak", which would smear the
            #    edge values over the whole terrain outside the mask's area.
            rename = self._create("attribwrangle", "gaea_bridge_mask_pick", (mask,))
            _set_first_available_parm(rename, ("class",), "primitive")
            _set_first_available_parm(rename, ("snippet",), (
                "if (@primnum == {0}) {{\n"
                "    s@name = \"mask\";\n"
                "    setprimintrinsic(0, \"volumebordertype\", @primnum, \"constant\");\n"
                "    setprimintrinsic(0, \"volumebordervalue\", @primnum, 0.0);\n"
                "}}\n"
                "else if (s@name == \"mask\") removeprim(0, @primnum, 1);\n"
            ).format(numbers[layer]))
            remap = self._wrangle(
                "gaea_bridge_mask_remap", rename,
                "f@mask = clamp(fit(f@mask, {!r}, {!r}, 0, 1), 0, 1);\n".format(
                    float(low), float(high)))
            # 2. On the terrain: start from an empty mask and replace it with the
            #    mask input where they overlap; outside its area the mask stays 0.
            base = self._wrangle("gaea_bridge_mask_clear", self.source,
                                 "f@mask = 0;\n")
            self.output = self._create("heightfield_layer",
                                       "gaea_bridge_mask_resample", (base, remap))
            _set_first_available_parm(self.output, ("layer",), "mask")
            _set_parm_if_present(self.output, "mode", "replace")
            self.info = {"source": "layer", "layer": layer, "range": [low, high]}
        else:
            # Plain geometry: mask where it is, seen from above.
            self.output = self._create("heightfield_maskbyobject",
                                       "gaea_bridge_mask_object", (self.source, mask))
            self.info = {"source": "geometry (Mask by Object)"}
        self.output.cook(force=True)
        errors = self.output.errors()
        if errors:
            raise RuntimeError("Could not build the mask: " + " ".join(errors))
        return self

    def mask_prim(self):
        for prim in self.output.geometry().prims():
            if prim.attribValue("name") == "mask":
                return prim
        raise RuntimeError("The mask network produced no 'mask' layer.")

    def content_hash(self):
        prim = self.mask_prim()
        digest = hashlib.sha1(prim.allVoxelsAsString())
        digest.update(_normalise_dict(self.info).encode("utf-8"))
        return digest.hexdigest()

    def coverage(self):
        """Mean mask value (0..1): how much of the terrain is masked in."""
        prim = self.mask_prim()
        try:
            import numpy
            values = numpy.frombuffer(prim.allVoxelsAsString(), dtype=numpy.float32)
            return float(values.mean()) if values.size else 0.0
        except ImportError:  # Houdini ships numpy; plain Python as a fallback
            values = prim.allVoxels()
            return sum(values) / float(len(values) or 1)

    def __enter__(self):
        return self.build()

    def __exit__(self, *exc):
        for node in reversed(self.nodes):
            try:
                node.destroy()
            except Exception:
                pass
        return False


def _get_or_create_node(parent, type_names, node_name):
    node = parent.node(node_name)
    if node is not None:
        if node.type().name() not in type_names:
            raise RuntimeError(
                "Cannot reuse {}: expected a {} node".format(node.path(), type_names[0])
            )
        return node
    return _create_node_from_candidates(parent, type_names, node_name)


def _set_parm_if_present(node, name, value):
    parm = node.parm(name)
    if parm is not None:
        parm.set(value)


def _configure_import_node(node, layer_name, path, width):
    """Load ``path`` as the height (first layer) or as a mask layer named after it."""
    _set_first_available_parm(node, FILE_PARM_CANDIDATES, path)
    is_height = layer_name == "height"
    _set_parm_if_present(node, "type", "heightfield" if is_height else "mask")
    _set_parm_if_present(node, "layer", layer_name)
    # Defaults are "add" + clamp at 0: both would distort the imported values.
    _set_parm_if_present(node, "layermode", "replace")
    _set_parm_if_present(node, "doclampmin", 0)
    _set_parm_if_present(node, "doclampmax", 0)
    _set_parm_if_present(node, "heightscale", 1.0)
    if width:
        _set_parm_if_present(node, "sizemethod", "size")
        _set_parm_if_present(node, "size", float(width))


def _layer_peaks(node, layer_names):
    """``{layer: max value}`` of the named volume layers in ``node``'s geometry."""
    peaks = {}
    for prim in node.geometry().prims():
        name = prim.attribValue("name")
        if name in layer_names:
            peaks[name] = float(prim.volumeMax())
    return peaks


def _import_maps(parent, config, encoding=None, width=None):
    """Import each available output map; chain them so one node holds all layers.

    The height layer comes first (it creates the HeightField at ``width``), the
    rest are added as mask layers. A Volume Wrangle at the end converts heights
    back to Houdini units (``encoding``), normalizes the masks to 0..1 and copies
    ``config.mask_layer`` into ``mask``.

    Returns ``(final_node, imported_layers, skipped_layers, mask_peaks)``.
    """
    imported = {}
    skipped = []
    previous = None
    layers = sorted(config.output_maps, key=lambda name: name != "height")
    for layer_name in layers:
        path = find_output_file(config, layer_name)
        if path is None:
            skipped.append(layer_name)
            continue

        node = _get_or_create_node(
            parent, HEIGHTFIELD_FILE_NODE_TYPES, "gaea_import_{}".format(layer_name)
        )
        _configure_import_node(node, layer_name, path, width)
        node.setInput(0, previous)
        imported[layer_name] = node
        previous = node

    if not imported:
        raise RuntimeError(
            "No Gaea output maps were found in {}. Build the project in Gaea "
            "(F8) first, then import.".format(config.output_dir)
        )
    mask_names = [name for name in imported if name != "height"]
    mask_peaks = _layer_peaks(previous, mask_names)
    mask_layer = config.mask_layer if config.mask_layer in imported else ""

    # Replaced by gaea_import_postprocess; drop it so it doesn't linger unwired.
    legacy = parent.node("gaea_import_height_rescale")
    if legacy is not None:
        legacy.destroy()
    post = _get_or_create_node(parent, ("volumewrangle",), "gaea_import_postprocess")
    post.parm("snippet").set(import_postprocess_snippet(
        encoding if "height" in imported else None, mask_peaks, mask_layer
    ))
    post.setInput(0, previous)
    post.cook(force=True)
    post.setDisplayFlag(True)
    post.setRenderFlag(True)
    return post, imported, skipped, mask_peaks


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def _require_node(source_node):
    if source_node is None:
        raise ValueError("A source HeightField SOP node is required")
    if not hasattr(source_node, "parent"):
        raise TypeError("source_node must be a Houdini hou.Node")


def _stored_input_ok(config, encoding):
    """False when the input EXR from the last export is missing or doesn't hold
    the terrain (see check_values). Without oiiotool it is trusted."""
    if not os.path.isfile(config.input_path):
        return False
    tool = oiiotool_path()
    if tool is None:
        return True
    return check_values(_image_range(tool, config.input_path), encoding) == ""


def export_for_gaea(source_node, config=None, use_cache=True, mask_node=None,
                    extra_mask_nodes=None):
    """Write the HeightField and the mask to the input EXRs and record a manifest.

    ``mask_node`` is the node's mask input (None = all white);
    ``extra_mask_nodes`` ({name: node or None}) the node kind's extra mask
    inputs (see EXTRA_MASK_INPUTS; missing or None = all white). Returns a dict
    with keys: ``input``, ``signature``, ``cache_hit``, ``message``. When
    ``use_cache`` is true and nothing relevant changed since the last build, the
    manifest already matches and ``cache_hit`` is True (no Gaea rebuild needed).
    """
    import contextlib

    _require_node(source_node)
    config = config or BridgeConfig.load()
    os.makedirs(config.bridge_dir, exist_ok=True)
    os.makedirs(config.output_dir, exist_ok=True)
    extra_mask_nodes = extra_mask_nodes or {}
    with contextlib.ExitStack() as stack:
        mask = stack.enter_context(
            MaskNetwork(source_node, mask_node, config.mask_input_layer))
        extras = {name: stack.enter_context(
                      MaskNetwork(source_node, extra_mask_nodes.get(name), "auto"))
                  for name in config.extra_mask_paths}
        return _export_with_mask(source_node, config, use_cache, mask, extras)


def _export_with_mask(source_node, config, use_cache, mask, extras=None):
    extras = extras or {}
    extra_paths = config.extra_mask_paths
    info = heightfield_info(source_node)
    gaea_width, gaea_height, gaea_source = gaea_world_size(config)
    encoding = height_encoding(
        info["min"], info["max"], info["width"], gaea_width, gaea_height
    )
    image_size = downsampled_resolution(
        info["resolution"][0], info["resolution"][1], config.downsample
    )
    # Heights + how they're encoded for Gaea + how Gaea will build them.
    mask_hash = mask.content_hash()
    extra_hashes = {name: extras[name].content_hash() for name in extra_paths}
    content_hash = hashlib.sha1((
        info["content_hash"] + _normalise_dict(encoding)
        + _normalise_dict(build_settings(config)) + mask_hash
        + "".join(extra_hashes[name] for name in sorted(extra_hashes))
    ).encode("utf-8")).hexdigest()
    signature = compute_signature(
        config.input_path, config.downsample, config.output_maps, content_hash
    )

    # The input on disk must really hold the terrain before the cache or the
    # reuse below trusts it: an earlier export may have been cut short (a full
    # disk) and left a flat file behind. 0.2 s at 4K with oiiotool.
    stored_input_ok = _stored_input_ok(config, encoding)

    if use_cache and stored_input_ok and os.path.isfile(config.mask_input_path) and all(
            os.path.isfile(path) for path in extra_paths.values()) and \
            is_cache_valid(config, content_hash):
        return {
            "input": config.input_path,
            "signature": signature,
            "cache_hit": True,
            "encoding": encoding,
            "message": "Cache valid: input and settings are unchanged and Gaea "
            "outputs already exist. No rebuild needed.",
        }

    # Only Gaea settings changed (the usual case while tuning a node): the input
    # EXRs on disk already hold these heights and this mask, so they are kept.
    previous = read_manifest(config) or {}
    keys = input_keys(info["content_hash"], encoding, image_size, mask_hash,
                      extra_hashes)
    reuse = reusable_inputs(previous, keys, dict(
        extra_paths, height=config.input_path, mask=config.mask_input_path))
    if not stored_input_ok:
        reuse.discard("height")
    if "height" not in reuse:
        _export_heightfield(source_node, config.input_path, encoding, image_size,
                            data_type=HEIGHT_EXR_TYPE)
    previous_mask = previous.get("mask") or {}
    if "mask" in reuse and "coverage" in previous_mask:
        coverage = float(previous_mask["coverage"])
    else:
        coverage = mask.coverage()
    if "mask" not in reuse:
        _export_heightfield(mask.output, config.mask_input_path,
                            {"offset": 0.0, "span": 1.0, "max_value": 1.0}, image_size,
                            layer="mask", verify=False, data_type=MASK_EXR_TYPE)
    extra_info = {}
    for name, path in extra_paths.items():
        if name not in reuse:
            _export_heightfield(extras[name].output, path,
                                {"offset": 0.0, "span": 1.0, "max_value": 1.0},
                                image_size, layer="mask", verify=False,
                                data_type=MASK_EXR_TYPE)
        extra_info[name] = dict(extras[name].info, file=os.path.basename(path))
    mask_info = dict(mask.info, file=config.mask_input_name, coverage=coverage)
    guide_notes = (texture_guide_notes(mask.mask_input is not None, mask_info, coverage)
                   if config.erosion_kind in DETACH_UNWIRED_MASK else [])
    write_manifest(config, signature, extra={
        "texture_guide": guide_notes,
        "input_keys": keys,
        "mask": mask_info,
        "extra_masks": extra_info,
        "footprint": info["footprint"],
        "height_range": [info["min"], info["max"]],
        "houdini_width": info["width"],
        "houdini_resolution": list(info["resolution"]),
        "image_size": list(image_size),
        "gaea_world": {"width": gaea_width, "height": gaea_height,
                       "source": gaea_source},
        "height_encoding": encoding,
    })

    notes = []
    if reuse:
        notes.append("Unchanged, not rewritten: {}.".format(" and ".join(
            "input" if name == "height" else name.replace("_", " ")
            for name in sorted(reuse))))
    if config.erosion_kind in DETACH_UNWIRED_MASK:
        notes += guide_notes
    else:
        notes.append("Mask: {} ({:.0%} of the terrain).".format(
            mask_info.get("layer") and "layer '{}'".format(mask_info["layer"])
            or mask_info["source"], coverage))
    if mask.mask_input is not None and coverage < 1e-4 and \
            config.erosion_kind not in DETACH_UNWIRED_MASK:
        notes.append("WARNING: the mask is empty here; Gaea won't change anything. "
                     "Check that it overlaps the terrain.")
    if info["max"] - info["min"] < 1e-6:
        notes.append("WARNING: source terrain is flat.")
    if encoding["max_value"] > 1.0:
        notes.append(
            "WARNING: relief is taller than Gaea's Height allows (peak = {:.2f}). "
            "Raise Height in Gaea's Terrain Definition to at least {:.0f} m, or "
            "enable 'Allow Unclamped' on the File node.".format(
                encoding["max_value"], gaea_height * encoding["max_value"]
            )
        )
    return {
        "input": config.input_path,
        "signature": signature,
        "cache_hit": False,
        "encoding": encoding,
        "message": "Exported {} ({}x{} px, {} of {}x{}). Houdini {:.0f} units wide, "
        "relief {:.1f} -> Gaea {:.0f} x {:.0f} m ({}): peak at {:.3f}. Build in Gaea "
        "(F8), then import.{}".format(
            config.input_path, image_size[0], image_size[1],
            downsample_label(config.downsample), info["resolution"][0],
            info["resolution"][1], info["width"],
            info["max"] - info["min"], gaea_width, gaea_height, gaea_source,
            encoding["max_value"], "  " + " ".join(notes) if notes else "",
        ),
    }


def import_gaea_outputs(source_node, config=None):
    """Import the Gaea output EXRs as named layers after a manual GUI build.

    Heights are converted back to Houdini units with the encoding the last export
    recorded in the manifest, so the terrain returns at its original scale.
    """
    _require_node(source_node)
    config = config or BridgeConfig.load()
    manifest = read_manifest(config) or {}
    encoding = manifest.get("height_encoding")
    width = manifest.get("houdini_width")
    merged, imported, skipped, mask_peaks = _import_maps(
        source_node.parent(), config, encoding=encoding, width=width
    )
    return {
        "node": merged,
        "imported": imported,
        "skipped": skipped,
        "mask_peaks": mask_peaks,
        "message": import_message(
            list(imported), skipped, mask_peaks, config.mask_layer, bool(encoding)
        ),
    }


def import_message(imported, skipped, mask_peaks, mask_layer, has_encoding):
    """Status line for an import."""
    parts = ["Imported layers: {}.".format(", ".join(imported) or "none")]
    if mask_peaks:
        parts.append("Gaea mask peaks: {}.".format(", ".join(
            "{} {:.3g}".format(name, peak) for name, peak in sorted(mask_peaks.items())
        )))
    if mask_layer in imported:
        parts.append("Mask output = {}.".format(mask_layer))
    if skipped:
        parts.append("Not found: {}.".format(", ".join(skipped)))
    if "height" in imported and not has_encoding:
        parts.append("WARNING: no height encoding in the manifest (export again); "
                     "heights left in Gaea's 0..1 range.")
    return "  ".join(parts)


def open_in_gaea(config=None):
    """Optionally launch the installed Gaea GUI with the configured project.

    This only starts the normal Gaea application; it does not pass any build or
    licensing flags. Returns the launched path, or raises if not configured.
    """
    config = config or BridgeConfig.load()
    if not config.gaea_exe or not os.path.isfile(config.gaea_exe):
        raise RuntimeError(
            "gaea_exe is not configured or does not exist: {!r}. Set it in "
            "{} or the HDA's Gaea Exe parameter.".format(config.gaea_exe, CONFIG_NAME)
        )
    args = [config.gaea_exe]
    if config.gaea_project and os.path.isfile(config.gaea_project):
        args.append(config.gaea_project)
    subprocess.Popen(args)  # fire-and-forget; user drives the GUI
    return args


# --------------------------------------------------------------------------- #
# Shared paths and project auto-detection (pure logic)
# --------------------------------------------------------------------------- #

# Paths that are the same for every bridge node of a user: set on one node, they
# are saved to the user settings and used by every node whose own field is empty.
SHARED_PATH_KEYS = ("gaea_exe", "gaea_swarm")
USER_SETTINGS_NAME = "gh_bridge_user_settings.json"


def user_settings_path():
    """The per-user settings file: in Houdini's user preferences folder when
    there is one, else in the home folder."""
    pref = os.environ.get("HOUDINI_USER_PREF_DIR", "")
    try:
        import hou
        pref = hou.text.expandString("$HOUDINI_USER_PREF_DIR") or pref
    except ImportError:
        pass
    if pref and os.path.isdir(pref):
        return os.path.join(pref, USER_SETTINGS_NAME)
    return os.path.join(os.path.expanduser("~"), USER_SETTINGS_NAME)


def load_shared_paths(path=None):
    """{key: path} of the shared paths saved for this user (missing file = {})."""
    try:
        with open(path or user_settings_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except (OSError, ValueError):
        return {}
    return {key: str(data[key]) for key in SHARED_PATH_KEYS if data.get(key)}


def save_shared_paths(values, path=None):
    """Save the non-empty shared paths in ``values`` for every bridge node; empty
    ones leave the saved value alone. Returns what is saved now."""
    path = path or user_settings_path()
    data = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
    except (OSError, ValueError):
        pass
    for key in SHARED_PATH_KEYS:
        value = str(values.get(key) or "").strip()
        if value:
            data[key] = value
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    return {key: data[key] for key in SHARED_PATH_KEYS if data.get(key)}


def apply_shared_paths(config, shared=None):
    """Fill the config's empty shared paths from the saved ones. Returns the keys
    that were filled."""
    shared = load_shared_paths() if shared is None else shared
    filled = []
    for key in SHARED_PATH_KEYS:
        if not getattr(config, key) and shared.get(key):
            setattr(config, key, shared[key])
            filled.append(key)
    return filled


def project_name_for_kind(kind):
    """The project file name a bridge node looks for first: erosion2.terrain for
    Erosion2, erosion.terrain for Erosion."""
    return kind.lower() + ".terrain"


def find_project_for_kind(folder, kind):
    """The Gaea project for an erosion node ``kind`` in ``folder`` and its
    subfolders: a file named <kind>.terrain, else the first (sorted) .terrain
    holding a node of that kind. The bridge's own build copy is skipped. None
    when there is none."""
    if not folder or not os.path.isdir(folder):
        return None
    wanted = project_name_for_kind(kind).casefold()
    skip = TEMPLATE_BUILD_NAME.casefold()
    candidates = []
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            lower = name.casefold()
            if lower.endswith(".terrain") and lower != skip:
                candidates.append(os.path.join(root, name))
    for path in candidates:
        if os.path.basename(path).casefold() == wanted:
            return path
    for path in candidates:
        try:
            if _collect_nodes(_load_project(path), kind, []):
                return path
        except (OSError, ValueError):
            continue
    return None


def project_search_folders():
    """Where a bridge node looks for its project (each with subfolders): the
    saved scene's folder, then the folder of this module."""
    folders = []
    try:
        import hou
        hip = hou.text.expandString("$HIP")
        if hip and os.path.isdir(hip):
            folders.append(os.path.normpath(hip))
    except ImportError:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in folders:
        folders.append(here)
    return folders


def resolve_project(config, folders=None):
    """Fill an empty ``config.gaea_project`` with the project found for its
    erosion kind in ``folders`` (default: project_search_folders()). Returns
    ``(how, where)``: ("set", path), ("auto", path) or ("none", folders)."""
    if config.gaea_project:
        return "set", config.gaea_project
    folders = project_search_folders() if folders is None else list(folders)
    for folder in folders:
        found = find_project_for_kind(folder, config.erosion_kind)
        if found:
            config.gaea_project = found
            return "auto", found
    return "none", folders


# --------------------------------------------------------------------------- #
# HDA integration
# --------------------------------------------------------------------------- #

def overrides_from_node(node):
    """Translate the HDA's parameters into a ``BridgeConfig.load`` overrides dict.

    Lives here (not in the HDA's PythonModule) so button callbacks only depend on
    this module: fixing the logic never requires rebuilding the HDA. Works with any
    object exposing ``parm(name)``, so it is unit-testable without Houdini.
    """

    def _eval(name, default, as_string=False):
        parm = node.parm(name)
        if parm is None:
            return default
        return parm.evalAsString() if as_string else parm.eval()

    downsample = _eval("downsample", "", as_string=True)
    mask_layer = _eval("mask_layer", None, as_string=True)
    if mask_layer == "none":
        mask_layer = ""
    kind = node_erosion_kind(node)
    return {
        "bridge_dir": _eval("bridge_dir", None, as_string=True) or None,
        "downsample": int(downsample) if downsample else None,
        # Color bridges import their color map instead of height + masks.
        "output_maps": output_maps_for_kind(kind) if kind in KIND_OUTPUT_MAPS else None,
        "gaea_project": _eval("gaea_project", None, as_string=True) or None,
        "gaea_exe": _eval("gaea_exe", None, as_string=True) or None,
        "gaea_width": _eval("gaea_width", None),
        "gaea_height": _eval("gaea_height", None),
        "mask_layer": mask_layer,
        "mask_input_layer": _eval("mask_input_layer", None, as_string=True) or None,
        "gaea_swarm": _eval("gaea_swarm", None, as_string=True) or None,
        "build_resolution": _int_or_none(_eval("build_resolution", None, as_string=True)),
        "ignore_cache": _bool_or_none(_eval("ignore_cache", None)),
        "show_console": _bool_or_none(_eval("show_console", None)),
        "use_template": _bool_or_none(_eval("use_template", None)),
        "erosion_node": _eval("erosion_node", None, as_string=True),
        "erosion_kind": kind,
        "erosion_params": _erosion_params_from_node(node) or None,
        "build_tint": _bool_or_none(_eval("build_tint", None)),
    }


EROSION_PARM_PREFIX = "ero_"


def node_erosion_kind(node):
    """The Gaea erosion node a bridge HDA drives ("Erosion2" or "Erosion"), from
    its hidden erosion_kind parameter; older HDAs without it are Erosion2.
    Nodes saved as SuperColor bridges are the Colorize bridge now (same HDA)."""
    parm = node.parm("erosion_kind")
    kind = parm.evalAsString() if parm is not None else ""
    kind = LEGACY_KINDS.get(kind, kind)
    return kind if kind in EROSION_SPECS else "Erosion2"


# Kinds an HDA of an earlier version may still name: kind -> today's kind.
LEGACY_KINDS = {"SuperColor": "Colorize"}


def _erosion_params_from_node(node):
    """{Gaea property: value} from the node's ero_* parameters (missing ones are
    skipped)."""
    values = {}
    for name, kind in erosion_types(node_erosion_kind(node)).items():
        if kind in ("float2", "color"):
            parm = node.parmTuple(EROSION_PARM_PREFIX + name)
        else:
            parm = node.parm(EROSION_PARM_PREFIX + name)
        if parm is not None:
            values[name] = _coerce_kind(
                kind, menu_token(parm) if kind == "enum" else parm.eval())
    return values


def menu_token(parm):
    """The token of a menu parameter's current item. Button strips (and int
    menus) hold the item's index; evalAsString may give the index too."""
    value = parm.eval()
    items = parm.menuItems() if hasattr(parm, "menuItems") else ()
    if isinstance(value, int) and not isinstance(value, bool) and items:
        if 0 <= value < len(items):
            return items[value]
    return parm.evalAsString()


def set_menu_token(parm, token):
    """Select ``token`` in a menu parameter (by index for int menus / strips)."""
    items = tuple(parm.menuItems()) if hasattr(parm, "menuItems") else ()
    if items and token in items and isinstance(parm.eval(), int):
        parm.set(items.index(token))
    else:
        parm.set(token)


def read_template_into_node(node, defaults=False):
    """Fill the node's Erosion parameters from its template project (or with Gaea's
    defaults). Returns a status message."""
    erosion_kind = node_erosion_kind(node)
    if defaults:
        values = dict(erosion_defaults(erosion_kind))
        source = "Gaea defaults"
    else:
        config = config_from_node(node)
        if not config.gaea_project or not os.path.isfile(config.gaea_project):
            message = "Set Gaea Project on the Paths tab to read the template."
            _set_status(node, message)
            return message
        values = read_erosion_params(config.gaea_project, config.erosion_node,
                                     erosion_kind)
        source = os.path.basename(config.gaea_project)
    for name, value in values.items():
        if isinstance(value, tuple):
            parm = node.parmTuple(EROSION_PARM_PREFIX + name)
        else:
            parm = node.parm(EROSION_PARM_PREFIX + name)
        if parm is None:
            continue
        if erosion_types(erosion_kind).get(name) == "enum":
            set_menu_token(parm, value)
        else:
            parm.set(int(value) if isinstance(value, bool) else value)
    if node.parm("_ero_loaded") is not None:
        node.parm("_ero_loaded").set(1)
    update_palette_preview(node)
    message = "{} parameters loaded from {}.".format(erosion_kind, source)
    _set_status(node, message)
    return message


PALETTE_PREVIEW_PARM = "palette_preview"
PALETTE_INFO_PARM = "_palette_info"


def _node_palette_state(node):
    """(gradient id, reverse, gaea exe) set on a Colorize bridge node."""
    clut_parm = node.parm(EROSION_PARM_PREFIX + "CLUT")
    reverse_parm = node.parm(EROSION_PARM_PREFIX + "Reverse")
    gradient_id = clut_parm.evalAsString().strip() if clut_parm is not None else ""
    reverse = bool(reverse_parm.eval()) if reverse_parm is not None else False
    config = BridgeConfig.load(overrides=overrides_from_node(node))
    apply_shared_paths(config)
    return gradient_id, reverse, config.gaea_exe


def update_palette_preview(node):
    """Colorize bridge: show the chosen gradient (Palette Id, Reverse) in the
    node's preview ramp, read from Gaea's Resources/Color/Gradients.json next to
    Gaea Exe. Returns the info text (also written to the info field)."""
    import hou

    ramp_parm = node.parm(PALETTE_PREVIEW_PARM)
    if ramp_parm is None:
        return ""
    gradient_id, reverse, gaea_exe = _node_palette_state(node)
    gradients = load_gradients(gaea_exe)
    gradient = find_gradient(gradients, gradient_id) if gradient_id else None
    if gradient is None:
        gray = ((0.3, 0.3, 0.3), (0.3, 0.3, 0.3))
        ramp = hou.Ramp((hou.rampBasis.Linear,) * 2, (0.0, 1.0), gray)
        if not gradients:
            info = "Palette preview needs Gaea Exe (Paths tab): Gradients.json not found."
        elif not gradient_id:
            info = "No palette chosen here: the project's is used (Read from Project " \
                   "or Choose Palette...)."
        else:
            info = "Palette {} is not in Gaea's library.".format(gradient_id)
    else:
        colors = gradient_colors(gradient.strip, reverse=reverse)
        keys = tuple(i / float(len(colors) - 1) for i in range(len(colors)))
        ramp = hou.Ramp((hou.rampBasis.Linear,) * len(colors), keys, tuple(colors))
        info = "Palette {}{}{}".format(gradient.label, " (user)" if gradient.user else "",
                                       " (reversed)" if reverse else "")
    ramp_parm.set(ramp)
    _set_parm_if_present(node, PALETTE_INFO_PARM, info)
    return info


def on_colorize_parm_changed(node):
    """Callback of every Colorize parameter: refresh the palette preview, then
    Auto Build on Change like the erosion values."""
    update_palette_preview(node)
    _sync_palette_picker(node)
    return on_erosion_parm_changed(node)


on_supercolor_parm_changed = on_colorize_parm_changed  # HDAs built before Colorize


# --------------------------------------------------------------------------- #
# Colorize palette picker: a window with every gradient of Gaea's library as a
# thumbnail, filtered like Gaea's list (Qt, lazily imported so the module stays
# importable without a UI)
# --------------------------------------------------------------------------- #

PALETTE_THUMB_SIZE = (150, 20)   # Gaea's list: three wide strips per row
PALETTE_COLUMNS = 3
PALETTE_GAP = 4
_PALETTE_PICKERS = {}   # node session id -> picker window
_PalettePicker = None


def _qt_modules():
    """(QtCore, QtGui, QtWidgets) of the Qt binding shipped with this Houdini."""
    try:
        from PySide2 import QtCore, QtGui, QtWidgets
    except ImportError:
        from PySide6 import QtCore, QtGui, QtWidgets
    return QtCore, QtGui, QtWidgets


def palette_thumbnail(strip, size=PALETTE_THUMB_SIZE):
    """A QPixmap of one gradient strip (CLUT_ENTRY_SIZE sRGB bytes)."""
    QtCore, QtGui, _ = _qt_modules()
    image = QtGui.QImage(strip, CLUT_STRIP_WIDTH, 1, CLUT_STRIP_WIDTH * 3,
                         QtGui.QImage.Format_RGB888)
    scaled = image.scaled(size[0], size[1], QtCore.Qt.IgnoreAspectRatio,
                          QtCore.Qt.SmoothTransformation)
    return QtGui.QPixmap.fromImage(scaled)


def _palette_picker_class():
    """The picker window class, created on first use (needs Qt)."""
    global _PalettePicker
    if _PalettePicker is not None:
        return _PalettePicker
    QtCore, QtGui, QtWidgets = _qt_modules()

    LABEL_ROLE = QtCore.Qt.UserRole + 1

    class ThumbDelegate(QtWidgets.QStyledItemDelegate):
        """Draw a palette like Gaea's list: the strip fills its cell, no text;
        the chosen one framed with its number on it, hover lightly framed."""

        def sizeHint(self, option, index):
            return QtCore.QSize(PALETTE_THUMB_SIZE[0] + PALETTE_GAP,
                                PALETTE_THUMB_SIZE[1] + PALETTE_GAP)

        def paint(self, painter, option, index):
            painter.save()
            rect = option.rect.adjusted(PALETTE_GAP // 2, PALETTE_GAP // 2,
                                        -(PALETTE_GAP // 2), -(PALETTE_GAP // 2))
            icon = index.data(QtCore.Qt.DecorationRole)
            if icon is not None:
                painter.drawPixmap(rect, icon.pixmap(rect.size()))
            selected = bool(option.state & QtWidgets.QStyle.State_Selected)
            hover = bool(option.state & QtWidgets.QStyle.State_MouseOver)
            if selected or hover:
                pen = QtGui.QPen(QtGui.QColor(235, 235, 235) if selected
                                 else QtGui.QColor(140, 140, 140))
                pen.setWidth(2 if selected else 1)
                painter.setPen(pen)
                painter.setBrush(QtCore.Qt.NoBrush)
                painter.drawRect(rect.adjusted(0, 0, -1, -1))
            if selected:
                text = str(index.data(LABEL_ROLE) or "")
                font = painter.font()
                font.setPointSizeF(max(6.0, font.pointSizeF() * 0.8))
                painter.setFont(font)
                width = painter.fontMetrics().horizontalAdvance(text) + 8 \
                    if hasattr(painter.fontMetrics(), "horizontalAdvance") \
                    else painter.fontMetrics().width(text) + 8
                badge = QtCore.QRect(rect.right() - width - 4, rect.top() + 3, width,
                                     rect.height() - 6)
                painter.setPen(QtCore.Qt.NoPen)
                painter.setBrush(QtGui.QColor(20, 20, 20, 215))
                painter.drawRect(badge)
                painter.setPen(QtGui.QColor(235, 235, 235))
                painter.drawText(badge, QtCore.Qt.AlignCenter, text)
            painter.restore()

    class PalettePicker(QtWidgets.QDialog):
        """Thumbnails of Gaea's gradients; a click sets the node's Palette Id
        (and Auto Build runs if on)."""

        def __init__(self, node, parent=None):
            super(PalettePicker, self).__init__(parent)
            self._node_id = node.sessionId()
            self._loaded = None   # (gaea exe, category, text, reverse) listed
            self._updating = False
            self._icons = {}      # (gradient id, reverse) -> QIcon
            self.setWindowTitle("Gaea Palettes: {}".format(node.name()))
            self.setWindowFlags(QtCore.Qt.Tool | QtCore.Qt.WindowCloseButtonHint |
                                QtCore.Qt.WindowMinMaxButtonsHint)
            self.resize(PALETTE_COLUMNS * (PALETTE_THUMB_SIZE[0] + PALETTE_GAP) + 60, 560)

            self.category = QtWidgets.QComboBox()
            self.category.addItem("All", "")
            for name in GRADIENT_CATEGORIES:
                self.category.addItem(
                    "".join(" " + c if c.isupper() and i else c for i, c in enumerate(name)),
                    name)
            self.search = QtWidgets.QLineEdit()
            self.search.setPlaceholderText("Number (016)")
            self.search.setClearButtonEnabled(True)
            self.search.setMaximumWidth(110)
            self.reverse = QtWidgets.QCheckBox("Reverse")
            self.info = QtWidgets.QLabel()
            self.info.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            top = QtWidgets.QHBoxLayout()
            top.addWidget(QtWidgets.QLabel("Filter"))
            top.addWidget(self.category)
            top.addWidget(self.search)
            top.addSpacing(12)
            top.addWidget(self.reverse)
            top.addStretch(1)
            top.addWidget(self.info)

            self.list = QtWidgets.QListWidget()
            self.list.setViewMode(QtWidgets.QListView.IconMode)
            self.list.setResizeMode(QtWidgets.QListView.Adjust)
            self.list.setMovement(QtWidgets.QListView.Static)
            self.list.setWrapping(True)
            self.list.setUniformItemSizes(True)
            self.list.setSpacing(0)
            self.list.setGridSize(QtCore.QSize(PALETTE_THUMB_SIZE[0] + PALETTE_GAP,
                                               PALETTE_THUMB_SIZE[1] + PALETTE_GAP))
            self.list.setIconSize(QtCore.QSize(*PALETTE_THUMB_SIZE))
            self.list.setItemDelegate(ThumbDelegate(self.list))
            self.list.setMouseTracking(True)
            self.list.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
            self.list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
            self.list.setStyleSheet("QListWidget { background: rgb(28, 28, 28); }")

            close = QtWidgets.QPushButton("Close")
            close.clicked.connect(self.close)
            bottom = QtWidgets.QHBoxLayout()
            bottom.addWidget(QtWidgets.QLabel(
                "Click a palette to use it; double-click also closes the window."))
            bottom.addStretch(1)
            bottom.addWidget(close)

            layout = QtWidgets.QVBoxLayout(self)
            layout.addLayout(top)
            layout.addWidget(self.list, 1)
            layout.addLayout(bottom)

            self.category.currentIndexChanged.connect(lambda _: self.refresh())
            self.search.textChanged.connect(lambda _: self.refresh())
            self.reverse.toggled.connect(self._on_reverse)
            self.list.currentItemChanged.connect(self._on_current_item)
            self.list.itemClicked.connect(self._on_item)
            self.list.itemDoubleClicked.connect(lambda item: self.close())
            self.refresh()

        # -- node access -------------------------------------------------- #
        def node(self):
            import hou
            node = hou.nodeBySessionId(self._node_id)
            if node is None:
                self.close()
            return node

        def refresh(self):
            """Mirror the node's Palette Id / Reverse; reload the thumbnails
            when the filter, the library or Reverse changed."""
            node = self.node()
            if node is None:
                return
            gradient_id, reverse, gaea_exe = _node_palette_state(node)
            self._updating = True
            try:
                self.reverse.setChecked(reverse)
                state = (gaea_exe, self.category.currentData(), self.search.text(),
                         reverse)
                if self._loaded != state:
                    self._fill(*state)
                self._select(gradient_id)
            finally:
                self._updating = False

        def _icon(self, gradient, reverse):
            key = (gradient.id, reverse)
            icon = self._icons.get(key)
            if icon is None:
                strip = _reverse_strip(gradient.strip) if reverse else gradient.strip
                icon = self._icons[key] = QtGui.QIcon(palette_thumbnail(strip))
            return icon

        def _fill(self, gaea_exe, category, text, reverse):
            self.list.clear()
            library = load_gradients(gaea_exe)
            shown = filter_gradients(library, category, text)
            for gradient in shown:
                item = QtWidgets.QListWidgetItem(self._icon(gradient, reverse), "")
                item.setData(LABEL_ROLE, gradient.label)
                tip = gradient.label + (" (user)" if gradient.user else "")
                if category:
                    tip += " - {} {:.0%}".format(category, gradient.scores.get(category, 0))
                item.setToolTip(tip)
                item.setData(QtCore.Qt.UserRole, gradient.id)
                self.list.addItem(item)
            self._loaded = (gaea_exe, category, text, reverse)
            if library:
                self.info.setText("{} of {} palettes".format(len(shown), len(library)))
            else:
                self.info.setText("Gradients.json not found: set Gaea Exe (Paths tab)")

        def _select(self, gradient_id):
            wanted = str(gradient_id or "").strip().lower()
            for row in range(self.list.count()):
                item = self.list.item(row)
                if item.data(QtCore.Qt.UserRole) == wanted:
                    self.list.setCurrentItem(item)
                    self.list.scrollToItem(item,
                                           QtWidgets.QAbstractItemView.PositionAtCenter)
                    return
            self.list.setCurrentItem(None)

        # -- picker -> node ----------------------------------------------- #
        def _apply(self, gradient_id=None, reverse=None):
            import hou

            if self._updating:
                return
            node = self.node()
            if node is None:
                return
            changed = False
            with hou.undos.group("Gaea Bridge: choose palette"):
                parm = node.parm(EROSION_PARM_PREFIX + "CLUT")
                if parm is not None and gradient_id is not None and \
                        parm.evalAsString().strip().lower() != gradient_id:
                    parm.set(gradient_id)
                    changed = True
                parm = node.parm(EROSION_PARM_PREFIX + "Reverse")
                if parm is not None and reverse is not None and \
                        bool(parm.eval()) != bool(reverse):
                    parm.set(int(bool(reverse)))
                    changed = True
            if changed:
                on_colorize_parm_changed(node)

        def _on_reverse(self, checked):
            if self._updating:
                return
            self._apply(reverse=checked)
            self.refresh()

        def _on_current_item(self, item, _previous=None):
            self._on_item(item)

        def _on_item(self, item):
            if item is None or self._updating:
                return
            self._apply(gradient_id=item.data(QtCore.Qt.UserRole))

    _PalettePicker = PalettePicker
    return PalettePicker


def choose_palette(node):
    """Button "Choose Palette..." of the Colorize bridge: open (or bring back)
    the palette picker window of this node. Returns the window."""
    key = node.sessionId()
    picker = _PALETTE_PICKERS.get(key)
    if picker is not None:
        try:
            picker.refresh()
            picker.show()
            picker.raise_()
            picker.activateWindow()
            return picker
        except RuntimeError:   # the Qt window was already destroyed
            _PALETTE_PICKERS.pop(key, None)
    parent = None
    try:
        import hou
        parent = hou.qt.mainWindow()
    except Exception:
        parent = None
    picker = _palette_picker_class()(node, parent)
    _PALETTE_PICKERS[key] = picker
    picker.show()
    picker.raise_()
    picker.activateWindow()
    return picker


def _sync_palette_picker(node):
    """Keep an open picker in step with values changed on the node itself."""
    picker = _PALETTE_PICKERS.get(node.sessionId())
    if picker is None:
        return
    try:
        if picker.isVisible() and not picker._updating:
            picker.refresh()
    except RuntimeError:
        _PALETTE_PICKERS.pop(node.sessionId(), None)


def on_template_toggled(node):
    """Turning the template mode on for the first time reads the project values."""
    if node.evalParm("use_template") and not node.evalParm("_ero_loaded"):
        try:
            return read_template_into_node(node)
        except (ValueError, OSError) as error:
            message = "Could not read the template: {}".format(error)
            _set_status(node, message)
            return message
    return None


def refresh_viewport():
    """Redraw the scene viewers. Never runs "glcache -c": the viewport draws
    HeightFields from textures too, and an unchanged terrain isn't uploaded again,
    so it vanishes. New tint maps get new file names instead (tint_display_path)."""
    import hou

    if not hou.isUIAvailable():
        return
    try:
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.SceneViewer:
                for viewport in pane.viewports():
                    viewport.draw()
    except Exception:  # noqa: BLE001 - a redraw is only a nicety
        pass


def _set_tint_display(node, shown):
    """Switch the Terrain output to the Tint-colored mesh (or back to the plain
    HeightField), recook and redraw."""
    _set_parm_if_present(node, "show_tint", int(bool(shown)))
    node.cook(force=True)
    refresh_viewport()


def show_tint(node, show):
    """Show (or hide) the built Tint map on the Terrain output: shown, the output
    is the HeightField converted to polygons with the map as a texture or as
    point colors (Color Mode / Mesh Resolution on the Tint tab); hidden, the
    plain HeightField.

    Showing re-reads the map from the output folder under a new file name, so
    it is always the last import's map. Returns the status message.
    """
    if not show:
        _set_tint_display(node, False)
        message = "Tint hidden: Terrain output is the HeightField again."
        _set_status(node, message)
        return message
    config = config_from_node(node)
    source = find_tint_file(config) if node.evalParm("_imported") else None
    if source is None:
        _set_parm_if_present(node, "_tint_file", "")
        _set_tint_display(node, False)
        message = ("No tint map imported: turn on Build Tint and build (Export node "
                   "{!r} in the project).".format(
                       os.path.splitext(config.tint_output_name)[0]))
        _set_status(node, message)
        return message
    _set_parm_if_present(node, "_tint_file",
                         tint_display_path(config, source, fresh=True))
    _set_tint_display(node, True)
    message = ("Tint shown ({}): Terrain output is now a colored mesh (Color Mode / "
               "Mesh Resolution on the Tint tab).".format(os.path.basename(source).strip()))
    _set_status(node, message)
    return message


def toggle_tint(node):
    """Show / Hide Tint button."""
    return show_tint(node, not node.evalParm("show_tint"))


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool_or_none(value):
    return None if value is None else bool(value)


def config_from_node(node):
    """Build a BridgeConfig for an HDA node: defaults -> JSON file -> node parms,
    then the shared paths for empty fields and the auto-found project."""
    config = BridgeConfig.load(overrides=overrides_from_node(node))
    apply_shared_paths(config)
    resolve_project(config)
    config.mask_connected = node_input(node, 1) is not None
    return config


def on_shared_path_changed(node):
    """Callback of Gaea Exe / Gaea Swarm Exe: save them for every bridge node,
    then show the paths in effect."""
    values = {}
    for key in SHARED_PATH_KEYS:
        parm = node.parm(key)
        values[key] = parm.evalAsString() if parm is not None else ""
    save_shared_paths(values)
    return show_paths(node, "Saved for all bridge nodes.  ")


def show_paths(node, prefix=""):
    """Check Paths: the paths this node will use, with where they come from."""
    config = BridgeConfig.load(overrides=overrides_from_node(node))
    filled = apply_shared_paths(config)
    how, where = resolve_project(config)

    def entry(label, path, key=None):
        if not path:
            return "{}: not set".format(label)
        origin = " (shared)" if key in filled else ""
        missing = "" if os.path.isfile(path) else "  MISSING"
        return "{}: {}{}{}".format(label, path, origin, missing)

    parts = [entry("Gaea Exe", config.gaea_exe, "gaea_exe"),
             entry("Swarm", swarm_exe_path(config),
                   "gaea_swarm" if config.gaea_swarm else "gaea_exe")]
    if how == "set":
        parts.append(entry("Project", where))
    elif how == "auto":
        parts.append("Project: {} (found for {})".format(where, config.erosion_kind))
    else:
        parts.append("Project: none found for {} in {} (and subfolders). Put {} there "
                     "(or any project with an {} node), or set Gaea Project.".format(
                         config.erosion_kind, " or ".join(where),
                         project_name_for_kind(config.erosion_kind), config.erosion_kind))
    message = prefix + "  ".join(parts)
    _set_parm_if_present(node, "_status_paths", message)
    return message


def node_input(node, index):
    """The node wired into input ``index``, or None."""
    inputs = node.inputs()
    return inputs[index] if index < len(inputs) else None


def input_connection(node, index):
    """(upstream node, its output index) wired into input ``index``, or
    (None, 0). The output matters for multi-output nodes: a bridge's Wear
    output is output 2 of the same node as its Terrain."""
    for connection in node.inputConnections():
        if connection.inputIndex() == index:
            return connection.inputNode(), connection.outputIndex()
    return None, 0


class WiredInputs:
    """The geometry sources wired into a node's inputs, as nodes whose output 0
    is exactly what is wired: node.geometry() reads output 0 only, so an input
    fed from another output (a bridge's Flow / Wear / Sand) gets a temporary
    Null wired to that output. Context manager: the Nulls are deleted on exit."""

    def __init__(self, node):
        self.node = node
        self.nulls = []

    def __enter__(self):
        return self

    def get(self, index):
        upstream, output = input_connection(self.node, index)
        if upstream is None or output == 0:
            return upstream
        null = _create_node_from_candidates(
            self.node.parent(), ("null",), "gaea_bridge_input{}".format(index))
        self.nulls.append(null)
        null.setInput(0, upstream, output)
        return null

    def __exit__(self, *exc):
        for null in reversed(self.nulls):
            try:
                null.destroy()
            except Exception:
                pass


def export_from_node(node, use_cache=True):
    """Export the HDA node's first input (terrain), second input (mask) and the
    node kind's extra mask inputs (Thermal2: third input, Sediment Removal),
    each from the output it is wired to."""
    config = config_from_node(node)
    with WiredInputs(node) as wired:
        source = wired.get(0)
        if source is None:
            raise RuntimeError(
                "Connect a HeightField into the Gaea bridge node's input.")
        extras = {spec[0]: wired.get(spec[2])
                  for spec in extra_mask_inputs(config.erosion_kind)}
        return export_for_gaea(source, config, use_cache=use_cache,
                               mask_node=wired.get(1), extra_mask_nodes=extras)


# Nodes the pre-HDA import created next to the bridge node; superseded by the
# network inside the asset.
LEGACY_IMPORT_NODES = (
    "gaea_import_height", "gaea_import_erosion", "gaea_import_flow",
    "gaea_import_wear", "gaea_import_sediment", "gaea_import_postprocess",
    "gaea_import_height_rescale",
)


def _remove_legacy_import_nodes(parent):
    removed = []
    for name in LEGACY_IMPORT_NODES:
        node = parent.node(name)
        if node is not None and node.type().name() in (
            HEIGHTFIELD_FILE_NODE_TYPES + ("volumewrangle",)
        ):
            node.destroy()
            removed.append(name)
    return removed


def import_into_node(node, config=None, set_display=True):
    """Import Gaea's outputs into a ``gaea_erosion_bridge`` node.

    Only the node's hidden parameters change: the found file paths, the height
    encoding from the manifest and each mask's peak. The network inside the asset
    reads them, so all mask settings on the node stay live. Output 1 (Terrain)
    carries the height; outputs 2-4 carry flow, wear and sediment as ``mask``.
    """
    import hou

    if node.parm("_imported") is None:
        raise RuntimeError(
            "{} is not an up-to-date Gaea bridge node. Rebuild the HDAs "
            "(build_gaea_bridge_hda.py).".format(node.path())
        )
    config = config or config_from_node(node)
    manifest = read_manifest(config) or {}
    encoding = manifest.get("height_encoding") or {}

    # Erosion bridges: height + masks; color bridges: their color map(s).
    layers = tuple(config.output_maps)
    found = {layer: find_output_file(config, layer) for layer in layers}
    if not any(found.values()):
        raise RuntimeError(
            "No Gaea output maps were found in {}. Build the project in Gaea "
            "(F8) first, then import.".format(config.output_dir)
        )
    stamp = output_stamp(config)
    tint = None

    with hou.undos.group("Gaea Bridge: import"):
        _set_parm_if_present(node, "_import_stamp", stamp)
        for layer in layers:
            path = found[layer] or ""
            if layer in COLOR_LAYERS and path:
                # Shown as a texture: a per-build file name, so the viewport
                # loads the new map instead of the one cached for the old path.
                path = display_path(config, path, layer + "_")
            _set_parm_if_present(node, "_{}_file".format(layer), path)
        for layer in MASK_LAYERS:
            _set_parm_if_present(node, "_{}_peak".format(layer), 0.0)
        _set_parm_if_present(node, "_enc_span", float(encoding.get("span", 0.0)))
        _set_parm_if_present(node, "_enc_offset", float(encoding.get("offset", 0.0)))
        _set_parm_if_present(node, "_houdini_width",
                             float(manifest.get("houdini_width") or 0.0))
        # Where the input lies: Gaea's square result is stretched back over it.
        for name, value in zip(FOOTPRINT_PARMS, footprint_from_manifest(manifest)):
            _set_parm_if_present(node, name, value)
        if node.parm("_tint_file") is not None:
            tint = find_tint_file(config)
            # A per-build file name, so the viewport loads the new map by itself.
            _set_parm_if_present(node, "_tint_file",
                                 tint_display_path(config, tint) if tint else "")
            if not tint:
                _set_parm_if_present(node, "show_tint", 0)
        node.parm("_imported").set(1)

        # Same path as last time -> make the file nodes re-read the new build.
        for child in node.children():
            if child.name().startswith("file_") and child.parm("reload") is not None:
                child.parm("reload").pressButton()

        # Peaks of the raw Gaea values drive Normalize. Read them from each file
        # node directly, so a mask that is currently disabled still gets its peak.
        peaks = {}
        for layer in MASK_LAYERS:
            child = node.node("file_" + layer)
            if found.get(layer) and child is not None:
                child.cook(force=True)
                peaks.update(_layer_peaks(child, [layer]))
        for layer, peak in peaks.items():
            node.parm("_{}_peak".format(layer)).set(peak)

        node.cook(force=True)
        removed = _remove_legacy_import_nodes(node.parent())
        if set_display:
            node.setDisplayFlag(True)
            node.setRenderFlag(True)

    imported = [layer for layer in layers if found[layer]]
    skipped = [layer for layer in layers if not found[layer]]
    message = import_message(
        imported, skipped, peaks, "", bool(encoding.get("span"))
    )
    if any(layer in COLOR_LAYERS for layer in imported):
        message += ("  Color map on output 1 (mesh; Color tab: Texture or Point "
                    "Color) and as color_r / color_g / color_b layers on output 2.")
    if tint:
        message += "  Tint map loaded (Tint tab > Show / Hide Tint)."
    for note in manifest.get("texture_guide") or ():
        message += "  " + note
    if removed:
        message += "  Removed old import nodes: {}.".format(", ".join(removed))
    return {"node": node, "imported": imported, "skipped": skipped,
            "mask_peaks": peaks, "tint": tint, "message": message}


def _forget_import(node):
    """Forget the imported files before Clear All deletes them: the node passes
    its input through again. Also switches Auto Import off, otherwise it would
    bring the files right back.
    """
    if node.parm("auto_import") is not None and node.parm("auto_import").eval():
        node.parm("auto_import").set(0)
        stop_auto_import(node)
    node.parm("_imported").set(0)
    _set_parm_if_present(node, "_import_stamp", "")
    for layer in ("height",) + MASK_LAYERS + COLOR_LAYERS:
        _set_parm_if_present(node, "_{}_file".format(layer), "")
    _set_parm_if_present(node, "_tint_file", "")
    _set_parm_if_present(node, "show_tint", 0)


# --------------------------------------------------------------------------- #
# Auto Import: re-import when Gaea writes a new build
# --------------------------------------------------------------------------- #

AUTO_IMPORT_INTERVAL = 1.0  # seconds between checks of the output folder
AUTO_IMPORT_SETTLE = 1.5    # files must be unchanged this long before importing
AUTO_IMPORT_ERROR_BACKOFF = 5.0


def output_stamp(config):
    """Fingerprint of the Gaea outputs on disk: name, size and mtime of each file.

    Changes whenever Gaea writes a new build. Empty string when nothing is there.
    """
    entries = []
    for layer in sorted(config.output_maps):
        path = find_output_file(config, layer)
        if path is None:
            continue
        try:
            info = os.stat(path)
        except OSError:
            continue
        entries.append([layer, os.path.basename(path), info.st_size,
                        info.st_mtime_ns // 1000000])
    return json.dumps(entries) if entries else ""


class SettleDetector:
    """Decides when a new set of Gaea outputs is complete enough to import.

    Gaea writes the Export files one after another, so the folder is "changed but
    still being written" for a moment. ``update`` returns True only once the
    fingerprint differs from the last import *and* has stayed the same for
    ``settle`` seconds.
    """

    def __init__(self, settle=AUTO_IMPORT_SETTLE):
        self.settle = settle
        self._candidate = None
        self._since = 0.0

    def update(self, stamp, imported_stamp, now):
        if not stamp or stamp == imported_stamp:
            self._candidate = None
            return False
        if stamp != self._candidate:
            self._candidate = stamp
            self._since = now
            return False
        return now - self._since >= self.settle


def _auto_import_registry():
    """Watchers by node session id. Kept on hou.session so a module reload doesn't
    orphan running callbacks."""
    import hou

    registry = getattr(hou.session, "_ghb_auto_import", None)
    if registry is None:
        registry = {}
        hou.session._ghb_auto_import = registry
    return registry


def auto_import_step(node, detector, now):
    """One check of the output folder for ``node``. Imports when a new build has
    settled; returns the status message then, else None."""
    import hou

    if is_building(node):  # a Swarm build imports by itself when it finishes
        return None
    config = config_from_node(node)
    if detector.update(output_stamp(config), node.evalParm("_import_stamp"), now):
        with hou.undos.disabler():
            result = import_into_node(node, config, set_display=False)
        return "Auto-imported {}.  {}".format(time.strftime("%H:%M:%S"),
                                              result["message"])
    return None


def stop_auto_import(node_or_id):
    """Stop watching for a node (or its session id). Safe to call when idle."""
    import hou

    key = node_or_id if isinstance(node_or_id, int) else node_or_id.sessionId()
    callback = _auto_import_registry().pop(key, None)
    if callback is not None and hou.isUIAvailable():
        try:
            hou.ui.removeEventLoopCallback(callback)
        except hou.OperationFailed:
            pass


def start_auto_import(node):
    """Watch the node's output folder from Houdini's UI event loop.

    Returns False without a UI (hython, batch): there is no event loop to use.
    """
    import hou

    if not hou.isUIAvailable():
        return False
    key = node.sessionId()
    stop_auto_import(key)
    detector = SettleDetector()
    state = {"next": 0.0}

    def tick():
        now = time.monotonic()
        if now < state["next"]:
            return
        state["next"] = now + AUTO_IMPORT_INTERVAL
        target = hou.nodeBySessionId(key)
        try:
            if target is None or not target.evalParm("auto_import"):
                stop_auto_import(key)
                return
            message = auto_import_step(target, detector, now)
        except hou.ObjectWasDeleted:
            stop_auto_import(key)
            return
        except Exception as error:  # keep watching; Gaea may still be writing
            state["next"] = now + AUTO_IMPORT_ERROR_BACKOFF
            message = "Auto import failed: {}".format(error)
        if message:
            try:
                set_status(target, message)
            except hou.ObjectWasDeleted:
                stop_auto_import(key)

    hou.ui.addEventLoopCallback(tick)
    _auto_import_registry()[key] = tick
    return True


# --------------------------------------------------------------------------- #
# Build in Gaea from Houdini (Gaea.Swarm.exe)
# --------------------------------------------------------------------------- #

BUILD_POLL_INTERVAL = 0.5


def _build_registry():
    """Running builds by node session id (on hou.session, survives reloads)."""
    import hou

    registry = getattr(hou.session, "_ghb_builds", None)
    if registry is None:
        registry = {}
        hou.session._ghb_builds = registry
    return registry


def is_building(node):
    entry = _build_registry().get(node.sessionId())
    return entry is not None and entry["job"].poll() is None


STATUS_PARMS = ("_status", "_status_erosion", "_status_tint", "_status_color")  # per tab


def set_status(node, message):
    """Show ``message`` in every Status field of the node and Houdini's status bar."""
    import hou

    try:
        for name in STATUS_PARMS:
            parm = node.parm(name)
            if parm is not None:
                parm.set(message)
    except hou.ObjectWasDeleted:
        return
    if hou.isUIAvailable():
        hou.ui.setStatusMessage(message)


_set_status = set_status


def _finish_build(node, job, then_import):
    """Report a finished build and import its result."""
    import hou

    ok, message = job.result_message()
    message = message.replace("Gaea build", "Gaea build" + job.note, 1)
    if ok and then_import:
        with hou.undos.disabler():
            result = import_into_node(node, job.config, set_display=False)
        message += "  " + result["message"]
    elif ok:
        message += "  Press Import (Gaea GUI Workflow) to load it."
    _set_status(node, message)
    return ok, message


def _call_done(on_done, ok):
    if on_done is not None:
        try:
            on_done(ok)
        except Exception:  # a finished build must never raise from here
            pass


def build_in_gaea(node, then_import=None, wait=None, on_done=None):
    """Build the node's Gaea project with Gaea.Swarm.exe, then import the result.

    ``then_import`` None follows the node's Auto Import After Build toggle. In the
    Houdini UI the build runs in the background: Status shows the elapsed time and
    the import happens when Swarm exits. Without a UI (hython) it blocks until
    done. ``on_done(ok)`` is called once the build is over (also when it couldn't
    start, failed or was cancelled). Returns the SwarmBuild, or None when the
    build couldn't start.
    """
    import hou

    if then_import is None:
        parm = node.parm("import_after_build")
        then_import = True if parm is None else bool(parm.eval())
    if is_building(node):
        _set_status(node, "A Gaea build is already running for this node.")
        _call_done(on_done, False)
        return None
    config = config_from_node(node)
    problems = validate_build(config)
    if problems:
        _set_status(node, "Cannot build: " + "  ".join(problems))
        _call_done(on_done, False)
        return None

    note = ""
    command = None
    if config.builds_copy:
        copy = template_build_path(config)
        changed = write_template_copy(config, copy)
        command = swarm_command(config, project=copy)
        note = " (copy; changed: {})".format(", ".join(changed) or "nothing")
    job = SwarmBuild(config, command=command).start()
    job.note = note
    job.on_done = on_done
    if wait is None:
        wait = not hou.isUIAvailable()
    if wait:
        job.wait()
        ok = False
        try:
            ok, _ = _finish_build(node, job, then_import)
        finally:
            _call_done(on_done, ok)
        return job

    key = node.sessionId()
    state = {"next": 0.0}

    def tick():
        now = time.monotonic()
        if now < state["next"]:
            return
        state["next"] = now + BUILD_POLL_INTERVAL
        target = hou.nodeBySessionId(key)
        if target is None:
            job.cancel()
            _stop_build_watch(key)
            return
        code = job.poll()
        if code is None:
            _set_status(target, "Building in Gaea{}... {:.0f} s".format(
                job.note, job.elapsed))
            return
        _stop_build_watch(key)
        ok = False
        try:
            ok, _ = _finish_build(target, job, then_import)
        except Exception as error:
            _set_status(target, "Gaea build finished, but import failed: {}".format(
                error))
        finally:
            _call_done(job.on_done, ok)

    _build_registry()[key] = {"job": job, "callback": tick}
    hou.ui.addEventLoopCallback(tick)
    _set_status(node, "Building in Gaea{}...".format(note))
    return job


def _stop_build_watch(key):
    import hou

    entry = _build_registry().pop(key, None)
    if entry and hou.isUIAvailable():
        try:
            hou.ui.removeEventLoopCallback(entry["callback"])
        except hou.OperationFailed:
            pass
    return entry


def cancel_build(node):
    """Stop the node's running Swarm build (or a pending auto rebuild) and unlock.
    On a node taking part in a Build Chain, stops the whole chain."""
    import hou

    chain = _chain_of(node)
    if chain is not None:
        chain["cancelled"] = True
        current = hou.nodeBySessionId(chain["keys"][chain["index"]]) \
            if 0 <= chain["index"] < len(chain["keys"]) else None
        if current is None or not _cancel_single_build(current):
            _finish_chain(chain, False)  # nothing running right now: stop here
        return True
    return _cancel_single_build(node)


def _cancel_single_build(node):
    _cancel_pending_rebuild(node.sessionId())
    entry = _stop_build_watch(node.sessionId())
    if entry is None or entry["job"].poll() is not None:
        set_locked(node, False)
        _set_status(node, "No Gaea build is running.")
        return False
    entry["job"].cancel()
    _call_done(getattr(entry["job"], "on_done", None), False)
    set_locked(node, False)
    _set_status(node, "Gaea build cancelled after {:.0f} s.".format(
        entry["job"].elapsed))
    return True


def run_full_cycle(node, wait=None, on_done=None, report=None):
    """Export -> build in Gaea (Swarm) -> import, all from the node.

    When the export cache says nothing changed and the outputs exist, the build is
    skipped and the existing outputs are imported. ``on_done(ok)`` is called when
    everything is over (see ``build_in_gaea``). ``report`` (a dict) gets
    "cached": True when the cache made the build unnecessary.
    """
    try:
        export = export_from_node(node)
        config = config_from_node(node)
        if export["cache_hit"]:
            result = import_into_node(node, config)
            _set_status(node, "Nothing changed since the last build.  "
                        + result["message"])
            if report is not None:
                report["cached"] = True
            _call_done(on_done, True)
            return None
    except Exception:
        _call_done(on_done, False)
        raise
    _set_status(node, export["message"])
    return build_in_gaea(node, then_import=True, wait=wait, on_done=on_done)


# --------------------------------------------------------------------------- #
# Build Chain: every bridge node above this one, in order, then this one
# --------------------------------------------------------------------------- #

BRIDGE_MARKER_PARMS = ("_imported", "erosion_kind")


def is_bridge_node(node):
    """True for a Gaea bridge HDA node (any kind)."""
    try:
        return all(node.parm(name) is not None for name in BRIDGE_MARKER_PARMS)
    except Exception:  # noqa: BLE001 - not a node with parameters
        return False


def upstream_bridges(node):
    """The bridge nodes whose result reaches ``node`` through its inputs (both
    terrain and mask, through any other nodes), each listed after every bridge
    it depends on, then ``node`` itself. Bypassed bridges are skipped: their
    result isn't used. Iterative, so deep networks don't hit Python's limit."""
    order, done, stack = [], set(), [(node, False)]
    while stack:
        current, expanded = stack.pop()
        key = current.sessionId()
        if expanded:
            if key in done:
                continue
            done.add(key)
            if key == node.sessionId() or (
                    is_bridge_node(current) and not current.isBypassed()):
                order.append(current)
            continue
        if key in done:
            continue
        stack.append((current, True))
        for source in reversed([n for n in current.inputs() if n is not None]):
            if source.sessionId() not in done:
                stack.append((source, False))
    return order


def _chain_registry():
    """Running chains: {"chains": {owner key: state}, "members": {key: owner}}."""
    import hou

    registry = getattr(hou.session, "_ghb_chains", None)
    if registry is None:
        registry = {"chains": {}, "members": {}}
        hou.session._ghb_chains = registry
    return registry


def _chain_of(node):
    registry = _chain_registry()
    owner = registry["members"].get(node.sessionId())
    return registry["chains"].get(owner) if owner is not None else None


def is_chain_running(node):
    return _chain_of(node) is not None


def _node_name(key):
    import hou

    node = hou.nodeBySessionId(key)
    return node.name() if node is not None else "(deleted node)"


def focus_bridge_node(node):
    """Make ``node`` the current, only selected node (the Parameter pane and
    network editors follow it), outside the undo history. UI sessions only."""
    import hou

    if node is None or not hou.isUIAvailable():
        return
    try:
        with hou.undos.disabler():
            node.setCurrent(True, clear_all_selected=True)
    except Exception:  # noqa: BLE001 - focus is cosmetic
        pass


def _finish_chain(chain, ok, error=None):
    """Unlock the chain's nodes, forget the chain and report on its owner."""
    import hou

    if chain.get("finished"):
        return
    chain["finished"] = True
    registry = _chain_registry()
    registry["chains"].pop(chain["owner"], None)
    for key in chain["keys"]:
        registry["members"].pop(key, None)
        target = hou.nodeBySessionId(key)
        if target is not None:
            set_locked(target, False)
    owner = hou.nodeBySessionId(chain["owner"])
    elapsed = time.time() - chain["started"]
    steps = ", ".join("{} ({})".format(_node_name(key), how)
                      for key, how in chain["results"])
    if ok:
        message = "Build Chain done in {:.0f} s: {}.".format(elapsed, steps)
    else:
        stopped = _node_name(chain["keys"][chain["index"]]) \
            if 0 <= chain["index"] < len(chain["keys"]) else "?"
        if chain["cancelled"]:
            reason = "cancelled"
        else:
            reason = "failed"
            detail = error
            node = hou.nodeBySessionId(chain["keys"][chain["index"]]) \
                if 0 <= chain["index"] < len(chain["keys"]) else None
            if detail is None and node is not None and node.parm("_status") is not None:
                detail = node.evalParm("_status")
            if detail:
                reason += ": {}".format(detail)
        message = "Build Chain stopped at {} after {:.0f} s ({}).{}".format(
            stopped, elapsed, reason, "  Done before: {}.".format(steps) if steps else "")
    if owner is not None:
        _set_status(owner, message)
        focus_bridge_node(owner)  # back on the node Build Chain was run from
    callback = chain.get("on_done")
    if callback is not None:
        _call_done(callback, ok)


def build_chain(node, wait=None, on_done=None):
    """Build Chain button: Export > Build > Import on every bridge node above
    ``node`` (see ``upstream_bridges``), one after another so each one exports
    the result of the ones before it, then on ``node``. Unchanged nodes come
    straight from the build cache. The chain's nodes are locked while it runs;
    Cancel on any of them stops it. Returns the list of nodes in build order."""
    nodes = upstream_bridges(node)
    keys = [n.sessionId() for n in nodes]
    registry = _chain_registry()
    busy = [n.name() for n in nodes
            if n.sessionId() in registry["members"] or is_building(n)]
    if busy:
        _set_status(node, "Build Chain not started: already building {}.".format(
            ", ".join(busy)))
        _call_done(on_done, False)
        return nodes
    chain = {"owner": node.sessionId(), "keys": keys, "index": -1, "results": [],
             "cancelled": False, "started": time.time(), "on_done": on_done}
    registry["chains"][chain["owner"]] = chain
    for n in nodes:
        registry["members"][n.sessionId()] = chain["owner"]
        set_locked(n, True)
    if len(nodes) == 1:
        _set_status(node, "Build Chain: no bridge nodes above this one; building it.")
    _chain_step(chain, True, wait)
    return nodes


def _chain_step(chain, ok, wait):
    """Called when the previous node is done (``ok``): start the next one."""
    import hou

    if chain.get("finished"):
        return
    if not ok or chain["cancelled"]:
        _finish_chain(chain, False)
        return
    chain["index"] += 1
    if chain["index"] >= len(chain["keys"]):
        _finish_chain(chain, True)
        return
    key = chain["keys"][chain["index"]]
    target = hou.nodeBySessionId(key)
    if target is None:
        _finish_chain(chain, False, "the node was deleted")
        return
    focus_bridge_node(target)  # follow the chain from bridge node to bridge node
    owner = hou.nodeBySessionId(chain["owner"])
    progress = "Build Chain {}/{}: {}...".format(
        chain["index"] + 1, len(chain["keys"]), target.name())
    if owner is not None and owner.sessionId() != key:
        _set_status(owner, progress)
    index = chain["index"]
    report = {"cached": False}
    # While run_full_cycle is still running here, a failure is finished below
    # (with the exception's text, if any); later (a background build in the
    # UI), by the callback itself.
    call = {"inside": True, "failed": False}

    def done(step_ok):
        if chain.get("finished") or chain["index"] != index:
            return
        if step_ok:
            chain["results"].append((key, "cached" if report["cached"] else "built"))
            _chain_step(chain, True, wait)
        elif call["inside"]:
            call["failed"] = True
        else:
            _finish_chain(chain, False)

    try:
        run_full_cycle(target, wait=wait, on_done=done, report=report)
    except Exception as error:  # export failed (done(False) already ran)
        call["inside"] = False
        _finish_chain(chain, False, str(error))
        return
    call["inside"] = False
    if call["failed"]:
        _finish_chain(chain, False)


# Export Resolution and Build Resolution: what Apply Resolution to Chain copies.
RESOLUTION_PARMS = ("downsample", "build_resolution")


def apply_resolution_to_chain(node):
    """Apply to Chain button: give every bridge node above ``node`` (the nodes
    Build Chain would build, see upstream_bridges) this node's Export
    Resolution and Build Resolution, in one undo step. Export Resolution stays
    relative to each node's own input (1/2 = half its voxels per axis). Returns
    the status message."""
    import hou

    others = [n for n in upstream_bridges(node) if n.sessionId() != node.sessionId()]
    labels = []
    for name in RESOLUTION_PARMS:
        parm = node.parm(name)
        if parm is not None:
            labels.append("{} {}".format(parm.description(), _menu_label(parm)))
    if not others:
        message = "Apply to Chain: no bridge nodes above this one."
        _set_status(node, message)
        return message
    busy = [n.name() for n in others if is_building(n) or is_chain_running(n)]
    if busy:
        message = "Apply to Chain not done: {} building. Cancel or wait first.".format(
            ", ".join(busy))
        _set_status(node, message)
        return message
    changed, same = [], []
    with hou.undos.group("Gaea Bridge: apply resolution to chain"):
        for other in others:
            differs = False
            for name in RESOLUTION_PARMS:
                source, target = node.parm(name), other.parm(name)
                if source is None or target is None:
                    continue
                if target.eval() != source.eval():
                    target.set(source.eval())
                    differs = True
            (changed if differs else same).append(other.name())
    message = "Applied {} to {} node{} above: {}.".format(
        ", ".join(labels), len(others), "" if len(others) == 1 else "s",
        ", ".join(changed) if changed else "none needed a change")
    if changed and same:
        message += "  Already set: {}.".format(", ".join(same))
    if changed:
        message += "  Build Chain rebuilds them at the new resolution."
    _set_status(node, message)
    return message


def _menu_label(parm):
    """The label shown for a menu parameter's current value ("1/2", "2K")."""
    try:
        template = parm.parmTemplate()
        return template.menuLabels()[template.menuItems().index(parm.evalAsString())]
    except (AttributeError, ValueError, IndexError):
        return parm.evalAsString()


# --------------------------------------------------------------------------- #
# Clear Unused / Clear All: delete the files bridges wrote
# --------------------------------------------------------------------------- #

def bridge_nodes_in_scene():
    """Every Gaea bridge node of the scene, whichever kind."""
    import hou

    nodes = []
    for node_type in hou.sopNodeTypeCategory().nodeTypes().values():
        name = node_type.name()
        if name.startswith("gaea_") and name.endswith("_bridge"):
            nodes.extend(n for n in node_type.instances() if is_bridge_node(n))
    return nodes


def _cache_root(node):
    """The folder holding the bridge folders: the parent of this node's Bridge
    Dir (C:/Temp/gh_bridge for the default C:/Temp/gh_bridge/<node name>)."""
    return os.path.dirname(os.path.normpath(config_from_node(node).bridge_dir))


def _clear_caches(node, title, unused_only, confirm):
    """Clear All / Clear Unused. ``unused_only``: only the folders no bridge
    node of the scene uses (deleted or renamed nodes'), whose files nobody
    holds; else every bridge folder, after the scene's nodes forgot their
    imports. Lists the folders and asks first. Returns the status message."""
    import hou

    root = _cache_root(node)
    scene = [(n, _norm_dir(config_from_node(n).bridge_dir))
             for n in bridge_nodes_in_scene()]
    used = {folder for _, folder in scene}
    if unused_only:
        folders = unused_cache_folders(root, used)
        affected = []
    else:
        folders = bridge_cache_folders(root)
        affected = [n for n, folder in scene if _is_within(folder, root)]
    busy = [n.name() for n in affected if is_building(n) or is_chain_running(n)]
    if busy:
        message = "{}: {} building; cancel first.".format(title, ", ".join(busy))
        _set_status(node, message)
        return message
    if not folders:
        message = "{}: nothing to delete in {}.".format(
            title, root) if not unused_only else \
            "{}: every bridge folder in {} belongs to a node of this scene.".format(
                title, root)
        _set_status(node, message)
        return message
    paths = [path for folder in folders for path in folder_cache_files(folder)]
    if confirm and hou.isUIAvailable():
        listed = ["  {}{}".format(os.path.basename(f) or f,
                                  "" if unused_only or _norm_dir(f) in used
                                  else "   (no node in this scene)")
                  for f in folders[:12]]
        if len(folders) > 12:
            listed.append("  ... and {} more".format(len(folders) - 12))
        what = ("Only folders of bridge nodes that are not in this scene."
                if unused_only else "Imports of the scene's bridge nodes are cleared; "
                "their next Build starts from scratch.")
        choice = hou.ui.displayMessage(
            "Delete {} bridge folder{} ({}, {} files) in\n{}?\n\n{}\n\n{} Only files "
            "the bridge writes are deleted, then the emptied folders.".format(
                len(folders), "" if len(folders) == 1 else "s",
                format_size(cache_size(paths)), len(paths), root, "\n".join(listed),
                what),
            buttons=("Delete", "Cancel"), default_choice=1, close_choice=1,
            title="Gaea Bridge: " + title)
        if choice != 0:
            message = title + " cancelled."
            _set_status(node, message)
            return message
    for other in affected:  # the file nodes let go of the maps first
        _forget_import(other)
        try:
            other.cook(force=True)
        except hou.OperationFailed:
            pass
    result = clear_cache_folders(folders, root)
    message = "{}: {} folder{} in {} cleared, {} files ({}) deleted.".format(
        title, len(folders), "" if len(folders) == 1 else "s", root,
        len(result["removed"]), format_size(result["bytes"]))
    if result["failed"]:
        message += "  {} files are in use and were left: {}.".format(
            len(result["failed"]),
            ", ".join(os.path.basename(p).strip() for p in result["failed"][:4]))
    if affected:
        message += "  Imports cleared on {} node{}.".format(
            len(affected), "" if len(affected) == 1 else "s")
    for other in affected:
        if other.sessionId() != node.sessionId():
            _set_status(other, "Cache cleared by {} on {}.".format(title, node.name()))
    _set_status(node, message)
    return message


def clear_all_caches(node, confirm=True):
    """Clear All button: every bridge folder next to this node's Bridge Dir
    (all bridge nodes' of the scene and those left by deleted or renamed
    ones), after the scene's nodes forgot their imports. Asks first."""
    return _clear_caches(node, "Clear All", unused_only=False, confirm=confirm)


def clear_unused_caches(node, confirm=True):
    """Clear Unused button: only the bridge folders next to this node's Bridge
    Dir that no bridge node of the scene uses (nodes deleted or renamed); the
    scene's nodes and their caches stay. Asks first."""
    return _clear_caches(node, "Clear Unused", unused_only=True, confirm=confirm)


# --------------------------------------------------------------------------- #
# Auto Build on Change (Erosion tab) and node locking
# --------------------------------------------------------------------------- #

AUTO_REBUILD_DELAY = 0.75  # s after the last change (a slider drag fires many)


def set_locked(node, locked):
    """Lock or unlock every parameter of the node (they are disabled while the
    hidden _locked toggle is on; Cancel Build stays available)."""
    import hou

    try:
        parm = node.parm("_locked")
        if parm is not None:
            parm.set(1 if locked else 0)
    except hou.ObjectWasDeleted:
        pass


def _pending_registry():
    import hou

    registry = getattr(hou.session, "_ghb_pending_rebuilds", None)
    if registry is None:
        registry = {}
        hou.session._ghb_pending_rebuilds = registry
    return registry


def _cancel_pending_rebuild(key):
    import hou

    entry = _pending_registry().pop(key, None)
    if entry and hou.isUIAvailable():
        try:
            hou.ui.removeEventLoopCallback(entry["callback"])
        except hou.OperationFailed:
            pass
    return entry is not None


def _start_auto_rebuild(node):
    import hou

    key = node.sessionId()

    def done(ok):
        target = hou.nodeBySessionId(key)
        if target is not None:
            set_locked(target, False)

    try:
        run_full_cycle(node, on_done=done)
    except Exception as error:
        set_locked(node, False)
        _set_status(node, "Auto build failed: {}".format(error))


def on_erosion_parm_changed(node):
    """Callback of every Erosion parameter and of Build Tint: with Auto Build on
    Change, lock the node and run Export > Build > Import once the values stop
    changing."""
    import hou

    toggle = node.parm("auto_rebuild")
    if toggle is None or not toggle.eval() or not node.evalParm("use_template"):
        return False
    set_locked(node, True)
    if not hou.isUIAvailable():
        _start_auto_rebuild(node)
        return True

    key = node.sessionId()
    registry = _pending_registry()
    due = time.monotonic() + AUTO_REBUILD_DELAY
    if key in registry:
        registry[key]["due"] = due
        return True

    def tick():
        entry = registry.get(key)
        if entry is None or time.monotonic() < entry["due"]:
            return
        _cancel_pending_rebuild(key)
        target = hou.nodeBySessionId(key)
        if target is not None:
            _start_auto_rebuild(target)

    registry[key] = {"due": due, "callback": tick}
    hou.ui.addEventLoopCallback(tick)
    _set_status(node, "Erosion changed: rebuilding in Gaea. The node is locked until "
                      "the result is imported.")
    return True


def unlock_after_load(node):
    """Builds don't survive closing a scene: never reopen a node locked."""
    set_locked(node, False)


def sync_auto_import(node):
    """Start or stop watching to match the node's Auto Import toggle. Called by
    the toggle and when a scene with the node is loaded."""
    if node.parm("auto_import") is not None and node.evalParm("auto_import"):
        return start_auto_import(node)
    stop_auto_import(node)
    return False


# --------------------------------------------------------------------------- #
# Selection-driven entry points (for shelf tools)
# --------------------------------------------------------------------------- #

def _selected_source():
    import hou

    selected_nodes = hou.selectedNodes()
    if len(selected_nodes) != 1:
        raise RuntimeError("Select exactly one source HeightField SOP node")
    return selected_nodes[0]


def run_from_selection(config=None):
    """Step 1: export the selected HeightField for a manual Gaea GUI build."""
    result = export_for_gaea(_selected_source(), config=config)
    print(result["message"])
    return result


def import_from_selection(config=None):
    """Step 3: import Gaea outputs onto the selected node's parent."""
    result = import_gaea_outputs(_selected_source(), config=config)
    print(result["message"])
    return result
