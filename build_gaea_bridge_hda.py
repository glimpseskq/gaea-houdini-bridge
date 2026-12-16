"""Build and install the GH-Bridge Houdini Digital Assets, one per Gaea node
kind (see ASSETS): Gaea Erosion2 / Erosion / Wizard2 / Thermal2 / Craggy /
Fracture / Outcrops / RockNoise / Rockscape /
Dunes / Glaciation / Colorize Bridge.

Run this from inside Houdini (Windows > Python Shell) after every update of the
bridge (Houdini 19.5+, Python 3.7+):

    exec(open(r"C:/.../build_gaea_bridge_hda.py").read())

houdini_gaea_bridge.py must be on Houdini's Python path (PYTHONPATH in
houdini.env, see README); when this script runs with __file__ set, the module
next to it is found too. The module's folder is also stored in the HDAs' scripts
as a fallback. The HDA never touches Gaea licensing. This file is ASCII only: exec(open(...).read()) decodes it with the
Windows code page.

Inside the asset
----------------
Until results are imported the node passes its input through. **Import** only
stores the found Gaea files (and the height encoding / mask peaks) in hidden
parameters; the network below reads them, so every mask setting on the node works
live, without re-importing:

    input -+-------------------------------------------------------+
           +- Gaea height, flow, wear, sediment, sand (file nodes) |
              -> gaea_to_footprint (over the input's position/size)|
              -> to_input_grid (Keep Input Resolution: the input's |
                 voxel size and resolution) -> height from input?  |
              -> process (VEX: height scale; per mask normalize,   |
                 remap, gamma, invert, strength) -> blur per mask  |
              +-> Show Mask into "mask", drop masks -> switch -> output 1 "Terrain"
              +-> each mask into "mask", drop the rest -> switch -> outputs 2..

Mask outputs have the same layout as output 1 (height + mask), so each plugs
straight into the Mask input of HeightField nodes.
"""

import importlib
import os
import sys

import hou


def _bridge_folder():
    """Folder of this script, or None when run by exec() without __file__."""
    path = globals().get("__file__")
    return os.path.dirname(os.path.abspath(path)) if path else None


try:
    import houdini_gaea_bridge as ghb
except ImportError:
    _here = _bridge_folder()
    if not _here or not os.path.isfile(os.path.join(_here, "houdini_gaea_bridge.py")):
        raise ImportError(
            "GH-Bridge: houdini_gaea_bridge.py is not on Houdini's Python path. Add "
            "the BridgeHGH folder to PYTHONPATH in this Houdini version's houdini.env "
            "(see README) and restart Houdini.")
    sys.path.append(_here)
    import houdini_gaea_bridge as ghb

# Rebuilding the HDAs after an update must also bring in the updated module:
# Python keeps the version imported earlier in this Houdini session, and the
# new buttons would call functions it doesn't have yet.
ghb = importlib.reload(ghb)

# The module's folder, stored in every script of the HDAs: a new Houdini session
# (or another Houdini version) finds the module without houdini.env. Appended,
# so a houdini_gaea_bridge on PYTHONPATH still wins.
MODULE_DIR = os.path.dirname(os.path.abspath(ghb.__file__)).replace("\\", "/")
PATH_PRELUDE = ("import sys\n"
                "if {0!r} not in sys.path:\n"
                "    sys.path.append({0!r})\n").format(MODULE_DIR)


# One HDA per Gaea erosion node. The Erosion2 type name stays "gaea_erosion_bridge"
# so nodes in saved scenes keep their definition; its TAB menu label and new node
# names say Erosion2, like in Gaea.
ASSETS = {
    "Erosion2": {"type_name": "gaea_erosion_bridge", "label": "Gaea Erosion2 Bridge",
                 "node_name": "gaea_erosion2_bridge", "profile": "erosion"},
    "Erosion": {"type_name": "gaea_erosion1_bridge", "label": "Gaea Erosion Bridge",
                "node_name": None,  # Houdini already names them gaea_erosion1_bridge1
                "profile": "erosion"},
    # Color profile: the project writes one RGB map (output_colorize), shown as
    # a texture on a polygon mesh and as color_r/g/b layers; the height is the
    # input's. Gaea 3's Colorize replaced SuperColor: the type name stays
    # "gaea_supercolor_bridge" so nodes in saved scenes keep their definition.
    # Input 2 feeds Colorize's Texture port (Tex Guide): any mask (Dunes Sand,
    # Erosion Flow, a Houdini noise); left unwired, the port stays empty.
    "Colorize": {"type_name": "gaea_supercolor_bridge",
                 "label": "Gaea Colorize Bridge", "node_name": "gaea_colorize_bridge",
                 "profile": "color"},
    # Talus erosion: same as the erosion bridges, but only Wear and Deposits
    # (no Flow), so three outputs: Terrain, Wear, Deposits.
    "Thermal2": {"type_name": "gaea_thermal2_bridge", "label": "Gaea Thermal2 Bridge",
                 "node_name": None, "profile": "erosion"},
    # Gaea's one-node erosion preset: Erosion2's outputs, seven Low..Ultra
    # controls.
    "Wizard2": {"type_name": "gaea_wizard2_bridge", "label": "Gaea Wizard2 Bridge",
                "node_name": None, "profile": "erosion"},
    # Surface category: Craggy blended back by a Combine (its Mask = the bridge's
    # mask input). One tab with both nodes' values; one output, the height.
    "Craggy": {"type_name": "gaea_craggy_bridge", "label": "Gaea Craggy Bridge",
               "node_name": None, "profile": "erosion"},
    # Gaea 3 Rocky nodes: like Craggy, blended back by a Combine (its Mask = the
    # bridge's mask); one tab with the node's and the Combine's values.
    "Fracture": {"type_name": "gaea_fracture_bridge", "label": "Gaea Fracture Bridge",
                 "node_name": None, "profile": "erosion"},
    "Outcrops": {"type_name": "gaea_outcrops_bridge", "label": "Gaea Outcrops Bridge",
                 "node_name": None, "profile": "erosion"},
    "RockNoise": {"type_name": "gaea_rocknoise_bridge",
                  "label": "Gaea RockNoise Bridge", "node_name": None,
                  "profile": "erosion"},
    "Rockscape": {"type_name": "gaea_rockscape_bridge",
                  "label": "Gaea Rockscape Bridge", "node_name": None,
                  "profile": "erosion"},
    # Gaea 3 sand dunes: Terrain, Wear and Sand outputs; Mask port = the mask.
    "Dunes": {"type_name": "gaea_dunes_bridge", "label": "Gaea Dunes Bridge",
              "node_name": None, "profile": "erosion"},
    # Gaea 3 glacial carving: Terrain, Wear and Flow outputs; Mask port = the mask.
    "Glaciation": {"type_name": "gaea_glaciation_bridge",
                   "label": "Gaea Glaciation Bridge", "node_name": None,
                   "profile": "erosion"},
}
ASSET_TYPE_NAME = ASSETS["Erosion2"]["type_name"]
ASSET_LABEL = ASSETS["Erosion2"]["label"]
NODE_NAME = ASSETS["Erosion2"]["node_name"]

MASK_LAYERS = ("flow", "wear", "sediment", "sand")  # every mask any bridge can have

# Gaea's name of each mask output and what it shows, for labels and help.
MASK_INFO = {
    "flow": ("Flow", "Flow", "Where water runs: thin channel networks."),
    "wear": ("Wear", "Wear", "Where material was eroded away."),
    "sediment": ("Sediment", "Deposits", "Where eroded material was deposited."),
    "sand": ("Sand", "Sand", "Where the dunes' sand lies."),
}

# The node tab is called "Erosion" on the two hydraulic erosion bridges (their
# parameter names predate the other kinds), else after the Gaea node.
EROSION_TAB_KINDS = ("Erosion2", "Erosion")


def _has_tint(node_kind):
    """The Tint tab (Build / Show Tint) only on bridges whose ASSETS entry says
    "tint": True; none does since Gaea 3 (Colorize replaced Tint, the projects
    have no tint chain). A tint chain left in a project is never built."""
    info = ASSETS[node_kind]
    return info["profile"] == "erosion" and info.get("tint", False)


def _mask_layers(node_kind):
    """Mask layers of an erosion-profile bridge (Thermal2: wear, sediment)."""
    return ghb.mask_layers_for_kind(node_kind)


# Nodes whose outputs are labelled with Gaea's own port names (Thermal2:
# "Deposits"); the older bridges keep their labels (Sediment).
GAEA_LABEL_KINDS = ("Thermal2", "Wizard2", "Dunes", "Glaciation")


def _mask_label(node_kind, layer):
    """Label of a mask output / Gaea Layers folder."""
    label, gaea_port, _ = MASK_INFO[layer]
    return gaea_port if node_kind in GAEA_LABEL_KINDS else label


def _has_mask_input(node_kind):
    """Whether the bridge node has the mask input (input 2); not Colorize."""
    return ASSETS[node_kind].get("mask_input", True)


def _input_labels(node_kind, color):
    """The bridge node's input labels: terrain, main mask, extra masks."""
    if not _has_mask_input(node_kind):
        return ("HeightField",)
    labels = ["HeightField", "Texture Guide (optional)" if color else (
        "Area Mask (optional)" if node_kind == "Thermal2" else "Mask (optional)")]
    labels += ["{} mask (optional)".format(spec[4])
               for spec in ghb.extra_mask_inputs(node_kind)]
    return tuple(labels)


# The callback snippets stored on the buttons. Button callbacks run in their own
# namespace (they cannot see the HDA's PythonModule directly), so all logic lives
# in houdini_gaea_bridge and the callbacks only call into it.
EXPORT_CALLBACK = r"""
import houdini_gaea_bridge as ghb
node = kwargs['node']
ghb.set_status(node, ghb.export_from_node(node)['message'])
""".strip()

IMPORT_CALLBACK = r"""
import houdini_gaea_bridge as ghb
node = kwargs['node']
ghb.set_status(node, ghb.import_into_node(node)['message'])
""".strip()

AUTO_IMPORT_CALLBACK = r"""
import houdini_gaea_bridge as ghb
node = kwargs['node']
watching = ghb.sync_auto_import(node)
if node.evalParm('auto_import'):
    ghb.set_status(node,
        'Auto Import on: watching for new Gaea GUI builds.' if watching else
        'Auto Import needs the Houdini UI (not available in hython/batch).')
else:
    ghb.set_status(node, 'Auto Import off.')
""".strip()

# HDA event scripts: resume watching when a scene is opened, stop on delete.
ON_LOADED_SCRIPT = r"""
try:
    import houdini_gaea_bridge as ghb
    ghb.unlock_after_load(kwargs['node'])
    ghb.sync_auto_import(kwargs['node'])
except Exception as error:
    print('Gaea Erosion2 Bridge: could not resume Auto Import: {}'.format(error))
""".strip()

# New nodes are named gaea_erosion2_bridge1, 2, ... (Houdini names them after the
# type, gaea_erosion_bridge1); renamed nodes are left alone.
# New nodes of an asset whose type name differs from its kind ("node_name" in
# ASSETS) are renamed after the kind: the node name is also its Bridge Dir
# folder (gaea_colorize_bridge1, not gaea_supercolor_bridge1).
ON_CREATED_TEMPLATE = r"""
import re
node = kwargs['node']
match = re.match(r'^%s(\d*)$', node.name())
if match:
    try:
        node.setName('%s' + (match.group(1) or '1'), unique_name=True)
    except Exception:
        pass
""".strip()


def _on_created_script(asset_info):
    return ON_CREATED_TEMPLATE % (asset_info["type_name"], asset_info["node_name"])


ON_CREATED_SCRIPT = _on_created_script(ASSETS["Erosion2"])

ON_DELETED_SCRIPT = r"""
try:
    import houdini_gaea_bridge as ghb
    ghb.stop_auto_import(kwargs['node'])
except Exception:
    pass
""".strip()

CYCLE_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.run_full_cycle(kwargs['node'])
""".strip()

CHAIN_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.build_chain(kwargs['node'])
""".strip()

APPLY_RESOLUTION_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.apply_resolution_to_chain(kwargs['node'])
""".strip()

CLEAR_UNUSED_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.clear_unused_caches(kwargs['node'])
""".strip()

CLEAR_ALL_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.clear_all_caches(kwargs['node'])
""".strip()

CANCEL_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.cancel_build(kwargs['node'])
""".strip()

TEMPLATE_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.on_template_toggled(kwargs['node'])
""".strip()

EROSION_CHANGED_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.on_erosion_parm_changed(kwargs['node'])
""".strip()

COLORIZE_CHANGED_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.on_colorize_parm_changed(kwargs['node'])
""".strip()

PALETTE_PREVIEW_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.update_palette_preview(kwargs['node'])
""".strip()

CHOOSE_PALETTE_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.choose_palette(kwargs['node'])
""".strip()

READ_TEMPLATE_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.read_template_into_node(kwargs['node'])
""".strip()

RESET_EROSION_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.read_template_into_node(kwargs['node'], defaults=True)
""".strip()

TOGGLE_TINT_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.toggle_tint(kwargs['node'])
""".strip()

SHARED_PATHS_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.on_shared_path_changed(kwargs['node'])
""".strip()

CHECK_PATHS_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.show_paths(kwargs['node'])
""".strip()

OPEN_CALLBACK = r"""
import houdini_gaea_bridge as ghb
ghb.open_in_gaea(ghb.config_from_node(kwargs['node']))
""".strip()

# Every callback and event script starts with the module path (PATH_PRELUDE).
for _name, _code in list(globals().items()):
    if _name.endswith(("_CALLBACK", "_SCRIPT")) and isinstance(_code, str) \
            and "houdini_gaea_bridge" in _code:
        globals()[_name] = PATH_PRELUDE + _code


# --------------------------------------------------------------------------- #
# Expressions used inside the asset (relative to its child nodes: "../parm")
# --------------------------------------------------------------------------- #

def _has_layer_expr(layer):
    """HScript: Import found a file for this mask."""
    return 'strlen(chs("../_{0}_file")) > 0'.format(layer)


# Mask layers are dropped from every output once the wanted one is in "mask"
# (all names: a group naming a layer a bridge doesn't have matches nothing).
EXTRA_LAYERS_GROUP = " ".join("@name=" + layer for layer in MASK_LAYERS)


HEIGHT_FROM_GAEA_EXPR = 'strlen(chs("../_height_file")) > 0 && ch("../height_source") == 0'


def _process_vex(layers=MASK_LAYERS):
    """Per-voxel processing of the imported layers (runs in a Volume Wrangle)."""
    lines = [
        "// Gaea bridge: driven by the asset's parameters.",
        "",
        "// Height: Gaea 0..1 -> Houdini units, only when the height comes from Gaea.",
        'if (chi("../height_source") == 0 && strlen(chs("../_height_file")) > 0'
        ' && chf("../_enc_span") > 0)',
        '    f@height = f@height * chf("../_enc_span") + chf("../_enc_offset");',
    ]
    block = "\n".join([
        "",
        'if (strlen(chs("../_{0}_file")) > 0) {{',
        "    float v = f@{0};",
        '    float peak = chf("../_{0}_peak");',
        '    if (chi("../{0}_normalize") && peak > 0) v /= peak;',
        '    float lo = chf("../{0}_rangemin");',
        '    float hi = max(chf("../{0}_rangemax"), lo + 1e-6);',
        "    v = fit(v, lo, hi, 0, 1);",
        '    v = pow(v, max(chf("../{0}_gamma"), 1e-3));',
        '    if (chi("../{0}_invert")) v = 1 - v;',
        '    f@{0} = v * chf("../{0}_strength");',
        "}}",
    ])
    for layer in layers:
        lines.append(block.format(layer))
    return "\n".join(lines) + "\n"


def _show_mask_vex(layers=MASK_LAYERS):
    """Terrain output preview: the mask chosen in Show Mask goes into "mask"."""
    lines = ['string sel = chs("../view_mask");']
    for layer in layers:
        lines.append('if (sel == "{0}") f@mask = f@{0};'.format(layer))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# Internal network
# --------------------------------------------------------------------------- #

# Parameters of Houdini's own nodes are looked up from candidate names, so a
# renamed parameter in another Houdini version is found or reported clearly.
OPTIONAL_PARMS_MISSING = []


def _setp(node, candidates, value, expression=False, required=True):
    """Set (or put an HScript expression on) the first existing parameter."""
    if isinstance(candidates, str):
        candidates = (candidates,)
    for name in candidates:
        parm = node.parm(name)
        if parm is None:
            continue
        if expression:
            parm.setExpression(value, hou.exprLanguage.Hscript)
        else:
            parm.set(value)
        return parm
    message = "{} has no parameter {} in Houdini {}".format(
        node.type().name(), " / ".join(candidates), hou.applicationVersionString())
    if required:
        raise RuntimeError(message + ". Run tools/houdini_compat_check.py and report "
                           "its output.")
    OPTIONAL_PARMS_MISSING.append(message)
    return None


def _file_node(parent, name, source, layer_type, layer, file_parm=None, channel=None):
    """HeightField File reading the hidden ``_<file_parm>_file`` parameter
    (default: the layer's) into ``layer``; ``channel``: which image channel a
    mask takes (heightfield_file "monoop": red / green / blue / lum)."""
    node = parent.createNode("heightfield_file", name)
    if source is not None:
        node.setInput(0, source)
    _setp(node, ("filename", "file"), 'chs("../_{}_file")'.format(file_parm or layer),
          expression=True)
    _setp(node, "type", layer_type)
    if channel:
        _setp(node, "monoop", channel, required=False)
    # Mask layers must land in a layer named after them.
    _setp(node, ("layer", "layername"), layer, required=layer_type == "mask")
    _setp(node, "layermode", "replace", required=False)
    _setp(node, "doclampmin", 0, required=False)
    _setp(node, "doclampmax", 0, required=False)
    _setp(node, "heightscale", 1.0, required=False)
    # A fixed size at the origin; _to_footprint stretches it over the input.
    _setp(node, "sizemethod", "size", required=False)
    _setp(node, "size", GAEA_FILE_SIZE, required=False)
    return node


# Gaea writes a square image stretched over the whole input terrain. The file
# nodes read it as a GAEA_FILE_SIZE square at the origin; this transform puts it
# over the input's footprint (center and size per axis, set on import), so an
# input off the origin or not square lines up. Older imports without a footprint
# fall back to a centered square of the Houdini width.
GAEA_FILE_SIZE = 1000.0
_FP_SIZE_EXPR = ('if(ch("../_fp_s{0}") > 0, ch("../_fp_s{0}"), '
                 'if(ch("../_houdini_width") > 0, ch("../_houdini_width"), {1}))')


def _to_footprint(subnet, stack, name):
    """Transform the Gaea stack ``stack`` over the input's footprint."""
    xform = subnet.createNode("xform", name)
    xform.setInput(0, stack)
    for axis, expr in (("x", 'ch("../_fp_cx")'), ("y", "0"), ("z", 'ch("../_fp_cz")')):
        _setp(xform, "t" + axis, expr, expression=True)
    for axis in ("x", "z"):
        _setp(xform, "s" + axis, "({}) / {}".format(
            _FP_SIZE_EXPR.format(axis, GAEA_FILE_SIZE), GAEA_FILE_SIZE), expression=True)
    return xform


def _layers_onto(subnet, target, source, name, layers="*"):
    """HeightField Layer: ``source``'s ``layers`` resampled onto ``target``'s
    grid (voxel size, resolution, position), replacing layers of that name."""
    node = subnet.createNode("heightfield_layer", name)
    node.setInput(0, target)
    node.setInput(1, source)
    _setp(node, "mode", "replace")
    _setp(node, "layer", layers)
    return node


def _color_stack(subnet, prefix, file_parm):
    """color_r / color_g / color_b layers of an RGB map (hidden _<file_parm>_file)
    on their own HeightField, placed over the input's footprint."""
    base = _file_node(subnet, prefix + "base", None, "heightfield", "height",
                      file_parm=file_parm, channel="red")
    prev = base
    for channel, layer in COLOR_CHANNEL_LAYERS:
        prev = _file_node(subnet, prefix + layer, prev, "mask", layer,
                          file_parm=file_parm, channel=channel)
    return _to_footprint(subnet, prev, prefix + "to_footprint")


def _switch(parent, name, inputs, index_expr):
    node = parent.createNode("switch", name)
    for i, src in enumerate(inputs):
        node.setInput(i, src)
    _setp(node, "input", "if({}, 1, 0)".format(index_expr), expression=True)
    return node


def _build_network(subnet, layers=MASK_LAYERS, tint=True):
    """Erosion profile: height + one output per mask in ``layers``; ``tint``:
    the Show / Hide Tint branch on the Terrain output."""
    source = subnet.indirectInputs()[0]

    # Gaea's maps on one HeightField: height, then each mask found.
    gaea = _file_node(subnet, "file_height", None, "heightfield", "height")
    for layer in layers:
        file_node = _file_node(subnet, "file_" + layer, gaea, "mask", layer)
        gaea = _switch(subnet, "use_" + layer, (gaea, file_node),
                       _has_layer_expr(layer))
    placed = _to_footprint(subnet, gaea, "gaea_to_footprint")
    # Keep Input Resolution: resample every Gaea layer onto the input
    # HeightField's grid (its voxel size, resolution and position), whatever
    # resolution Gaea built at; the input's own other layers stay.
    on_grid = _layers_onto(subnet, source, placed, "to_input_grid")
    prev = _switch(subnet, "input_grid_switch", (placed, on_grid),
                   'ch("../keep_input_res")')
    # Height Source = Input HeightField: the input's height with Gaea's masks.
    input_height = _layers_onto(subnet, prev, source, "input_height", "height")
    prev = _switch(subnet, "height_source_switch", (input_height, prev),
                   HEIGHT_FROM_GAEA_EXPR)

    raw = subnet.createNode("null", "LAYERS_RAW")
    raw.setInput(0, prev)

    process = subnet.createNode("volumewrangle", "process_layers")
    process.setInput(0, raw)
    _setp(process, "snippet", _process_vex(layers))
    prev = process

    for layer in layers:
        blur = subnet.createNode("heightfield_blur", "blur_" + layer)
        blur.setInput(0, prev)
        _setp(blur, ("layer", "blurlayer"), layer)
        _setp(blur, "radius", 'ch("../{}_blur")'.format(layer), expression=True)
        prev = _switch(subnet, "blur_" + layer + "_switch", (prev, blur),
                       'ch("../{}_blur") > 0 && {}'.format(layer, _has_layer_expr(layer)))
    processed = prev

    def mask_branch(name, vex):
        """Copy a layer into "mask" (VEX), then drop the Gaea mask layers."""
        copy = subnet.createNode("volumewrangle", name + "_to_mask")
        copy.setInput(0, processed)
        _setp(copy, "snippet", vex)
        clean = subnet.createNode("blast", name + "_only")
        clean.setInput(0, copy)
        _setp(clean, "group", EXTRA_LAYERS_GROUP)
        return clean

    # Output 1 - Terrain: height; "mask" shows the Show Mask choice (None = the
    # input's own mask, empty for a Gaea result).
    branches = [("TERRAIN", mask_branch("terrain", _show_mask_vex(layers)))]
    # Outputs 2.. - one per Gaea mask, as "mask" on the same height.
    for layer in layers:
        branches.append((layer.upper(), mask_branch(
            layer, "f@mask = f@{};\n".format(layer))))

    for index, (name, branch) in enumerate(branches):
        # The layers are already on the input's grid (to_input_grid above).
        result = _switch(subnet, name.lower() + "_imported_switch", (source, branch),
                         'ch("../_imported")')
        if index == 0 and tint:
            # Show / Hide Tint: the Terrain output becomes the same colored mesh
            # as the SuperColor bridge's output 1 (polygons + the Tint map as a
            # texture or as Cd); hidden, it stays the plain HeightField.
            tint_stack = _color_stack(subnet, "file_tint_", "tint")
            tint_layers = _layers_onto(subnet, result, tint_stack, "tint_onto_terrain",
                                       COLOR_LAYER_NAMES)
            tint_mesh = _colored_mesh(subnet, result, tint_layers, "tint", "tint_")
            result = _switch(
                subnet, "tint_display_switch", (result, tint_mesh),
                'ch("../_imported") && ch("../show_tint") && '
                'strlen(chs("../_tint_file")) > 0')
        out = subnet.createNode("output", name)
        out.setInput(0, result)
        _setp(out, "outputidx", index)
        if index == 0:
            out.setDisplayFlag(True)
            out.setRenderFlag(True)
    subnet.layoutChildren()


# Color profile: the imported map's channels as HeightField layers (output 2).
COLOR_CHANNEL_LAYERS = (("red", "color_r"), ("green", "color_g"), ("blue", "color_b"))
COLOR_LAYER_NAMES = " ".join(layer for _, layer in COLOR_CHANNEL_LAYERS)
COLOR_FILE_PARM = ghb.COLOR_LAYERS[0]  # "colorize": hidden _colorize_file
COLOR_IMPORTED_EXPR = 'ch("../_imported") && strlen(chs("../_{}_file")) > 0'.format(
    COLOR_FILE_PARM)


def _mesh_density_expr(res_info):
    """Polygons per axis = HeightField voxels per axis * Density; Mesh Resolution
    caps the longer axis, so a 4K terrain doesn't become 16M polygons."""
    return ('min(1, ch("../mesh_res") / max(1, max(detail("../{0}", "resx", 0), '
            'detail("../{0}", "resy", 0))))'.format(res_info))  # HScript max(): 2 args


def _colored_mesh(subnet, source, layered, file_parm, prefix=""):
    """HeightField ``source`` as polygons carrying the color map of the hidden
    ``_<file_parm>_file`` parameter: as a Principled Shader texture (Color Mode
    Texture) or as Cd sampled from ``layered``'s color_r/g/b layers (Point
    Color). Convert HeightField writes uv matching the map written by the
    export, so the texture lands where Gaea computed it. Returns the mesh node;
    ``prefix`` keeps the node names apart when a network has several meshes."""
    res_info = subnet.createNode("attribwrangle", prefix + "res_info")
    res_info.setInput(0, source)
    _setp(res_info, "class", "detail")
    _setp(res_info, "snippet",
          'vector r = volumeres(0, "height");\ni@resx = (int)r.x;\ni@resy = (int)r.y;\n')
    convert = subnet.createNode("convertheightfield", prefix + "to_polygons")
    convert.setInput(0, source)
    _setp(convert, "conversion", "poly")
    _setp(convert, "lod", _mesh_density_expr(res_info.name()), expression=True)

    # The material lives inside the asset: a Principled Shader whose base color
    # is the imported map (a per-build file name, see display_path).
    matnet = subnet.createNode("matnet", prefix + "shader")
    shader = matnet.createNode("principledshader::2.0", file_parm)
    _setp(shader, "basecolor_useTexture", 1)
    _setp(shader, "basecolor_texture", 'chs("../../_{}_file")'.format(file_parm),
          expression=True)
    _setp(shader, "rough", 0.85, required=False)  # matte in the viewport
    _setp(shader, "metallic", 0.0, required=False)
    _setp(shader, "reflect", 0.0, required=False)
    assign = subnet.createNode("material", prefix + "assign_color")
    assign.setInput(0, convert)
    _setp(assign, "shop_materialpath1", "../{}/{}".format(matnet.name(), file_parm))

    # Color Mode "Point Color": Cd sampled from the layers (no material), for
    # viewports/pipelines without textures. HeightField volumes are one voxel
    # thick, so sample at the volumes' own height.
    bake = subnet.createNode("attribwrangle", prefix + "bake_cd")
    bake.setInput(0, convert)
    bake.setInput(1, layered)
    _setp(bake, "class", "point")
    _setp(bake, "snippet", "\n".join([
        "// A HeightField layer is one voxel thick: sample at its own height,",
        "// not the terrain's (the height layer's bounds include the relief).",
        "vector p = @P;",
        'p.y = volumeindextopos(1, "color_r", {0, 0, 0}).y;',
        'v@Cd = set(volumesample(1, "color_r", p), volumesample(1, "color_g", p),',
        '           volumesample(1, "color_b", p));', ""]))
    return _switch(subnet, prefix + "color_mode_switch", (assign, bake),
                   'strcmp(chs("../color_mode"), "cd") == 0')


def _build_color_network(subnet):
    source = subnet.indirectInputs()[0]

    # Output 2 - the input HeightField plus color_r / color_g / color_b layers,
    # the map placed over the input's footprint and resampled onto its grid.
    stack = _color_stack(subnet, "file_", COLOR_FILE_PARM)
    prev = _layers_onto(subnet, source, stack, "color_onto_input", COLOR_LAYER_NAMES)
    layered = _switch(subnet, "layers_imported_switch", (source, prev),
                      COLOR_IMPORTED_EXPR)
    out_hf = subnet.createNode("output", "HEIGHTFIELD")
    out_hf.setInput(0, layered)
    _setp(out_hf, "outputidx", 1)

    # Output 1 - the input HeightField as polygons with the color map; before
    # the import, the bare polygons.
    colored = _colored_mesh(subnet, source, prev, COLOR_FILE_PARM)
    shown = _switch(subnet, "mesh_imported_switch",
                    (subnet.node("to_polygons"), colored), COLOR_IMPORTED_EXPR)
    out_mesh = subnet.createNode("output", "MESH")
    out_mesh.setInput(0, shown)
    _setp(out_mesh, "outputidx", 0)
    out_mesh.setDisplayFlag(True)
    out_mesh.setRenderFlag(True)
    subnet.layoutChildren()


# --------------------------------------------------------------------------- #
# Parameter interface
# --------------------------------------------------------------------------- #

def _hidden(template):
    template.hide(True)
    return template


def _button(name, label, callback, help_text=None):
    return hou.ButtonParmTemplate(name, label, script_callback=callback,
                                  script_callback_language=hou.scriptLanguage.Python,
                                  help=help_text)


def _mask_folder(layer, label, help_text):
    folder = hou.FolderParmTemplate(layer + "_folder", label,
                                    folder_type=hou.folderType.Collapsible)

    def add(template):
        if not template.help():
            template.setHelp(help_text)
        folder.addParmTemplate(template)

    add(hou.ToggleParmTemplate(
        layer + "_normalize", "Normalize", default_value=True,
        help="Divide by the layer's peak so it spans 0..1. Gaea writes some masks "
             "with tiny values (wear ~0.05)."))
    add(hou.FloatParmTemplate(
        layer + "_range", "Input Range", 2, default_value=(0.0, 1.0),
        min=0.0, max=1.0, naming_scheme=hou.parmNamingScheme.MinMax,
        help="Values at or below Min become 0, at or above Max become 1. Raise Min to "
             "cut faint areas, lower Max to boost weak ones."))
    add(hou.FloatParmTemplate(
        layer + "_gamma", "Gamma", 1, default_value=(1.0,), min=0.1, max=4.0,
        help="< 1 widens the mask, > 1 tightens it to the strongest areas."))
    add(hou.ToggleParmTemplate(layer + "_invert", "Invert", default_value=False))
    add(hou.FloatParmTemplate(
        layer + "_strength", "Strength", 1, default_value=(1.0,), min=0.0, max=2.0,
        help="Final multiplier."))
    add(hou.FloatParmTemplate(
        layer + "_blur", "Blur Radius", 1, default_value=(0.0,), min=0.0, max=50.0,
        help="Smooth the final mask (HeightField Blur radius, scene units). 0 = off."))
    return folder


# Menu labels Gaea writes differently from its tokens.
ENUM_LABELS = {"Riversx2": "Rivers x2", "Riversx4": "Rivers x4",
               "Floodingx2": "Flooding x2", "Flooding_x4": "Flooding x4"}


def _enum_label(token):
    """"ErosionStrength" -> "Erosion Strength"; capitals in a row stay
    together ("CLUT", "SatMaps" -> "Sat Maps"); "Natural2" -> "Natural 2"."""
    if token in ENUM_LABELS:
        return ENUM_LABELS[token]
    return "".join(" " + c if i and ((c.isupper() and token[i - 1].islower())
                                     or (c.isdigit() and token[i - 1].isalpha())) else c
                   for i, c in enumerate(token))


# Layout of a kind's parameters, after Gaea's own panel: enums shown as a row
# of buttons, enums without a label (Gaea's HorizontalListNoLabel), values that
# share a line with the next one, and values Gaea shows only in some modes.
PANEL_STRIPS = {"Colorize": ("Mode", "TextureSource", "Style", "Mask", "Enhance"),
                "Dunes": ("SandInMode",),
                "Glaciation": ("Mode", "Direction", "Quality"),
                "Fracture": ("Shape", "Space"), "Outcrops": ("Type",),
                "RockNoise": ("Style",), "Rockscape": ("Clusters", "Relief")}
PANEL_NO_LABEL = {"Colorize": ("Mode", "Style"), "Glaciation": ("Mode",)}
PANEL_JOIN_NEXT = {"Colorize": ("Bias", "Scale", "Offset", "HeightRange", "SlopeRange",
                                "WarpSize", "Influence")}
# Button strips hold the item's index, not its token: conditions compare indices.
def _item(values, token):
    return values.index(token)


_COLORIZE_MODE = ghb.COLORIZE_MODES
_QUICK_MASK_ONLY = "{{ ero_Mask != {} }}".format(_item(ghb.COLORIZE_MASKS, "Quick"))
_PALETTE_MODES_ONLY = "{{ ero_Mode != {} ero_Mode != {} }}".format(
    _item(_COLORIZE_MODE, "CLUT"), _item(_COLORIZE_MODE, "SatMaps"))
# Gaea's Colorize.UpdateUI: these three show in the palette modes with a
# Natural style only (Style != Default).
_NATURAL_STYLE_ONLY = "{{ ero_Style == {} }} {}".format(
    _item(ghb.COLORIZE_STYLES, "Default"), _PALETTE_MODES_ONLY)
PANEL_HIDE_WHEN = {"Colorize": {
    "Scale": _NATURAL_STYLE_ONLY, "Offset": _NATURAL_STYLE_ONLY,
    "Chaos": _NATURAL_STYLE_ONLY,
    "Swatch": "{{ ero_Mode != {} }}".format(_item(_COLORIZE_MODE, "Flat")),
    "CLUT": _PALETTE_MODES_ONLY,
    "HeightRange": _QUICK_MASK_ONLY, "HeightFalloff": _QUICK_MASK_ONLY,
    "SlopeRange": _QUICK_MASK_ONLY, "SlopeFalloff": _QUICK_MASK_ONLY,
    "WarpSize": _QUICK_MASK_ONLY, "WarpStrength": _QUICK_MASK_ONLY,
}}


def _glaciation_hide(*modes):
    """Hide a Glaciation value unless Mode is one of ``modes``."""
    return "{ " + " ".join("ero_Mode != {}".format(_item(ghb.GLACIATION_MODES, mode))
                           for mode in modes) + " }"


# Glaciation.UpdateUI: three groups by Mode; Direction in Glaciation and Crumble.
PANEL_HIDE_WHEN["Glaciation"] = dict(
    [(name, _glaciation_hide("Glaciation")) for name in ("Strength", "Scale", "Depth")]
    + [(name, _glaciation_hide("Crumble")) for name in (
        "Duration", "CrumbleStrength", "Coverage", "Horizontal", "Vertical",
        "RockHardness", "Edge", "Downcutting", "CrumbleDepth")]
    + [("Direction", _glaciation_hide("Glaciation", "Crumble"))]
    + [(name, _glaciation_hide("FlowLines")) for name in (
        "Impact", "Width", "FlowDepth", "FlowDowncutting", "Quality", "SmoothEdges")])


# Values Gaea greys out because the bridge leaves the port they act on empty.
PANEL_DISABLED = {"Dunes": {
    "Emission": "Works only with the Dunes Emitter port connected in the project "
                "(the bridge leaves it empty).",
    "Removal": "Works only with the Dunes Removal port connected in the project "
               "(the bridge leaves it empty).",
}}


def _apply_panel_layout(node_kind, name, template):
    note = PANEL_DISABLED.get(node_kind, {}).get(name)
    if note:
        template.setConditional(hou.parmCondType.DisableWhen, "{ 1 == 1 }")
        template.setHelp((template.help() + " " + note).strip())
    if name in PANEL_NO_LABEL.get(node_kind, ()):
        template.hideLabel(True)
    if name in PANEL_JOIN_NEXT.get(node_kind, ()):
        template.setJoinWithNext(True)
    hide = PANEL_HIDE_WHEN.get(node_kind, {}).get(name)
    if hide:
        template.setConditional(hou.parmCondType.HideWhen, hide)
    return template


def _erosion_parm(node_kind, name, label, kind, default, low, high):
    parm_name = ghb.EROSION_PARM_PREFIX + name
    gaea_node, gaea_name = node_kind, name
    for companion, prefix, _ in ghb.COMPANION_NODES.get(node_kind, ()):
        if name.startswith(prefix):  # Combine_Ratio: Combine's 'Ratio'
            gaea_node, gaea_name = companion, name[len(prefix):]
    help_text = "Gaea {} '{}' (default {}).".format(gaea_node, gaea_name, default)
    # Every value triggers Auto Build on Change (if it's on); Colorize's also
    # refresh the palette preview.
    callback = dict(script_callback=(COLORIZE_CHANGED_CALLBACK if node_kind == "Colorize"
                                     else EROSION_CHANGED_CALLBACK),
                    script_callback_language=hou.scriptLanguage.Python)
    if kind == "float2":
        return hou.FloatParmTemplate(
            parm_name, label, 2, default_value=tuple(float(v) for v in default),
            min=low, max=high, min_is_strict=True, max_is_strict=True,
            naming_scheme=hou.parmNamingScheme.MinMax, help=help_text, **callback)
    if kind == "color":
        return hou.FloatParmTemplate(
            parm_name, label, 3, default_value=tuple(float(v) for v in default),
            min=0.0, max=1.0, look=hou.parmLook.ColorSquare,
            naming_scheme=hou.parmNamingScheme.RGBA, help=help_text, **callback)
    if kind == "choice":
        # Text with the values seen so far as a menu; empty = the project's own.
        menu = dict(menu_items=tuple(low), menu_labels=tuple(_enum_label(v) for v in low),
                    menu_type=hou.menuType.StringReplace) if low else {}
        return hou.StringParmTemplate(
            parm_name, label, 1, default_value=(str(default),),
            help=help_text + " Empty: the value saved in the project.", **menu,
            **callback)
    if kind == "enum":
        return hou.MenuParmTemplate(
            parm_name, label, tuple(low), menu_labels=tuple(_enum_label(v) for v in low),
            default_value=list(low).index(default), help=help_text,
            is_button_strip=name in PANEL_STRIPS.get(node_kind, ()), **callback)
    if kind == "bool":
        return hou.ToggleParmTemplate(parm_name, label, default_value=bool(default),
                                      help=help_text, **callback)
    if kind == "int":
        return hou.IntParmTemplate(parm_name, label, 1, default_value=(int(default),),
                                   min=low, max=high, min_is_strict=True,
                                   max_is_strict=True, help=help_text, **callback)
    return hou.FloatParmTemplate(parm_name, label, 1, default_value=(float(default),),
                                 min=low, max=high, min_is_strict=True,
                                 max_is_strict=True, help=help_text, **callback)


# While a build started by Auto Build on Change or Build Chain runs, every
# parameter is disabled through this condition, except the Cancel buttons.
LOCK_CONDITION = "{ _locked == 1 }"
# Each tab with actions has the same row: Build | Build Chain | Cancel + Status.
# Suffixes keep the parameter names of earlier versions (run_cycle_erosion, ...).
ACTION_SUFFIXES = ("", "_erosion", "_tint", "_color")
NEVER_LOCKED = tuple("cancel_build" + suffix for suffix in ACTION_SUFFIXES)


def _action_row(suffix=""):
    """Build | Build Chain | Cancel on one line, with the Status field below."""
    build = _button(
        "run_cycle" + suffix, "Build", CYCLE_CALLBACK,
        "Export > Build > Import: export the input, build the Gaea project with "
        "Gaea.Swarm.exe in the background (no Gaea window), import the result. "
        "Unchanged input and settings: the last result is imported at once.")
    chain = _button(
        "build_chain" + suffix, "Build Chain", CHAIN_CALLBACK,
        "Build every Gaea bridge node above this one, in order (each exports the "
        "result of the ones before it), then this one. Unchanged nodes come "
        "straight from their cache. The nodes are locked until the chain ends; "
        "Cancel on any of them stops it.")
    cancel = _button("cancel_build" + suffix, "Cancel", CANCEL_CALLBACK,
                     "Stop the running build (or Build Chain) and unlock the node.")
    build.setJoinWithNext(True)
    chain.setJoinWithNext(True)
    return [build, chain, cancel, _status_parm("_status" + suffix)]


def _with_lock(template):
    """Add the lock condition to a parameter template (recursing into folders)."""
    if template.type() == hou.parmTemplateType.Folder:
        template.setParmTemplates([_with_lock(t) for t in template.parmTemplates()])
        return template
    if template.isHidden() or template.name() in NEVER_LOCKED:
        return template
    current = template.conditionals().get(hou.parmCondType.DisableWhen, "")
    template.setConditional(hou.parmCondType.DisableWhen,
                            (current + " " + LOCK_CONDITION).strip())
    return template


def _status_parm(name):
    status = hou.StringParmTemplate(name, "Status", 1, default_value=("",))
    status.setConditional(hou.parmCondType.DisableWhen, "{ 1 == 1 }")  # read-only
    return status


def _erosion_tab(node_kind):
    """Parameters of the project's Gaea node (``node_kind``: "Erosion2",
    "Erosion", "Colorize", "Thermal2" ...), shown in template mode. The
    parameter names stay the erosion ones (use_template, ero_*) for every kind."""
    title = "Erosion" if node_kind in EROSION_TAB_KINDS else node_kind
    tab = hou.FolderParmTemplate("erosion_tab", title, folder_type=hou.folderType.Tabs)
    # Same actions and status as on the Bridge tab, so the loop "tweak -> rebuild"
    # never leaves this tab.
    for template in _action_row("_erosion"):
        tab.addParmTemplate(template)
    tab.addParmTemplate(hou.ToggleParmTemplate(
        "auto_rebuild", "Auto Build on Change", default_value=False,
        help="Run Build automatically whenever a {} value changes (once you stop "
             "changing it). While it runs, the whole node is locked until the result "
             "is imported; Cancel unlocks it. Needs Use {} Template.".format(
                 node_kind, title)))
    tab.addParmTemplate(hou.ToggleParmTemplate(
        "use_template", "Use {} Template".format(title),
        default_value=False, script_callback=TEMPLATE_CALLBACK,
        script_callback_language=hou.scriptLanguage.Python,
        help="The Gaea Project is a template whose {0} node feeds the Export "
             "nodes. Build in Gaea then builds a copy of it with the values below; "
             "the original project is not changed. Builds in the Gaea GUI (F8) "
             "don't see these values.".format(node_kind)))
    hidden = "{ use_template == 0 }"

    node_name = hou.StringParmTemplate(
        "erosion_node", "{} Node".format(title), 1,
        default_value=("",),
        help="Name of the {0} node to drive. Empty = the only {0} in the "
             "project.".format(node_kind))
    node_name.setConditional(hou.parmCondType.HideWhen, hidden)
    tab.addParmTemplate(node_name)
    for name, label, callback, help_text in (
            ("read_template", "Read from Project", READ_TEMPLATE_CALLBACK,
             "Load the {} values saved in the Gaea project.".format(node_kind)),
            ("reset_erosion", "Reset to Gaea Defaults", RESET_EROSION_CALLBACK,
             "Set every value to Gaea's default for {}.".format(node_kind))):
        button = _button(name, label, callback, help_text)
        button.setConditional(hou.parmCondType.HideWhen, hidden)
        tab.addParmTemplate(button)

    folders = {}
    for name, label, group, kind, default, low, high in ghb.erosion_spec(node_kind):
        folder = folders.get(group)
        if folder is None:
            folder = hou.FolderParmTemplate(
                "ero_" + group.lower().replace(" ", "_"), group,
                folder_type=hou.folderType.Collapsible)
            folder.setConditional(hou.parmCondType.HideWhen, hidden)
            folders[group] = folder
        template = _apply_panel_layout(
            node_kind, name, _erosion_parm(node_kind, name, label, kind, default, low, high))
        # Gaea's own greying-out of dependent values.
        if group == "Orographic Influence" and name != "Enable":  # Erosion2
            off = "{ ero_Enable == 0 }"
            if name == "Direction":
                off += " { ero_DirectionalPrecipitation == 0 }"
            template.setConditional(hou.parmCondType.DisableWhen, off)
        if group == "Selective Processing" and name != "AreaEffect":  # Erosion
            template.setConditional(hou.parmCondType.DisableWhen,
                                    "{ ero_AreaEffect == None }")
        folder.addParmTemplate(template)
        if node_kind == "Colorize" and name == "CLUT":
            # The gradient list of Gaea's panel: a picker window, the chosen
            # palette as a ramp; shown where Palette Id is (CLUT / Sat Maps).
            shown_with = PANEL_HIDE_WHEN["Colorize"]["CLUT"]
            choose = _button(
                "choose_palette", "Choose Palette...", CHOOSE_PALETTE_CALLBACK,
                "Open a window with every palette of Gaea's library as a thumbnail "
                "(filter by kind, search by number); a click sets Palette Id here "
                "(Auto Build on Change applies).")
            choose.setJoinWithNext(True)
            refresh = _button(
                "refresh_palette", "Refresh Preview", PALETTE_PREVIEW_CALLBACK,
                "Re-read the palette (after setting Gaea Exe).")
            preview = hou.RampParmTemplate(
                ghb.PALETTE_PREVIEW_PARM, "Palette Preview", hou.rampParmType.Color,
                default_value=2, color_type=hou.colorType.RGB,
                help="The chosen palette (Palette Id, Reverse), read from Gaea's "
                     "Resources/Color/Gradients.json next to Gaea Exe. Preview only: "
                     "edits here change nothing; Gaea applies Range and Bias on top.")
            preview.setConditional(hou.parmCondType.DisableWhen, "{ 1 == 1 }")
            info = hou.StringParmTemplate(ghb.PALETTE_INFO_PARM, "Palette Info", 1,
                                          default_value=("",))
            info.setConditional(hou.parmCondType.DisableWhen, "{ 1 == 1 }")
            for extra in (choose, refresh, preview, info):
                extra.setConditional(hou.parmCondType.HideWhen, shown_with)
                folder.addParmTemplate(extra)
    for folder in folders.values():
        tab.addParmTemplate(folder)
    return tab


def _tint_tab():
    """Build Tint toggle and the tint display button. The Tint settings
    themselves are the Gaea project's own."""
    tab = hou.FolderParmTemplate("tint_tab", "Tint", folder_type=hou.folderType.Tabs)
    for template in _action_row("_tint"):
        tab.addParmTemplate(template)
    tab.addParmTemplate(hou.ToggleParmTemplate(
        "build_tint", "Build Tint", default_value=False,
        script_callback=EROSION_CHANGED_CALLBACK,
        script_callback_language=hou.scriptLanguage.Python,
        help="Build the Tint color map too (the Export node output_tint_combine, "
             "with the Tint settings saved in the project). Off: that Export and "
             "the nodes feeding only it are left out of the build, so Gaea skips "
             "them. Part of the build cache."))
    # The display state is the hidden show_tint parameter, set only by the button.
    tab.addParmTemplate(_button(
        "toggle_tint", "Show / Hide Tint", TOGGLE_TINT_CALLBACK,
        "Show the built Tint map on the Terrain output: the HeightField becomes "
        "polygons with the map as a texture or as point colors (Color Mode, Mesh "
        "Resolution below); press again to get the plain HeightField back. Showing "
        "re-reads the map, so it is always the last import's."))
    for template in _mesh_display_parms("the Terrain output while the Tint is shown"):
        template.setConditional(hou.parmCondType.DisableWhen, "{ show_tint == 0 }")
        tab.addParmTemplate(template)
    return tab


def _mesh_display_parms(what="output 1"):
    """Color Mode and Mesh Resolution of a colored mesh (see _colored_mesh)."""
    return [
        hou.MenuParmTemplate(
            "color_mode", "Color Mode", ("texture", "cd"),
            menu_labels=("Texture (material)", "Point Color (Cd)"), default_value=0,
            help="How {} carries the color map. Texture: a Principled Shader "
                 "inside the node with the map as base color (sharp at any mesh "
                 "resolution; needs the viewport's materials/textures on). Point "
                 "Color: Cd sampled per point from the map (no material; detail "
                 "limited by Mesh Resolution; also what most exporters and other "
                 "DCCs pick up).".format(what)),
        hou.IntParmTemplate(
            "mesh_res", "Mesh Resolution", 1, default_value=(1024,), min=32, max=8192,
            min_is_strict=True,
            help="Polygons along the longer side of {} (the colored mesh). The "
                 "HeightField's own voxel count is the ceiling: 1024 on a 4K terrain "
                 "keeps every 4th voxel (~1M quads); 4096 = full detail (~16M quads, "
                 "slow).".format(what))]


def _color_tab():
    """Color profile: the mesh density and the import status."""
    tab = hou.FolderParmTemplate("color_tab", "Color", folder_type=hou.folderType.Tabs)
    for template in _action_row("_color"):
        tab.addParmTemplate(template)
    for template in _mesh_display_parms("output 1"):
        tab.addParmTemplate(template)
    return tab


def _build_parm_template_group(node_kind="Erosion2"):
    profile = ASSETS[node_kind]["profile"]
    g = hou.ParmTemplateGroup()

    # --- Bridge tab ---------------------------------------------------- #
    bridge = hou.FolderParmTemplate("bridge_tab", "Bridge",
                                    folder_type=hou.folderType.Tabs)
    # Main actions first: what is pressed all the time.
    for template in _action_row(""):
        bridge.addParmTemplate(template)
    bridge.addParmTemplate(hou.SeparatorParmTemplate("bridge_sep1"))

    # Resolution: what decides speed vs. detail.
    bridge.addParmTemplate(hou.MenuParmTemplate(
        "downsample", "Export Resolution", ("1", "2", "3", "4"),
        menu_labels=("Full", "1/2", "1/3", "1/4"), default_value=0,
        help="Export resolution relative to the input HeightField. The terrain keeps "
             "its size; only the pixel count drops (1/2 = half the voxels per axis)."))
    build_res = hou.MenuParmTemplate(
        "build_resolution", "Build Resolution",
        ("0", "512", "1024", "2048", "4096", "8192", "16384"),
        menu_labels=("From Project", "512", "1K", "2K", "4K", "8K", "16K"),
        default_value=0,
        help="Resolution Gaea builds at (Swarm --resolution). From Project = the "
             "project's Terrain Definition. Lower = faster previews.")
    build_res.setJoinWithNext(True)
    bridge.addParmTemplate(build_res)
    bridge.addParmTemplate(_button(
        "apply_resolution", "Apply to Chain", APPLY_RESOLUTION_CALLBACK,
        "Give every Gaea bridge node above this one (the nodes Build Chain builds) "
        "this node's Export Resolution and Build Resolution, in one undo step. "
        "Export Resolution stays relative to each node's own input."))
    mask_layer = hou.StringParmTemplate(
        "mask_input_layer", "Mask Input Layer", 1, default_value=("auto",),
        menu_items=("auto", "mask", "height", "flow", "wear", "sediment", "sand"),
        menu_labels=("Auto", "mask", "height", "flow", "wear", "sediment", "sand"),
        menu_type=hou.menuType.StringReplace,
        help="Which layer of the second input (Mask) goes to Gaea. Auto: 'mask' if "
             "it has values, else 'height' stretched to 0..1 (a noise HeightField "
             "works as a mask), else the only volume. Plain geometry (no volumes) "
             "becomes a mask with Mask by Object. Without a second input the mask "
             "is white everywhere.")
    if ASSETS[node_kind]["profile"] == "color":
        mask_layer.setLabel("Texture Guide Layer")
        mask_layer.setHelp(
            "Which layer of the second input goes to Colorize's Texture port (Tex "
            "Guide): 'mask' of another bridge's output (Dunes Sand, Erosion Flow...), "
            "a layer by name, or a Houdini HeightField / noise (Auto: 'mask' if it has "
            "values, else 'height' stretched to 0..1). Without a second input the "
            "port is left empty, as in Gaea.")
    if _has_mask_input(node_kind):
        bridge.addParmTemplate(mask_layer)

    # Building in the Gaea window instead of Swarm: rarely needed, folded away.
    gui = hou.FolderParmTemplate("gui_workflow", "Gaea GUI Workflow",
                                 folder_type=hou.folderType.Collapsible)
    export = _button("export", "Export", EXPORT_CALLBACK,
                     "Write the input (and mask) for Gaea without building.")
    open_gaea = _button("open_gaea", "Open in Gaea", OPEN_CALLBACK,
                        "Open the Gaea Project in the Gaea window; build there with "
                        "F8.")
    do_import = _button("do_import", "Import", IMPORT_CALLBACK,
                        "Load the maps Gaea last wrote to the output folder.")
    export.setJoinWithNext(True)
    open_gaea.setJoinWithNext(True)
    for template in (export, open_gaea, do_import):
        gui.addParmTemplate(template)
    gui.addParmTemplate(hou.ToggleParmTemplate(
        "auto_import", "Auto Import (Gaea GUI builds)", default_value=False,
        script_callback=AUTO_IMPORT_CALLBACK,
        script_callback_language=hou.scriptLanguage.Python,
        help="Watch the output folder and import automatically when a build made in "
             "the Gaea GUI (F8) writes new files (checked every second; imports once "
             "the files stop changing). Stays on when the scene is reopened."))
    bridge.addParmTemplate(gui)

    advanced = hou.FolderParmTemplate("build_options", "Advanced",
                                      folder_type=hou.folderType.Collapsible)
    advanced.addParmTemplate(hou.ToggleParmTemplate(
        "ignore_cache", "Ignore Gaea Baked Nodes", default_value=False,
        help="Swarm --ignorecache: also rebuild nodes baked inside the Gaea project."))
    advanced.addParmTemplate(hou.ToggleParmTemplate(
        "show_console", "Show Build Window", default_value=False,
        help="Show Swarm's console window during the build (for diagnostics)."))
    bridge.addParmTemplate(advanced)

    bridge.addParmTemplate(hou.SeparatorParmTemplate("bridge_sep2"))
    clear_unused = _button(
        "clear_unused_caches", "Clear Unused", CLEAR_UNUSED_CALLBACK,
        "Delete the bridge folders next to this node's Bridge Dir (by default "
        "C:/Temp/gh_bridge/<node name>) that no bridge node of this scene uses: "
        "nodes deleted or renamed. The scene's nodes keep their caches. Only files "
        "the bridge writes are deleted, then the emptied folders. Lists them and "
        "asks first.")
    clear_unused.setJoinWithNext(True)
    bridge.addParmTemplate(clear_unused)
    bridge.addParmTemplate(_button(
        "clear_all_caches", "Clear All", CLEAR_ALL_CALLBACK,
        "Delete every bridge folder next to this node's Bridge Dir: all bridge "
        "nodes of the scene (their imports are cleared; the next Build starts from "
        "scratch) and the folders left by deleted or renamed ones. Only files the "
        "bridge writes are deleted, then the emptied folders. Lists them and asks "
        "first."))
    g.append(bridge)

    g.append(_erosion_tab(node_kind))
    if profile == "color":
        g.append(_color_tab())
    else:
        if _has_tint(node_kind):
            g.append(_tint_tab())
        g.append(_layers_tab(node_kind))

    g.append(_paths_tab(node_kind))

    # --- Hidden state written by Import ------------------------------- #
    g.append(_hidden(hou.ToggleParmTemplate("_imported", "Imported",
                                            default_value=False)))
    g.append(_hidden(hou.StringParmTemplate("_import_stamp", "Import stamp", 1,
                                            default_value=("",))))
    g.append(_hidden(hou.ToggleParmTemplate("_ero_loaded", "Template values loaded",
                                            default_value=False)))
    # Which Gaea node this HDA drives (fixed per asset).
    g.append(_hidden(hou.StringParmTemplate("erosion_kind", "Gaea node kind", 1,
                                            default_value=(node_kind,))))
    g.append(_hidden(hou.FloatParmTemplate("_houdini_width", "_houdini_width", 1,
                                           default_value=(0.0,))))
    g.append(_hidden(hou.ToggleParmTemplate("_locked", "Locked during auto build",
                                            default_value=False)))
    # The input's footprint (center x/z, size x/z), set on import.
    for name in ghb.FOOTPRINT_PARMS:
        g.append(_hidden(hou.FloatParmTemplate(name, name, 1, default_value=(0.0,))))
    if profile == "color":
        for layer in ghb.COLOR_LAYERS:
            g.append(_hidden(hou.StringParmTemplate(
                "_{}_file".format(layer), layer + " file", 1, default_value=("",))))
    else:
        if _has_tint(node_kind):
            g.append(_hidden(hou.StringParmTemplate("_tint_file", "Tint map", 1,
                                                    default_value=("",))))
            # Tint display state, set only by Show / Hide Tint.
            g.append(_hidden(hou.ToggleParmTemplate("show_tint", "Tint shown",
                                                    default_value=False)))
        for layer in ("height",) + _mask_layers(node_kind):
            g.append(_hidden(hou.StringParmTemplate(
                "_{}_file".format(layer), layer + " file", 1, default_value=("",))))
        for layer in _mask_layers(node_kind):
            g.append(_hidden(hou.FloatParmTemplate(
                "_{}_peak".format(layer), layer + " peak", 1, default_value=(0.0,))))
        for name in ("_enc_span", "_enc_offset"):
            g.append(_hidden(hou.FloatParmTemplate(name, name, 1, default_value=(0.0,))))

    return hou.ParmTemplateGroup([_with_lock(t) for t in g.entries()])


def _layers_tab(node_kind="Erosion2"):
    masks = _mask_layers(node_kind)
    labels = tuple(_mask_label(node_kind, layer) for layer in masks)
    layers = hou.FolderParmTemplate("layers_tab", "Gaea Layers",
                                    folder_type=hou.folderType.Tabs)
    height_source = hou.MenuParmTemplate(
        "height_source", "Height", ("gaea", "input"),
        menu_labels=("Gaea Result", "Input HeightField"), default_value=0,
        help="Gaea Result: the eroded terrain from Gaea. Input HeightField: keep the "
             "original height and only add the Gaea masks to it.")
    view_mask = hou.MenuParmTemplate(
        "view_mask", "Show Mask", ("none",) + masks,
        menu_labels=("None",) + labels, default_value=0,
        help="Preview on the Terrain output: put this mask into its 'mask' layer so "
             "it shows in red on the terrain. Set back to None before using the "
             "Terrain output downstream, or HeightField nodes will use that mask. "
             "Each mask always has its own output ({}).".format(", ".join(labels)))
    if not masks:
        # A height-only node (Craggy): both make no sense, but the network
        # inside the asset reads them, so they stay as hidden defaults.
        height_source.hide(True)
        view_mask.hide(True)
    layers.addParmTemplate(height_source)
    layers.addParmTemplate(hou.ToggleParmTemplate(
        "keep_input_res", "Keep Input Resolution", default_value=True,
        help="Resample every output onto the input HeightField's grid (HeightField "
             "Layer, Replace), so it keeps the input's voxel size and resolution. "
             "Off: outputs keep the resolution Gaea built at."))
    layers.addParmTemplate(view_mask)
    for layer in masks:
        _, gaea_port, what = MASK_INFO[layer]
        layers.addParmTemplate(_mask_folder(
            layer, _mask_label(node_kind, layer),
            "{} ({} {}).".format(what.rstrip("."), node_kind, gaea_port)))
    return layers


def _paths_tab(node_kind):
    paths = hou.FolderParmTemplate("paths_tab", "Paths",
                                   folder_type=hou.folderType.Tabs)
    paths.addParmTemplate(hou.StringParmTemplate(
        "bridge_dir", "Bridge Dir", 1, default_value=("C:/Temp/gh_bridge/$OS",),
        string_type=hou.stringParmType.FileReference,
        file_type=hou.fileType.Directory,
        help="Working folder exchanged with Gaea. $OS = this node's name, so every "
             "bridge node gets its own folder and they never overwrite each other. "
             "The build copy points the project's File and Export nodes here."))
    shared = dict(script_callback=SHARED_PATHS_CALLBACK,
                  script_callback_language=hou.scriptLanguage.Python)
    shared_note = (" Shared: set it on one bridge node and every node whose field "
                   "is empty uses it.")
    paths.addParmTemplate(hou.StringParmTemplate(
        "gaea_project", "Gaea Project (.terrain)", 1, default_value=("",),
        string_type=hou.stringParmType.FileReference,
        help="Empty = found automatically: {0}.terrain, else any project with a {1} "
             "node, in the scene folder ($HIP) or next to houdini_gaea_bridge.py "
             "(subfolders included). Set it to use a specific project.".format(
                 node_kind.lower(), node_kind)))
    paths.addParmTemplate(hou.StringParmTemplate(
        "gaea_exe", "Gaea Exe", 1, default_value=("",),
        string_type=hou.stringParmType.FileReference,
        help="Gaea.exe (Gaea.Swarm.exe is expected next to it)." + shared_note,
        **shared))
    paths.addParmTemplate(hou.StringParmTemplate(
        "gaea_swarm", "Gaea Swarm Exe", 1, default_value=("",),
        string_type=hou.stringParmType.FileReference,
        help="Gaea's command-line builder. Empty = Gaea.Swarm.exe next to Gaea Exe."
             + shared_note, **shared))
    paths.addParmTemplate(_button(
        "check_paths", "Check Paths", CHECK_PATHS_CALLBACK,
        "Show the paths this node will use (shared ones and the auto-found "
        "project), and which are missing."))
    paths.addParmTemplate(_status_parm("_status_paths"))
    # Read from the project; only for projects whose size can't be read.
    world = hou.FolderParmTemplate("world_override", "World Size Override",
                                   folder_type=hou.folderType.Collapsible)
    world.addParmTemplate(hou.FloatParmTemplate(
        "gaea_width", "Gaea Width (m)", 1, default_value=(0.0,), min=0.0, max=20000.0,
        help="Gaea Terrain Definition > Scale. 0 = read from the .terrain project."))
    world.addParmTemplate(hou.FloatParmTemplate(
        "gaea_height", "Gaea Height (m)", 1, default_value=(0.0,), min=0.0,
        max=10000.0,
        help="Gaea Terrain Definition > Height. 0 = read from the .terrain project."))
    paths.addParmTemplate(world)
    return paths


def _set_io_labels(definition, inputs, outputs):
    """Write input/output labels into the asset's DialogScript section."""
    section = definition.sections()["DialogScript"]
    lines = [line for line in section.contents().splitlines()
             if not line.strip().startswith(("inputlabel", "outputlabel"))]
    labels = ["    inputlabel\t{}\t\"{}\"".format(i + 1, text)
              for i, text in enumerate(inputs)]
    labels += ["    outputlabel\t{}\t\"{}\"".format(i + 1, text)
               for i, text in enumerate(outputs)]
    for i, line in enumerate(lines):
        if line.strip().startswith("label"):
            lines[i + 1:i + 1] = labels
            break
    section.setContents("\n".join(lines) + "\n")


def build(install_dir=None, node_kind="Erosion2"):
    """Create, define and install the HDA for one Gaea erosion node kind
    ("Erosion2" or "Erosion"). Returns the path to the .hda file."""
    asset_info = ASSETS[node_kind]
    type_name, label = asset_info["type_name"], asset_info["label"]
    color = asset_info["profile"] == "color"
    del OPTIONAL_PARMS_MISSING[:]
    obj = hou.node("/obj")
    container = obj.createNode("geo", "GHBRIDGE_TEMP_BUILD")
    try:
        subnet = container.createNode("subnet", type_name)
        # Give the subnet the interface first so the "../parm" expressions inside
        # resolve while the network is built.
        subnet.setParmTemplateGroup(_build_parm_template_group(node_kind))
        if color:
            _build_color_network(subnet)
        else:
            _build_network(subnet, _mask_layers(node_kind), tint=_has_tint(node_kind))

        if install_dir is None:
            install_dir = os.path.join(
                hou.text.expandString("$HOUDINI_USER_PREF_DIR"), "otls")
        os.makedirs(install_dir, exist_ok=True)
        hda_path = os.path.join(install_dir, type_name + ".hda")

        asset = subnet.createDigitalAsset(
            name=type_name,
            hda_file_name=hda_path,
            description=label,
            min_num_inputs=1,
            # 1: terrain, 2: optional mask, 3+: the kind's extra masks (Thermal2:
            # Sediment Removal)
            max_num_inputs=(2 if _has_mask_input(node_kind) else 1)
            + len(ghb.extra_mask_inputs(node_kind)),
            ignore_external_references=True,
        )

        definition = asset.type().definition()
        definition.setParmTemplateGroup(_build_parm_template_group(node_kind))
        inputs = _input_labels(node_kind, color)
        if color:
            outputs = ("Colored Mesh", "HeightField + color_r/g/b")
        else:
            outputs = ("Terrain",) + tuple(_mask_label(node_kind, l)
                                           for l in _mask_layers(node_kind))
        definition.setMaxNumOutputs(len(outputs))
        _set_io_labels(definition, inputs=inputs, outputs=outputs)
        scripts = [("OnLoaded", ON_LOADED_SCRIPT), ("OnDeleted", ON_DELETED_SCRIPT)]
        if asset_info["node_name"]:
            scripts.insert(0, ("OnCreated", _on_created_script(asset_info)))
        for section, script in scripts:
            definition.addSection(section, script)
            definition.setExtraFileOption(section + "/IsPython", True)

        definition.setComment(
            "GH-Bridge: file-based Gaea<->Houdini bridge (manual GUI build). "
            "Module: {}/houdini_gaea_bridge.py.".format(MODULE_DIR))
        definition.save(hda_path, asset)

        hou.hda.installFile(hda_path)
        print("Installed HDA: {} ({}, Houdini {})".format(
            hda_path, label, hou.applicationVersionString()))
        for message in OPTIONAL_PARMS_MISSING:
            print("  note: {} (optional, skipped)".format(message))
        return hda_path
    finally:
        container.destroy()


def build_all(install_dir=None):
    """Install every bridge: Gaea Erosion2, Erosion, Colorize, Thermal2,
    Wizard2 and Craggy Bridge."""
    return [build(install_dir, node_kind) for node_kind in ASSETS]


if __name__ == "__main__":
    build_all()
