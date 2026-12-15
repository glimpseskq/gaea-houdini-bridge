"""Unit tests for the hou-independent logic of houdini_gaea_bridge.

Run from the project root:

    python -I tests/test_bridge_logic.py

These cover config loading/overrides, path building, the cache signature, manifest
round-trips, is_cache_valid, and cleanup_temp safety. They never import ``hou``.
"""

import os
import sys
import json
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import houdini_gaea_bridge as ghb  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def _write(path, data=b"data"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


class ConfigTests(unittest.TestCase):
    def test_default_paths(self):
        cfg = ghb.BridgeConfig(bridge_dir="/tmp/gh")
        self.assertEqual(cfg.input_path, os.path.join("/tmp/gh", "input_height.exr"))
        self.assertEqual(cfg.output_dir, os.path.join("/tmp/gh", "output"))
        self.assertTrue(cfg.manifest_path.endswith(ghb.MANIFEST_NAME))
        self.assertEqual(
            cfg.output_path("height"),
            os.path.join("/tmp/gh", "output", "output_height.exr"),
        )

    def test_overrides_win_and_ignore_none(self):
        cfg = ghb.BridgeConfig.load(
            path="", overrides={"bridge_dir": "/a", "downsample": None}
        )
        self.assertEqual(cfg.bridge_dir, "/a")
        self.assertEqual(cfg.downsample, 1)  # None override ignored

    def test_from_dict_drops_unknown_keys(self):
        # Also covers old configs that still carry "resolution" / "params".
        cfg = ghb.BridgeConfig.from_dict(
            {"bridge_dir": "/x", "bogus": 1, "resolution": 4096, "params": {}}
        )
        self.assertEqual(cfg.bridge_dir, "/x")

    def test_load_from_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "c.json")
            with open(cfg_path, "w", encoding="utf-8") as handle:
                json.dump({"bridge_dir": "/from/json", "downsample": 2}, handle)
            cfg = ghb.BridgeConfig.load(path=cfg_path)
            self.assertEqual(cfg.bridge_dir, "/from/json")
            self.assertEqual(cfg.downsample, 2)


class DownsampleTests(unittest.TestCase):
    def test_fractions(self):
        self.assertEqual(ghb.downsampled_resolution(500, 500, 1), (500, 500))
        self.assertEqual(ghb.downsampled_resolution(500, 500, 2), (250, 250))
        self.assertEqual(ghb.downsampled_resolution(500, 500, 3), (167, 167))
        self.assertEqual(ghb.downsampled_resolution(500, 300, 4), (125, 75))

    def test_never_below_one_pixel(self):
        self.assertEqual(ghb.downsampled_resolution(2, 1, 4), (1, 1))

    def test_rejects_bad_factor(self):
        for bad in (0, -2, "x", None):
            with self.assertRaises(ValueError):
                ghb.downsampled_resolution(500, 500, bad)

    def test_label(self):
        self.assertEqual(ghb.downsample_label(1), "full")
        self.assertEqual(ghb.downsample_label(3), "1/3")


class SignatureAndCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=self.tmp, downsample=1)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sig(self):
        return ghb.compute_signature(
            self.cfg.input_path, self.cfg.downsample, self.cfg.output_maps,
        )

    def test_signature_changes_with_input(self):
        _write(self.cfg.input_path, b"aaa")
        s1 = self._sig()
        _write(self.cfg.input_path, b"bbb")
        s2 = self._sig()
        self.assertNotEqual(s1, s2)

    def test_signature_changes_with_downsample_and_layers(self):
        _write(self.cfg.input_path, b"aaa")
        base = self._sig()
        self.cfg.downsample = 2
        self.assertNotEqual(base, self._sig())
        self.cfg.downsample = 1
        self.cfg.output_maps = {"height": "output_height.exr"}
        self.assertNotEqual(base, self._sig())

    def test_content_hash_ignores_file_bytes(self):
        # The exported EXR embeds a timestamp, so the export identifies the input
        # by a hash of the heights instead of the file's bytes.
        _write(self.cfg.input_path, b"export 1")
        sig = lambda: ghb.compute_signature(  # noqa: E731
            self.cfg.input_path, 1, self.cfg.output_maps, content_hash="heights-A")
        first = sig()
        _write(self.cfg.input_path, b"export 2, same heights")
        self.assertEqual(first, sig())
        self.assertNotEqual(first, ghb.compute_signature(
            self.cfg.input_path, 1, self.cfg.output_maps, content_hash="heights-B"))

    def test_signature_stable_for_same_input(self):
        _write(self.cfg.input_path, b"aaa")
        self.assertEqual(self._sig(), self._sig())

    def test_manifest_roundtrip(self):
        _write(self.cfg.input_path, b"aaa")
        sig = self._sig()
        ghb.write_manifest(self.cfg, sig)
        manifest = ghb.read_manifest(self.cfg)
        self.assertEqual(manifest["signature"], sig)
        self.assertEqual(manifest["downsample"], 1)
        self.assertIn("height", manifest["output_maps"])

    def test_read_manifest_missing_and_corrupt(self):
        self.assertIsNone(ghb.read_manifest(self.cfg))
        _write(self.cfg.manifest_path, b"not json {")
        self.assertIsNone(ghb.read_manifest(self.cfg))

    def test_is_cache_valid_full_cycle(self):
        _write(self.cfg.input_path, b"aaa")
        # No manifest yet -> invalid.
        self.assertFalse(ghb.is_cache_valid(self.cfg))
        ghb.write_manifest(self.cfg, self._sig())
        # Manifest matches but outputs missing -> invalid.
        self.assertFalse(ghb.is_cache_valid(self.cfg))
        for layer in self.cfg.output_maps:
            _write(self.cfg.output_path(layer), b"out")
        # Now valid.
        self.assertTrue(ghb.is_cache_valid(self.cfg))
        # Change the input -> stale.
        _write(self.cfg.input_path, b"changed")
        self.assertFalse(ghb.is_cache_valid(self.cfg))

    def test_outputs_present_rejects_empty(self):
        _write(self.cfg.output_path("height"), b"")  # empty file only
        self.assertFalse(ghb.outputs_present(self.cfg))

    def test_outputs_present_accepts_partial_set(self):
        # Not every Gaea Export node has to exist.
        _write(self.cfg.output_path("height"), b"x")
        self.assertTrue(ghb.outputs_present(self.cfg))


class OutputLookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=self.tmp)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_exact_name(self):
        _write(self.cfg.output_path("flow"))
        self.assertEqual(ghb.find_output_file(self.cfg, "flow"),
                         self.cfg.output_path("flow"))

    def test_tolerates_spaces_and_case(self):
        # A Gaea Export node named " Output_Sediment" writes " Output_Sediment.exr".
        odd = os.path.join(self.cfg.output_dir, " Output_Sediment.exr")
        _write(odd)
        self.assertEqual(ghb.find_output_file(self.cfg, "sediment"), odd)

    def test_missing_or_empty(self):
        self.assertIsNone(ghb.find_output_file(self.cfg, "wear"))  # no folder yet
        _write(os.path.join(self.cfg.output_dir, " output_wear.exr"), b"")
        self.assertIsNone(ghb.find_output_file(self.cfg, "wear"))


class AutoImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=self.tmp)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stamp_empty_without_outputs(self):
        self.assertEqual(ghb.output_stamp(self.cfg), "")

    def test_stamp_changes_with_new_build(self):
        _write(self.cfg.output_path("height"), b"build1")
        first = ghb.output_stamp(self.cfg)
        self.assertEqual(first, ghb.output_stamp(self.cfg))  # stable
        _write(self.cfg.output_path("height"), b"build-two")  # new size
        self.assertNotEqual(first, ghb.output_stamp(self.cfg))
        second = ghb.output_stamp(self.cfg)
        _write(self.cfg.output_path("wear"), b"x")  # a new layer appears
        self.assertNotEqual(second, ghb.output_stamp(self.cfg))

    def test_detector_waits_for_files_to_settle(self):
        det = ghb.SettleDetector(settle=1.5)
        # Nothing new: never import.
        self.assertFalse(det.update("A", "A", 0.0))
        self.assertFalse(det.update("", "A", 1.0))
        # Gaea starts writing: B, then C while still writing.
        self.assertFalse(det.update("B", "A", 10.0))
        self.assertFalse(det.update("C", "A", 11.0))
        self.assertFalse(det.update("C", "A", 12.0))  # only 1 s stable
        self.assertTrue(det.update("C", "A", 12.6))   # 1.6 s stable -> import

    def test_detector_resets_after_import(self):
        det = ghb.SettleDetector(settle=1.0)
        det.update("B", "A", 0.0)
        self.assertTrue(det.update("B", "A", 2.0))
        # After the import the node's stamp is "B": nothing to do.
        self.assertFalse(det.update("B", "B", 3.0))
        self.assertFalse(det.update("B", "B", 10.0))


class SwarmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(
            bridge_dir=os.path.join(self.tmp, "bridge"),
            gaea_exe=os.path.join(self.tmp, "Gaea", "Gaea.exe"),
            gaea_project=os.path.join(self.tmp, "p.terrain"),
        )

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, file_name=None, out_dir=None, export_format=None,
                 export_name="output_height"):
        export = {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes",
                  "Name": export_name, "Location": "Custom",
                  "OutputPath": out_dir or self.cfg.output_dir}
        if export_format:
            export["Format"] = export_format
        data = {"Assets": {"$values": [{"Terrain": {"Nodes": {
            "1": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes",
                  "Name": "File", "FileName": file_name or self.cfg.input_path},
            "2": export,
        }}}]}}
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def test_swarm_next_to_gaea_or_explicit(self):
        self.assertEqual(ghb.swarm_exe_path(self.cfg),
                         os.path.join(self.tmp, "Gaea", "Gaea.Swarm.exe"))
        self.cfg.gaea_swarm = "/custom/Gaea.Swarm.exe"
        self.assertEqual(ghb.swarm_exe_path(self.cfg), "/custom/Gaea.Swarm.exe")

    def test_command(self):
        cmd = ghb.swarm_command(self.cfg)
        self.assertEqual(cmd[1:], ["--Filename", self.cfg.gaea_project, "--silent"])
        self.cfg.build_resolution = 1024
        self.cfg.ignore_cache = True
        cmd = ghb.swarm_command(self.cfg)
        self.assertIn("--ignorecache", cmd)
        self.assertEqual(cmd[cmd.index("--resolution") + 1], "1024")

    def test_project_paths_ok(self):
        # Slashes/case differ from the bridge paths but point to the same place.
        self._project(file_name=self.cfg.input_path.replace("\\", "/"),
                      export_name=" Output_Height")
        self.assertEqual(ghb.check_project_paths(self.cfg), [])

    def test_project_paths_problems(self):
        self._project(file_name="D:/elsewhere/in.exr", out_dir="D:/elsewhere",
                      export_format="GaeaRaw")
        problems = " ".join(ghb.check_project_paths(self.cfg))
        self.assertIn("No File/Import node", problems)
        self.assertIn("Output Path", problems)
        self.assertIn("Format EXR", problems)

    def test_project_without_height_export(self):
        self._project(export_name="something_else")
        self.assertIn("output_height", " ".join(ghb.check_project_paths(self.cfg)))

    def test_missing_project_and_swarm_block_the_build(self):
        problems = " ".join(ghb.validate_build(self.cfg))
        self.assertIn("Gaea.Swarm.exe not found", problems)
        self.assertIn("Export first", problems)
        self.assertIn("project not found", problems)

    def test_success_judged_by_written_files(self):
        out = self.cfg.output_path("height")
        os.makedirs(os.path.dirname(out))
        script = "open(r'{}', 'wb').write(b'built')".format(out)
        job = ghb.SwarmBuild(self.cfg, command=[sys.executable, "-c", script]).start()
        self.assertEqual(job.wait(timeout=60), 0)
        ok, message = job.result_message()
        self.assertTrue(ok, message)
        self.assertEqual(job.updated_layers(), ["height"])

    def test_exit_code_zero_but_nothing_written_is_a_failure(self):
        # Gaea.Swarm.exe returns 0 even for a missing project.
        job = ghb.SwarmBuild(self.cfg, command=[sys.executable, "-c", "pass"]).start()
        job.wait(timeout=60)
        ok, message = job.result_message()
        self.assertFalse(ok)
        self.assertIn("without writing new files", message)


class ErosionTemplateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "bridge"),
                                    gaea_project=os.path.join(self.tmp, "t.terrain"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _template(self, *erosion_nodes):
        nodes = {str(i): dict({"$type": "QuadSpinner.Gaea.Nodes.Erosion2, Gaea.Nodes",
                               "Name": "Erosion2"}, **extra)
                 for i, extra in enumerate(erosion_nodes)}
        nodes["99"] = {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes",
                       "Name": "output_height", "Mystery": 7}
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)

    def _copy(self):
        dst = ghb.template_build_path(self.cfg)
        changed = ghb.write_template_copy(self.cfg, dst)
        with open(dst, encoding="utf-8") as handle:
            data = json.load(handle)
        return changed, ghb.find_erosion_node(data, self.cfg.erosion_node), data

    def test_spec_is_complete_and_sane(self):
        names = [spec[0] for spec in ghb.EROSION2_PARAMS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 20)  # Slope/Altitude (Float2) are skipped
        for name, _, _, kind, default, low, high in ghb.EROSION2_PARAMS:
            if kind != "bool":
                self.assertTrue(low <= default <= high, name)

    def test_read_fills_gaea_defaults(self):
        self._template({"ErosionScale": 289.51, "Downcutting": 0.55, "Seed": 13864})
        values = ghb.read_erosion_params(self.cfg.gaea_project)
        self.assertAlmostEqual(values["ErosionScale"], 289.51)
        self.assertEqual(values["Seed"], 13864)
        self.assertEqual(values["Duration"], 10.0)        # not saved -> default
        self.assertIs(values["Enable"], False)

    def test_copy_writes_only_changed_values(self):
        self._template({"ErosionScale": 289.51, "Seed": 13864})
        self.cfg.erosion_params = dict(ghb.read_erosion_params(self.cfg.gaea_project))
        self.cfg.erosion_params.update(Duration=40.0, Enable=True, RainShadow=0.5)
        self.cfg.erosion_params["Bogus"] = 1  # unknown parameters are skipped
        self.cfg.use_template = True
        changed, node, data = self._copy()
        # The test template's Export has no Custom path: the copy fixes it too.
        self.assertEqual(changed, ["Duration", "Enable", "RainShadow", "export paths"])
        self.assertEqual(node["Duration"], 40.0)
        self.assertIs(node["Enable"], True)
        self.assertEqual(node["Seed"], 13864)
        self.assertNotIn("Bogus", node)
        self.assertNotIn("Shape", node)  # untouched defaults stay unwritten
        # The rest of the project survives, and the original is unchanged.
        self.assertIn('"Mystery": 7', json.dumps(data))
        self.assertEqual(ghb.read_erosion_params(self.cfg.gaea_project)["Duration"], 10.0)

    def test_several_erosion_nodes_need_a_name(self):
        self._template({"Name": "Erosion2"}, {"Name": "Final", "Duration": 30.0})
        with self.assertRaises(ValueError):
            ghb.read_erosion_params(self.cfg.gaea_project)
        self.assertEqual(ghb.read_erosion_params(self.cfg.gaea_project, "Final")
                         ["Duration"], 30.0)
        with self.assertRaises(ValueError):
            ghb.read_erosion_params(self.cfg.gaea_project, "Missing")

    def test_build_settings_drive_the_cache(self):
        self._template({})
        base = ghb.build_settings(self.cfg)
        self.cfg.use_template = True
        self.cfg.erosion_params = {"Duration": 10.0}
        with_template = ghb.build_settings(self.cfg)
        self.assertNotEqual(base, with_template)
        self.cfg.erosion_params = {"Duration": 20.0}
        self.assertNotEqual(with_template, ghb.build_settings(self.cfg))
        self.cfg.build_resolution = 512
        self.assertEqual(ghb.build_settings(self.cfg)["build_resolution"], 512)

    def test_swarm_builds_the_copy(self):
        cmd = ghb.swarm_command(self.cfg, project="C:/b/gaea_template_build.terrain")
        self.assertEqual(cmd[2], "C:/b/gaea_template_build.terrain")


class Erosion1TemplateTests(unittest.TestCase):
    """The older Gaea Erosion node, driven by the Gaea Erosion Bridge HDA."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "bridge"),
                                    gaea_project=os.path.join(self.tmp, "t.terrain"),
                                    erosion_kind="Erosion", use_template=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _template(self, **values):
        nodes = {"1": dict({"$type": "QuadSpinner.Gaea.Nodes.Erosion, Gaea.Nodes",
                            "Name": "Erosion"}, **values),
                 "2": {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes",
                       "Name": "output_height"}}
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)

    def test_spec_is_complete_and_sane(self):
        names = [spec[0] for spec in ghb.EROSION1_PARAMS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 20)  # everything but the Information block
        for name, _, _, kind, default, low, high in ghb.EROSION1_PARAMS:
            if kind == "enum":
                self.assertIn(default, low, name)
            elif kind != "bool":
                self.assertTrue(low <= default <= high, name)
        self.assertEqual(ghb.erosion_spec("Erosion"), ghb.EROSION1_PARAMS)
        self.assertEqual(ghb.erosion_spec("Erosion2"), ghb.EROSION2_PARAMS)
        with self.assertRaises(ValueError):
            ghb.erosion_spec("Erosion3")

    def test_read_fills_gaea_defaults(self):
        self._template(Duration=0.3812292, Seed=40454, AreaEffect="RockSoftness")
        values = ghb.read_erosion_params(self.cfg.gaea_project, kind="Erosion")
        self.assertAlmostEqual(values["Duration"], 0.3812292)
        self.assertEqual(values["Seed"], 40454)
        self.assertEqual(values["AreaEffect"], "RockSoftness")
        self.assertEqual(values["BiasType"], "Altitude")  # default
        self.assertIs(values["RealScale"], True)
        self.assertEqual(values["FeatureScale"], 2000)

    def test_wrong_kind_is_an_error(self):
        self._template()
        with self.assertRaises(ValueError):  # no Erosion2 in this project
            ghb.read_erosion_params(self.cfg.gaea_project, kind="Erosion2")

    def test_copy_writes_changed_values_including_enums(self):
        self._template(Duration=0.3812292, Seed=40454)
        self.cfg.erosion_params = ghb.read_erosion_params(self.cfg.gaea_project,
                                                          kind="Erosion")
        self.cfg.erosion_params.update(Duration=0.2, AreaEffect="PrecipitationAmount",
                                       BiasType="Slope", Reverse=True,
                                       Deterministic="bogus")
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertEqual(changed, ["AreaEffect", "BiasType", "Deterministic",
                                   "Duration", "Reverse", "export paths"])
        with open(dst, encoding="utf-8") as handle:
            node = ghb.find_erosion_node(json.load(handle), kind="Erosion")
        self.assertEqual(node["Duration"], 0.2)
        self.assertEqual(node["AreaEffect"], "PrecipitationAmount")
        self.assertEqual(node["BiasType"], "Slope")
        self.assertIs(node["Reverse"], True)
        self.assertIs(node["Deterministic"], True)  # a truthy string -> bool
        self.assertEqual(node["Seed"], 40454)
        self.assertNotIn("Strength", node)  # unchanged defaults stay unwritten

    def test_bad_enum_value_is_skipped(self):
        self._template()
        self.cfg.erosion_params = {"AreaEffect": "Everything"}
        changed = ghb.write_template_copy(self.cfg, os.path.join(self.tmp, "c"))
        self.assertNotIn("AreaEffect", changed)

    def test_kind_is_part_of_the_cache_signature(self):
        self._template()
        first = ghb.build_settings(self.cfg)
        self.cfg.erosion_kind = "Erosion2"
        self.assertNotEqual(first, ghb.build_settings(self.cfg))


class Thermal2Tests(unittest.TestCase):
    """Gaea Thermal2 Bridge: height + Wear + Deposits (no Flow), AreaMask port."""

    SAMPLE = os.path.join(HERE, "..", "GaeaTerrain", "thermal2.terrain")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "bridge"),
                                    gaea_project=os.path.join(self.tmp, "t2.terrain"),
                                    erosion_kind="Thermal2", use_template=True,
                                    output_maps=ghb.output_maps_for_kind("Thermal2"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, mask=True, **values):
        nodes = {
            "1": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 1,
                  "FileName": "D:\\x\\input_height.exr"},
            "2": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 2,
                  "FileName": ""},
            "3": dict({"$type": "QuadSpinner.Gaea.Nodes.Thermal2, Gaea.Nodes", "Id": 3,
                       "Name": "Thermal2", "Ports": {"$values": [
                           {"Name": "In", "Record": {"From": 1, "ToPort": "In"}}] + (
                           [{"Name": "AreaMask",
                             "Record": {"From": 2, "ToPort": "AreaMask"}}]
                           if mask else [])}}, **values),
        }
        for i, name in enumerate(("output_height", "output_wear", "output_sediment"), 4):
            nodes[str(i)] = {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes",
                             "Id": i, "Name": name}
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)

    def test_spec_matches_gaea(self):
        names = [spec[0] for spec in ghb.THERMAL2_PARAMS]
        self.assertEqual(names, ["Duration", "Strength", "Anisotropy", "Angle",
                                 "SedimentRemoval", "FeatureScale"])
        for name, _, _, kind, default, low, high in ghb.THERMAL2_PARAMS:
            self.assertEqual(kind, "float", name)
            self.assertTrue(low <= default <= high, name)
        self.assertIs(ghb.erosion_spec("Thermal2"), ghb.THERMAL2_PARAMS)

    def test_outputs_masks_and_project(self):
        self.assertEqual(ghb.output_maps_for_kind("Thermal2"), {
            "height": "output_height.exr", "wear": "output_wear.exr",
            "sediment": "output_sediment.exr"})
        self.assertEqual(ghb.mask_layers_for_kind("Thermal2"), ("wear", "sediment"))
        self.assertEqual(ghb.mask_layers_for_kind("Erosion2"), ghb.MASK_LAYERS)
        self.assertEqual(self.cfg.primary_output, "height")
        self.assertEqual(ghb.project_name_for_kind("Thermal2"), "thermal2.terrain")
        self._project()
        self.assertEqual(ghb.find_project_for_kind(self.tmp, "Thermal2"),
                         self.cfg.gaea_project)
        # An Erosion2 bridge never picks a Thermal2 project.
        self.assertIsNone(ghb.find_project_for_kind(self.tmp, "Erosion2"))

    def test_copy_writes_values_and_area_mask(self):
        self._project(Strength=0.45)
        self.assertEqual(ghb.check_project_paths(self.cfg, fix_mask_paths=True), [])
        self.cfg.erosion_params = {"Strength": 0.45, "Angle": 40.0, "FeatureScale": 25.0}
        dst = ghb.template_build_path(self.cfg)
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertIn("Angle", changed)
        self.assertIn("mask file", changed)
        with open(dst, encoding="utf-8") as handle:
            data = json.load(handle)
        node = ghb.find_erosion_node(data, kind="Thermal2")
        self.assertEqual(node["Angle"], 40.0)
        self.assertNotIn("FeatureScale", node)  # Gaea default: not written
        mask = ghb.mask_file_nodes(data)
        self.assertEqual(len(mask), 1)
        self.assertTrue(ghb._same_path(mask[0]["FileName"], self.cfg.mask_input_path))

    def _project_with_sediment_removal(self):
        self._project()
        with open(self.cfg.gaea_project, encoding="utf-8") as handle:
            data = json.load(handle)
        nodes = data["Assets"]["$values"][0]["Terrain"]["Nodes"]
        nodes["9"] = {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 9,
                      "FileName": None}
        nodes["3"]["Ports"]["$values"].append(
            {"Name": "SedimentRemoval", "Record": {"From": 9, "ToPort": "SedimentRemoval"}})
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def test_sediment_removal_input(self):
        self.assertEqual([spec[0] for spec in ghb.extra_mask_inputs("Thermal2")],
                         ["sediment_removal"])
        self.assertEqual(ghb.extra_mask_inputs("Erosion2"), ())
        path = self.cfg.extra_mask_paths["sediment_removal"]
        self.assertEqual(os.path.basename(path), "input_sediment_removal.exr")
        self._project_with_sediment_removal()
        # The plain project doesn't load the bridge's files: both masks reported.
        problems = ghb.check_project_paths(self.cfg)
        self.assertTrue(any("Sediment Removal" in p for p in problems))
        self.assertTrue(any("Mask port" in p for p in problems))
        # The build copy points each File node at its own input.
        copy = ghb.template_build_path(self.cfg)
        changed = ghb.write_template_copy(self.cfg, copy)
        self.assertIn("mask file", changed)
        self.assertIn("sediment removal file", changed)
        with open(copy, encoding="utf-8") as handle:
            data = json.load(handle)
        names = {n["Id"]: os.path.basename(str(n["FileName"]))
                 for n in ghb._collect_nodes(data, "File", [])}
        self.assertEqual(names, {1: "input_height.exr", 2: "input_mask.exr",
                                 9: "input_sediment_removal.exr"})
        self.cfg.gaea_project = copy
        self.assertEqual(ghb.check_project_paths(self.cfg), [])
        # Its file is part of the cache.
        _write(path)
        self.assertIn(path, ghb.cache_files(self.cfg))

    def test_input_keys_cover_extra_masks(self):
        enc = {"offset": 0.0, "span": 100.0, "max_value": 0.5}
        a = ghb.input_keys("h", enc, (64, 64), "m", {"sediment_removal": "s1"})
        b = ghb.input_keys("h", enc, (64, 64), "m", {"sediment_removal": "s2"})
        self.assertEqual(a["height"], b["height"])
        self.assertEqual(a["mask"], b["mask"])
        self.assertNotEqual(a["sediment_removal"], b["sediment_removal"])
        self.assertNotIn("sediment_removal", ghb.input_keys("h", enc, (64, 64), "m"))

    @unittest.skipUnless(os.path.isfile(SAMPLE), "sample project not present")
    def test_sample_project(self):
        values = ghb.read_erosion_params(self.SAMPLE, kind="Thermal2")
        self.assertAlmostEqual(values["Strength"], 0.45507553, places=6)
        self.assertEqual(values["Angle"], 32.0)  # not saved: Gaea default
        cfg = ghb.BridgeConfig(bridge_dir=self.cfg.bridge_dir, gaea_project=self.SAMPLE,
                               erosion_kind="Thermal2", use_template=True,
                               erosion_params={"Angle": 40.0},
                               output_maps=ghb.output_maps_for_kind("Thermal2"))
        # The build copy points the File and all three Exports at the bridge.
        copy = ghb.template_build_path(cfg)
        changed = ghb.write_template_copy(cfg, copy)
        self.assertEqual(changed[:2], ["Angle", "input file"])
        self.assertEqual(changed[-1], "export paths")
        # A File node on AreaMask (if the project has one) reads the mask input.
        with open(copy, encoding="utf-8") as handle:
            for node in ghb.mask_file_nodes(json.load(handle)):
                self.assertTrue(ghb._same_path(ghb.node_file_path(node), cfg.mask_input_path))
        cfg.gaea_project = copy
        self.assertEqual(ghb.check_project_paths(cfg), [])


class Wizard2Tests(unittest.TestCase):
    """Gaea Wizard2 Bridge: Low..Ultra controls, Erosion2's outputs and Tint."""

    SAMPLE = os.path.join(HERE, "..", "GaeaTerrain", "wizard2.terrain")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_spec_matches_gaea(self):
        names = [spec[0] for spec in ghb.WIZARD2_PARAMS]
        self.assertEqual(names, ["Power", "Depth", "Scale", "Deposits", "Flow", "Shape",
                                 "Detail", "Seed"])
        for name, _, _, kind, default, low, _ in ghb.WIZARD2_PARAMS:
            if kind == "enum":
                self.assertEqual(low, ("Low", "Med", "High", "Ultra"), name)
                self.assertIn(default, low, name)
        self.assertIs(ghb.erosion_spec("Wizard2"), ghb.WIZARD2_PARAMS)
        self.assertEqual(ghb.output_maps_for_kind("Wizard2"), ghb.DEFAULT_OUTPUT_MAPS)
        self.assertEqual(ghb.mask_layers_for_kind("Wizard2"), ghb.MASK_LAYERS)
        self.assertEqual(ghb.extra_mask_inputs("Wizard2"), ())

    @unittest.skipUnless(os.path.isfile(SAMPLE), "sample project not present")
    def test_sample_project(self):
        values = ghb.read_erosion_params(self.SAMPLE, kind="Wizard2")
        self.assertEqual(values["Seed"], 63963)
        self.assertEqual(values["Power"], "Low")  # not saved: Gaea default
        # Found by name; a Wizard2 project is never taken for another kind.
        shutil_copy = __import__("shutil").copy
        shutil_copy(self.SAMPLE, os.path.join(self.tmp, "wizard2.terrain"))
        self.assertTrue(ghb.find_project_for_kind(self.tmp, "Wizard2").endswith(
            "wizard2.terrain"))
        self.assertIsNone(ghb.find_project_for_kind(self.tmp, "Erosion2"))
        cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "b"),
                               gaea_project=self.SAMPLE, erosion_kind="Wizard2",
                               use_template=True, build_tint=True,
                               erosion_params={"Power": "Ultra", "Detail": "Low",
                                               "Seed": 63963})
        copy = ghb.template_build_path(cfg)
        changed = ghb.write_template_copy(cfg, copy)
        self.assertEqual(sorted(changed[:2]), ["Detail", "Power"])
        self.assertIn("mask file", changed)
        with open(copy, encoding="utf-8") as handle:
            data = json.load(handle)
        node = ghb.find_erosion_node(data, kind="Wizard2")
        self.assertEqual((node["Power"], node["Detail"], node["Seed"]), ("Ultra", "Low", 63963))
        cfg.gaea_project = copy
        self.assertEqual(ghb.check_project_paths(cfg), [])


class CraggyTests(unittest.TestCase):
    """Gaea Craggy Bridge: Craggy and its Combine in one tab, height only."""

    SAMPLE = os.path.join(HERE, "..", "GaeaTerrain", "craggy.terrain")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_spec_and_outputs(self):
        names = [spec[0] for spec in ghb.erosion_spec("Craggy")]
        self.assertEqual(names, ["Size", "Depth", "Shape", "Seed", "Combine_Ratio",
                                 "Combine_Mode", "Combine_Clamp", "Combine_Enhance"])
        parts = ghb.spec_parts("Craggy")
        self.assertEqual([(kind, prefix, len(specs)) for kind, prefix, specs in parts],
                         [("Craggy", "", 4), ("Combine", "Combine_", 4)])
        self.assertEqual(ghb.spec_parts("Erosion2"), [("Erosion2", "", ghb.EROSION2_PARAMS)])
        self.assertEqual(ghb.output_maps_for_kind("Craggy"), {"height": "output_height.exr"})
        self.assertEqual(ghb.mask_layers_for_kind("Craggy"), ())

    @unittest.skipUnless(os.path.isfile(SAMPLE), "sample project not present")
    def test_sample_project(self):
        values = ghb.read_erosion_params(self.SAMPLE, kind="Craggy")
        self.assertEqual(values["Seed"], 34696)
        self.assertEqual(values["Size"], 1.5)                 # Gaea default
        self.assertEqual(values["Combine_Ratio"], 0.5)       # Combine defaults
        self.assertEqual(values["Combine_Mode"], "Blend")
        cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "b"),
                               gaea_project=self.SAMPLE, erosion_kind="Craggy",
                               use_template=True,
                               output_maps=ghb.output_maps_for_kind("Craggy"),
                               erosion_params=dict(values, Size=0.8,
                                                   Combine_Ratio=0.9,
                                                   Combine_Mode="Max"))
        copy = ghb.template_build_path(cfg)
        changed = ghb.write_template_copy(cfg, copy)
        self.assertEqual(changed[:3], ["Size", "Combine_Mode", "Combine_Ratio"])
        self.assertIn("mask file", changed)
        self.assertIn("combine inputs ordered for the mask", changed)
        with open(copy, encoding="utf-8") as handle:
            data = json.load(handle)
        (craggy, _, _), (combine, _, _) = ghb.bridge_nodes_of_project(data, "Craggy")
        self.assertEqual(craggy["Size"], 0.8)
        self.assertNotIn("Ratio", craggy)  # each value lands on its own node
        self.assertEqual((combine["Ratio"], combine["Mode"]), (0.9, "Max"))
        # The sample has Craggy on In: the copy puts the terrain there and
        # Craggy on Input 2, so the effect follows the mask.
        sources = dict(ghb._port_sources(combine))
        terrain_file = [n for n in ghb._collect_nodes(data, "File", [])
                        if n not in ghb.mask_file_nodes(data)][0]
        self.assertEqual(sources["In"], terrain_file["Id"])
        self.assertEqual(sources["Input2"], craggy["Id"])
        # Already in that order: left alone.
        self.assertFalse(ghb.order_masked_effect(craggy, combine))
        # The mask File feeds the Combine's Mask port; the terrain File both nodes.
        files = {n["Id"]: os.path.basename(ghb.node_file_path(n))
                 for n in ghb._collect_nodes(data, "File", [])}
        self.assertEqual(sorted(files.values()), ["input_height.exr", "input_mask.exr"])
        cfg.gaea_project = copy
        self.assertEqual(ghb.check_project_paths(cfg), [])
        shutil_copy = __import__("shutil").copy
        shutil_copy(self.SAMPLE, os.path.join(self.tmp, "craggy.terrain"))
        self.assertTrue(ghb.find_project_for_kind(self.tmp, "Craggy").endswith(
            "craggy.terrain"))

    def test_companion_must_exist(self):
        nodes = {"1": {"$type": "QuadSpinner.Gaea.Nodes.Craggy, Gaea.Nodes", "Id": 1,
                       "Name": "Craggy"}}
        data = {"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}
        with self.assertRaises(ValueError) as raised:
            ghb.bridge_nodes_of_project(data, "Craggy")
        self.assertIn("no Combine node", str(raised.exception))


class Gaea3Tests(unittest.TestCase):
    """Projects saved by Gaea 3 (the samples in GaeaTerrain/): File became
    Import (path in "Filename"), Thermal2 Thermal, Wizard2 Wizard, SuperColor
    and Tint Colorize. Gaea 2 projects keep working (the other test classes)."""

    TERRAIN = os.path.join(HERE, "..", "GaeaTerrain")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _sample(self, name):
        path = os.path.join(self.TERRAIN, name + ".terrain")
        if not os.path.isfile(path):
            self.skipTest("sample project not present")
        data = ghb._load_project(path)
        if ghb.project_gaea_major(data) < 3:
            self.skipTest("sample not saved by Gaea 3")
        return path, data

    def test_node_classes(self):
        node = {"$type": "QuadSpinner.Gaea.Nodes.Nodes.V3.Colorize, Gaea.Nodes"}
        self.assertEqual(ghb.gaea_node_class(node), "Colorize")
        self.assertEqual(ghb.gaea_node_class({"$type": "Other.Thing, X"}), "")
        data = {"a": {"$type": "QuadSpinner.Gaea.Nodes.Import, Gaea.Nodes", "Id": 1},
                "b": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 2},
                "c": {"$type": "QuadSpinner.Gaea.Nodes.Thermal, Gaea.Nodes", "Id": 3}}
        self.assertEqual(sorted(n["Id"] for n in ghb._collect_nodes(data, "File", [])),
                         [1, 2])
        self.assertEqual([n["Id"] for n in ghb._collect_nodes(data, "Thermal2", [])], [3])
        self.assertEqual(ghb._collect_nodes(data, "Thermal", []), [data["c"]])

    def test_file_path_property(self):
        imported = {"$type": "QuadSpinner.Gaea.Nodes.Import, Gaea.Nodes"}
        ghb.set_node_file_path(imported, "C:/a.exr")
        self.assertEqual(imported["Filename"], "C:/a.exr")
        self.assertNotIn("FileName", imported)
        old = {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "FileName": "x"}
        ghb.set_node_file_path(old, "C:/b.exr")
        self.assertEqual(old, {"$type": old["$type"], "FileName": "C:/b.exr"})
        self.assertEqual(ghb.node_file_path({"FileName": None}), "")

    def test_version(self):
        self.assertEqual(ghb.project_gaea_major({}), 2)
        self.assertEqual(ghb.project_gaea_major(
            {"Metadata": {"Version": "2.2.0.2", "ModifiedVersion": "3.0.0.3000"}}), 3)

    def test_thermal_copy_pins_defaults(self):
        path, _ = self._sample("thermal2")
        cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "b"), gaea_project=path,
                               erosion_kind="Thermal2", use_template=True,
                               output_maps=ghb.output_maps_for_kind("Thermal2"))
        cfg.erosion_params = ghb.read_erosion_params(path, kind="Thermal2")
        copy = ghb.template_build_path(cfg)
        ghb.write_template_copy(cfg, copy)
        data = ghb._load_project(copy)
        node = ghb.find_erosion_node(data, kind="Thermal2")
        self.assertEqual(ghb.gaea_node_class(node), "Thermal")
        # Values Gaea 2 left to its defaults are stated for Gaea 3.
        for name, value in cfg.erosion_params.items():
            self.assertEqual(ghb._coerce_kind(ghb.erosion_types("Thermal2")[name],
                                              node[name]), value)
        for imported in ghb._collect_nodes(data, "File", []):
            self.assertEqual(ghb.gaea_node_class(imported), "Import")
            self.assertNotIn("FileName", imported)
            self.assertTrue(imported["Filename"])
        paths = {os.path.basename(ghb.node_file_path(n))
                 for n in ghb._collect_nodes(data, "File", [])}
        self.assertEqual(paths, {"input_height.exr", "input_mask.exr",
                                 "input_sediment_removal.exr"})
        for export in ghb._collect_nodes(data, "Export", []):
            if ghb._bridge_export_name(cfg, export):
                self.assertEqual(export["Format"], "EXR")
        cfg.gaea_project = copy
        self.assertEqual(ghb.check_project_paths(cfg, fix_mask_paths=True), [])

    def test_gaea2_copy_does_not_pin(self):
        nodes = {"1": {"$type": "QuadSpinner.Gaea.Nodes.Thermal2, Gaea.Nodes",
                       "Id": 1, "Name": "Thermal2"}}
        node = nodes["1"]
        self.assertEqual(ghb.apply_node_params(node, ghb.THERMAL2_PARAMS,
                                               {"Angle": 32.0}), [])
        self.assertNotIn("Angle", node)
        self.assertEqual(ghb.apply_node_params(node, ghb.THERMAL2_PARAMS,
                                               {"Angle": 32.0}, pin=True), [])
        self.assertEqual(node["Angle"], 32.0)

    def test_export_save_definition_format(self):
        export = {"Format": "EXR", "SaveDefinition": {"Format": "PNG16"}}
        self.assertEqual(ghb._export_formats(export), ["EXR", "PNG16"])

    def test_every_sample_finds_its_nodes(self):
        for name, kind in (("erosion2", "Erosion2"), ("erosion", "Erosion"),
                           ("thermal2", "Thermal2"), ("wizard2", "Wizard2"),
                           ("craggy", "Craggy")):
            path, data = self._sample(name)
            parts = ghb.bridge_nodes_of_project(data, kind)
            self.assertTrue(parts, name)
            cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, name),
                                   gaea_project=path, erosion_kind=kind,
                                   output_maps=ghb.output_maps_for_kind(kind))
            self.assertEqual(len(ghb.input_file_nodes(data, cfg)), 1, name)
            self.assertEqual(ghb.check_project_paths(cfg, fix_mask_paths=True), [], name)

    def test_supercolor_replaced_by_colorize(self):
        _, data = self._sample("supercolor")
        with self.assertRaises(ValueError) as raised:
            ghb.find_erosion_node(data, kind="SuperColor")
        self.assertIn("Colorize", str(raised.exception))


class _ResNode:
    """A bridge node with Export / Build Resolution menus, wired by inputs."""

    _ids = iter(range(50000, 60000))

    class _Menu:
        def __init__(self, label, items, labels, index):
            self.label, self.items, self.labels, self.index = label, items, labels, index

        def eval(self):
            return self.index

        def evalAsString(self):  # noqa: N802
            return self.items[self.index]

        def set(self, value):
            self.index = value

        def description(self):
            return self.label

        def parmTemplate(self):  # noqa: N802
            menu = self

            class _T:
                def menuItems(self):  # noqa: N802
                    return menu.items

                def menuLabels(self):  # noqa: N802
                    return menu.labels
            return _T()

    def __init__(self, name, inputs=(), down=0, build=0):
        self._name, self._id, self._inputs = name, next(self._ids), list(inputs)
        self._parms = {
            "downsample": self._Menu("Export Resolution", ("1", "2", "3", "4"),
                                     ("Full", "1/2", "1/3", "1/4"), down),
            "build_resolution": self._Menu(
                "Build Resolution", ("0", "512", "1024", "2048", "4096"),
                ("From Project", "512", "1K", "2K", "4K"), build),
            "_imported": _FakeParm(0), "erosion_kind": _FakeParm("Erosion2")}

    def name(self):
        return self._name

    def sessionId(self):  # noqa: N802
        return self._id

    def inputs(self):
        return tuple(self._inputs)

    def isBypassed(self):  # noqa: N802
        return False

    def parm(self, name):
        return self._parms.get(name)


class ApplyResolutionTests(unittest.TestCase):
    def setUp(self):
        self.statuses = []
        self._set_status = ghb._set_status
        ghb._set_status = lambda node, message: self.statuses.append(message)

    def tearDown(self):
        ghb._set_status = self._set_status

    def test_copies_both_resolutions_to_every_bridge_above(self):
        a = _ResNode("A")
        b = _ResNode("B", [a], down=2, build=3)   # already 1/3 + 2K
        c = _ResNode("C", [b], down=1, build=3)   # 1/2 + 2K
        message = ghb.apply_resolution_to_chain(c)
        for node in (a, b):
            self.assertEqual(node.parm("downsample").eval(), 1)
            self.assertEqual(node.parm("build_resolution").eval(), 3)
        self.assertIn("Export Resolution 1/2, Build Resolution 2K", message)
        self.assertIn("2 nodes above: A, B", message)
        # A second press changes nothing.
        self.assertIn("none needed a change", ghb.apply_resolution_to_chain(c))

    def test_nothing_above(self):
        self.assertIn("no bridge nodes above",
                      ghb.apply_resolution_to_chain(_ResNode("alone")))


class SuperColorTests(unittest.TestCase):
    """Gaea SuperColor Bridge: a color map instead of height + masks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "bridge"),
                                    gaea_project=os.path.join(self.tmp, "sc.terrain"),
                                    erosion_kind="SuperColor", use_template=True,
                                    output_maps=ghb.output_maps_for_kind("SuperColor"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, export="output_supercolor", **values):
        nodes = {
            "1": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 1,
                  "FileName": "D:\\x\\input_height.exr"},
            "2": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 2,
                  "FileName": ""},
            "3": dict({"$type": "QuadSpinner.Gaea.Nodes.SuperColor, Gaea.Nodes", "Id": 3,
                       "Name": "SuperColor", "Ports": {"$values": [
                           {"Name": "In", "Record": {"From": 1, "ToPort": "In"}},
                           {"Name": "Texture", "Record": {"From": 2, "ToPort": "Texture"}}]}},
                      **values),
            "4": {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes", "Id": 4,
                  "Name": export},
        }
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)

    def test_spec_is_complete_and_sane(self):
        names = [spec[0] for spec in ghb.SUPERCOLOR_PARAMS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 11)  # Randomize (button) and Data are skipped
        for name, _, _, kind, default, low, high in ghb.SUPERCOLOR_PARAMS:
            if kind == "enum":
                self.assertIn(default, low, name)
            elif kind == "float2":
                self.assertTrue(all(low <= v <= high for v in default), name)
            elif kind != "bool":
                self.assertTrue(low <= default <= high, name)
        self.assertIs(ghb.erosion_spec("SuperColor"), ghb.SUPERCOLOR_PARAMS)

    def test_outputs_and_project_for_the_kind(self):
        self.assertEqual(ghb.output_maps_for_kind("SuperColor"),
                         {"supercolor": "output_supercolor.exr"})
        self.assertEqual(ghb.output_maps_for_kind("Erosion"), ghb.DEFAULT_OUTPUT_MAPS)
        self.assertEqual(ghb.primary_output(ghb.DEFAULT_OUTPUT_MAPS), "height")
        self.assertEqual(self.cfg.primary_output, "supercolor")
        self.assertEqual(ghb.project_name_for_kind("SuperColor"), "supercolor.terrain")
        self._project()
        self.assertEqual(ghb.find_project_for_kind(self.tmp, "SuperColor"),
                         self.cfg.gaea_project)

    def test_read_fills_defaults_and_float2(self):
        self._project(Range={"Y": 0.5}, Library="Green", LibraryItem=7, Reverse=True)
        values = ghb.read_erosion_params(self.cfg.gaea_project, kind="SuperColor")
        self.assertEqual(values["Range"], (0.0, 0.5))  # X left out by Gaea = 0
        self.assertEqual(values["Library"], "Green")
        self.assertEqual(values["LibraryItem"], 7)
        self.assertIs(values["Reverse"], True)
        self.assertEqual(values["Texture"], "Peaks")  # Gaea defaults
        self.assertEqual(values["Amount"], "Low")
        self.assertEqual(values["Range"], ghb._coerce_kind("float2", {"X": 0, "Y": 0.5}))

    def test_copy_writes_float2_enums_and_paths(self):
        self._project(LibraryItem=7)
        # The project needs its own Export, not output_height; the Texture port's
        # File node is the mask input.
        self.assertEqual(ghb.check_project_paths(self.cfg, fix_mask_paths=True), [])
        self.cfg.erosion_params = {"Range": (0.1, 0.9), "Amount": "High", "Reverse": True,
                                   "LibraryItem": 7, "Library": "Rock"}
        dst = ghb.template_build_path(self.cfg)
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertEqual(changed, ["Amount", "Range", "Reverse", "input file",
                                   "mask file", "export paths"])
        with open(dst, encoding="utf-8") as handle:
            data = json.load(handle)
        node = ghb.find_erosion_node(data, kind="SuperColor")
        self.assertEqual(node["Range"], {"X": 0.1, "Y": 0.9})
        self.assertEqual(node["Amount"], "High")
        self.assertIs(node["Reverse"], True)
        self.assertNotIn("Library", node)  # equal to the default: not written
        export = ghb._collect_nodes(data, "Export", [])[0]
        self.assertEqual(export["Location"], "Custom")
        self.assertTrue(ghb._same_path(export["OutputPath"], self.cfg.output_dir))
        mask = ghb.mask_file_nodes(data)
        self.assertEqual(len(mask), 1)
        self.assertTrue(ghb._same_path(mask[0]["FileName"], self.cfg.mask_input_path))

    def test_wrong_export_name_is_reported(self):
        self._project(export="output_height")
        problems = ghb.check_project_paths(self.cfg, fix_mask_paths=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("output_supercolor", problems[0])

    def test_node_overrides_select_the_color_outputs(self):
        node = _FakeNode({"erosion_kind": "SuperColor", "ero_Range": (0.2, 0.8),
                          "ero_Library": "Blue", "ero_Amount": "Ultra",
                          "ero_LibraryItem": 3})
        cfg = ghb.BridgeConfig.load(path="", overrides=ghb.overrides_from_node(node))
        self.assertEqual(cfg.erosion_kind, "SuperColor")
        self.assertEqual(cfg.output_maps, {"supercolor": "output_supercolor.exr"})
        self.assertEqual(cfg.erosion_params,
                         {"Range": (0.2, 0.8), "Library": "Blue", "Amount": "Ultra",
                          "LibraryItem": 3})
        plain = ghb.BridgeConfig.load(path="", overrides=ghb.overrides_from_node(
            _FakeNode({"erosion_kind": "Erosion"})))
        self.assertEqual(plain.output_maps, ghb.DEFAULT_OUTPUT_MAPS)

    def test_color_map_found_and_displayed_under_a_build_name(self):
        os.makedirs(self.cfg.output_dir)
        source = self.cfg.output_path("supercolor")
        _write(source, b"rgb")
        _write(os.path.join(self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR, "tint_old.exr"))
        self.assertEqual(ghb.updated_outputs(self.cfg, 0), ["supercolor"])
        shown = ghb.display_path(self.cfg, source, "supercolor_")
        self.assertNotIn("\\", shown)
        self.assertTrue(os.path.basename(shown).startswith("supercolor_"))
        self.assertTrue(os.path.isfile(shown))
        # Other prefixes (the tint of an erosion node) are left alone.
        self.assertTrue(os.path.isfile(os.path.join(
            self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR, "tint_old.exr")))

    def _clut(self, name, entries):
        path = os.path.join(self.tmp, name + ".clut")
        with open(path, "wb") as handle:
            handle.write(len(entries).to_bytes(4, "little"))
            for entry in entries:
                handle.write(entry)
        return path

    def test_clut_palettes(self):
        red = bytes((255, 0, 0)) * ghb.CLUT_STRIP_WIDTH
        ramp = b"".join(bytes((i // 2, 0, 255 - i // 2)) for i in range(ghb.CLUT_STRIP_WIDTH))
        path = self._clut("Rock", [red, ramp])
        self.assertEqual(ghb.clut_count(path), 2)
        self.assertEqual(ghb.clut_count(os.path.join(self.tmp, "none.clut")), 0)
        solid = ghb.read_clut(path, 0, samples=4)
        self.assertEqual(len(solid), 4)
        self.assertEqual(solid[0], (1.0, 0.0, 0.0))
        gradient = ghb.read_clut(path, 1, samples=3)
        self.assertAlmostEqual(gradient[0][2], 1.0)          # starts blue
        self.assertAlmostEqual(gradient[-1][0], 1.0, places=1)  # ends red-ish
        self.assertEqual(ghb.read_clut(path, 1, samples=3, reverse=True)[0],
                         gradient[-1])
        self.assertIsNone(ghb.read_clut(path, 2))
        self.assertIsNone(ghb.read_clut(path, -1))
        self.assertEqual(ghb.clut_path("E:/Gaea/Gaea.exe", "Sand").replace("\\", "/"),
                         "E:/Gaea/Resources/Color/Sand.clut")
        self.assertEqual(ghb.clut_path("", "Sand"), "")
        # A truncated file never claims palettes it doesn't hold.
        short = self._clut("Short", [red[:100]])
        self.assertEqual(ghb.clut_count(short), 0)

    def test_clut_strips_for_picker(self):
        red = bytes((255, 0, 0)) * ghb.CLUT_STRIP_WIDTH
        ramp = b"".join(bytes((i // 2, 0, 255 - i // 2)) for i in range(ghb.CLUT_STRIP_WIDTH))
        path = self._clut("Rock", [red, ramp])
        strips = ghb.read_clut_strips(path)
        self.assertEqual([len(s) for s in strips], [ghb.CLUT_ENTRY_SIZE] * 2)
        self.assertEqual(strips[0], red)
        self.assertEqual(strips[1][:3], bytes((0, 0, 255)))
        reversed_strips = ghb.read_clut_strips(path, reverse=True)
        self.assertEqual(reversed_strips[1][:3], ramp[-3:])
        self.assertEqual(reversed_strips[1][-3:], ramp[:3])
        self.assertEqual(ghb.read_clut_strips(os.path.join(self.tmp, "none.clut")), [])
        self.assertEqual(ghb.read_clut_strips(""), [])


class SharedPathsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.settings = os.path.join(self.tmp, "prefs", "settings.json")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, relpath, kind):
        path = os.path.normpath(os.path.join(self.tmp, relpath))
        nodes = {"1": {"$type": "QuadSpinner.Gaea.Nodes.{}, Gaea.Nodes".format(kind),
                       "Id": 1, "Name": kind}}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)
        return path

    def test_save_and_load_shared_paths(self):
        self.assertEqual(ghb.load_shared_paths(self.settings), {})
        saved = ghb.save_shared_paths(
            {"gaea_exe": "E:/Gaea/Gaea.exe", "gaea_swarm": "", "other": "x"},
            self.settings)
        self.assertEqual(saved, {"gaea_exe": "E:/Gaea/Gaea.exe"})
        # Empty values keep what is saved; other keys in the file survive.
        ghb.save_shared_paths({"gaea_exe": "", "gaea_swarm": "E:/Gaea/Gaea.Swarm.exe"},
                              self.settings)
        self.assertEqual(ghb.load_shared_paths(self.settings),
                         {"gaea_exe": "E:/Gaea/Gaea.exe",
                          "gaea_swarm": "E:/Gaea/Gaea.Swarm.exe"})

    def test_shared_paths_fill_only_empty_fields(self):
        cfg = ghb.BridgeConfig(gaea_exe="C:/mine/Gaea.exe")
        filled = ghb.apply_shared_paths(
            cfg, {"gaea_exe": "E:/Gaea/Gaea.exe", "gaea_swarm": "E:/Gaea/Gaea.Swarm.exe"})
        self.assertEqual(filled, ["gaea_swarm"])
        self.assertEqual(cfg.gaea_exe, "C:/mine/Gaea.exe")
        self.assertEqual(cfg.gaea_swarm, "E:/Gaea/Gaea.Swarm.exe")

    def test_project_found_by_name_first(self):
        by_content = self._project("a/other.terrain", "Erosion2")
        by_name = self._project("b/sub/Erosion2.terrain", "Erosion")  # name wins
        self.assertEqual(ghb.find_project_for_kind(self.tmp, "Erosion2"), by_name)
        self.assertEqual(ghb.project_name_for_kind("Erosion"), "erosion.terrain")
        self.assertIsNotNone(by_content)

    def test_project_found_by_node_kind(self):
        self._project("x/mountain.terrain", "Erosion2")
        old = self._project("x/valley.terrain", "Erosion")
        self._project(ghb.TEMPLATE_BUILD_NAME, "Erosion")  # the bridge's own copy
        self.assertEqual(ghb.find_project_for_kind(self.tmp, "Erosion"), old)
        self.assertIsNone(ghb.find_project_for_kind(self.tmp, "Erosion3"))
        self.assertIsNone(ghb.find_project_for_kind(os.path.join(self.tmp, "nope"),
                                                    "Erosion"))

    def test_copy_points_the_input_file_node_at_the_bridge_dir(self):
        cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "node_a"),
                               gaea_project=os.path.join(self.tmp, "p.terrain"))
        nodes = {
            "1": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 1,
                  "FileName": "D:\\elsewhere\\input_height.exr"},
            "2": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 2,
                  "FileName": ""},  # the mask's File node
            "3": {"$type": "QuadSpinner.Gaea.Nodes.Erosion2, Gaea.Nodes", "Id": 3,
                  "Name": "Erosion2", "Ports": {"$values": [
                      {"Name": "In", "Record": {"From": 1, "ToPort": "In"}},
                      {"Name": "Mask", "Record": {"From": 2, "ToPort": "Mask"}}]}},
            "4": {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes", "Id": 4,
                  "Name": "output_height"},
        }
        with open(cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)
        self.assertEqual(ghb.check_project_paths(cfg, fix_mask_paths=True), [])
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(cfg, dst)
        self.assertEqual(changed, ["input file", "mask file", "export paths"])
        with open(dst, encoding="utf-8") as handle:
            copy = json.load(handle)["Assets"]["$values"][0]["Terrain"]["Nodes"]
        self.assertTrue(ghb._same_path(copy["1"]["FileName"], cfg.input_path))
        self.assertTrue(ghb._same_path(copy["2"]["FileName"], cfg.mask_input_path))

    def test_resolve_project_fills_an_empty_setting(self):
        found = self._project("sub/erosion.terrain", "Erosion")
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        cfg = ghb.BridgeConfig(erosion_kind="Erosion")
        self.assertEqual(ghb.resolve_project(cfg, [empty, self.tmp]), ("auto", found))
        self.assertEqual(cfg.gaea_project, found)
        explicit = ghb.BridgeConfig(gaea_project="D:/x.terrain")
        self.assertEqual(ghb.resolve_project(explicit, [self.tmp]), ("set", "D:/x.terrain"))
        none = ghb.BridgeConfig(erosion_kind="Erosion2")
        self.assertEqual(ghb.resolve_project(none, [empty]), ("none", [empty]))
        self.assertIn("erosion2.terrain", " ".join(ghb.check_project_paths(none)))
        # The default search covers this module's folder, where the sample
        # projects live.
        self.assertIn(os.path.dirname(os.path.abspath(ghb.__file__)),
                      ghb.project_search_folders())


class _Vector3:
    """Like hou.Vector3 in 19.5: indexable and iterable floats, no slicing."""

    def __init__(self, *values):
        self._v = [float(v) for v in values]

    def __getitem__(self, index):
        if isinstance(index, slice):
            raise TypeError("hou.Vector3 does not support slicing")
        return self._v[index]

    def __iter__(self):
        return iter(self._v)

    def __len__(self):
        return 3


class _BBox:
    def __init__(self, size):
        self._size = size

    def sizevec(self):
        return _Vector3(*self._size)


class _Volume195:
    """A 500x500 HeightField with 2-unit voxels as Houdini 19.5 exposes it:
    resolution() is a Vector3 of floats and there is no voxelSize()."""

    def __init__(self, index_to_pos=True):
        self._index_to_pos = index_to_pos

    def resolution(self):
        return _Vector3(500, 500, 1)

    def indexToPos(self, index):
        if not self._index_to_pos:
            raise AttributeError("indexToPos")
        x, y, _ = index
        return _Vector3(-499 + 2 * x, 0, -499 + 2 * y)  # HF lies in XZ

    def boundingBox(self):
        return _BBox((998.0, 150.0, 998.0))  # centre to centre: (res - 1) * voxel


class _Volume20(_Volume195):
    def resolution(self):
        return (500, 500, 1)

    def voxelSize(self):
        return _Vector3(2, 2, 2)


class HoudiniVersionCompatTests(unittest.TestCase):
    def test_resolution_is_ints_on_both_versions(self):
        self.assertEqual(ghb.volume_resolution(_Volume195()), (500, 500, 1))
        self.assertEqual(ghb.volume_resolution(_Volume20()), (500, 500, 1))

    def test_voxel_size_houdini20(self):
        self.assertEqual(ghb.volume_voxel_size(_Volume20()), (2.0, 2.0))

    def test_voxel_size_houdini195_from_index_to_pos(self):
        self.assertEqual(ghb.volume_voxel_size(_Volume195()), (2.0, 2.0))

    def test_voxel_size_bbox_fallback(self):
        size = ghb.volume_voxel_size(_Volume195(index_to_pos=False))
        self.assertAlmostEqual(size[0], 2.0)
        self.assertAlmostEqual(size[1], 2.0)

    def test_sources_parse_as_python_37(self):
        # Houdini 19.5 ships Python 3.9 (3.7 builds exist): no newer syntax.
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("houdini_gaea_bridge.py", "build_gaea_bridge_hda.py",
                     os.path.join("tools", "houdini_compat_check.py")):
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                ast.parse(handle.read(), filename=name, feature_version=(3, 7))


class TintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "b"),
                                    gaea_project=os.path.join(self.tmp, "p.terrain"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, tint=True, shared=False):
        """The user's graph, smaller: File -> Erosion2 -> output_height, plus
        Erosion2 -> two Tint -> Combine -> Export " output_tint_combine".
        ``shared``: the first Tint also feeds another Export, so a tint-less
        build must keep it."""
        def port(name, source=None, source_port="Out"):
            value = {"Name": name, "Type": "In"}
            if source is not None:
                value["Record"] = {"From": source, "FromPort": source_port,
                                   "ToPort": name}
            return value

        def node(kind, node_id, name, ports, **extra):
            return dict({"$type": "QuadSpinner.Gaea.Nodes.{}, Gaea.Nodes".format(kind),
                         "Id": node_id, "Name": name, "Ports": {"$values": ports}},
                        **extra)

        nodes = {
            "1": node("File", 1, "File", [], FileName=self.cfg.input_path),
            "2": node("Erosion2", 2, "Erosion2", [port("In", 1)]),
            "3": node("Export", 3, "output_height", [port("In", 2)],
                      Location="Custom", OutputPath=self.cfg.output_dir),
        }
        if tint:
            nodes["10"] = node("Tint", 10, "Tint", [port("In", 2)])
            nodes["11"] = node("Tint", 11, "Tint", [port("In", 2, "Flow")])
            nodes["12"] = node("Combine", 12, "Combine",
                               [port("In", 10), port("Input2", 11)])
            nodes["13"] = node("Export", 13, " output_tint_combine", [port("In", 12)])
            if shared:
                nodes["14"] = node("Export", 14, "output_extra", [port("In", 10)],
                                   Location="Custom", OutputPath=self.cfg.output_dir)
        with open(self.cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)

    def _copy_nodes(self, dst):
        with open(dst, encoding="utf-8") as handle:
            nodes = json.load(handle)["Assets"]["$values"][0]["Terrain"]["Nodes"]
        return sorted(int(key) for key in nodes if not key.startswith("$"))

    def test_export_name_matches_tint(self):
        self.assertEqual(ghb._bridge_export_name(
            self.cfg, {"Name": " Output_Tint_Combine"}), "tint")
        self.assertIsNone(ghb._bridge_export_name(self.cfg, {"Name": "output_tint"}))

    def test_always_builds_a_copy(self):
        self.assertTrue(self.cfg.builds_copy)
        self.cfg.build_tint = False
        self.assertTrue(self.cfg.builds_copy)

    def test_build_tint_off_leaves_the_tint_chain_out(self):
        self._project()
        self.cfg.build_tint = False
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertIn("tint skipped (4 nodes)", changed)
        self.assertEqual(self._copy_nodes(dst), [1, 2, 3])

    def test_nodes_feeding_other_exports_stay(self):
        self._project(shared=True)
        self.cfg.build_tint = False
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertIn("tint skipped (3 nodes)", changed)
        self.assertEqual(self._copy_nodes(dst), [1, 2, 3, 10, 14])

    def test_build_tint_on_keeps_the_chain_and_fixes_its_export(self):
        self._project()
        self.cfg.build_tint = True  # off by default
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertFalse(any(name.startswith("tint skipped") for name in changed))
        self.assertIn("export paths", changed)
        self.assertEqual(self._copy_nodes(dst), [1, 2, 3, 10, 11, 12, 13])
        with open(dst, encoding="utf-8") as handle:
            export = json.load(handle)["Assets"]["$values"][0]["Terrain"]["Nodes"]["13"]
        self.assertEqual(export["Location"], "Custom")
        self.assertTrue(ghb._same_path(export["OutputPath"], self.cfg.output_dir))

    def test_no_tint_export_means_nothing_to_strip(self):
        self._project(tint=False)
        self.cfg.build_tint = False
        dst = os.path.join(self.tmp, "copy.terrain")
        changed = ghb.write_template_copy(self.cfg, dst)
        self.assertFalse(any(name.startswith("tint skipped") for name in changed))
        self.assertEqual(self._copy_nodes(dst), [1, 2, 3])

    def test_tint_export_checked_in_plain_builds(self):
        self._project()  # the tint export writes to the build folder
        problems = " ".join(ghb.check_project_paths(self.cfg))
        self.assertIn("output_tint_combine", problems)
        self.assertEqual(ghb.check_project_paths(self.cfg, fix_mask_paths=True), [])

    def test_tint_file_found_with_odd_name(self):
        odd = os.path.join(self.cfg.output_dir, " Output_Tint_Combine.exr")
        _write(odd)
        self.assertEqual(ghb.find_tint_file(self.cfg), odd)

    def test_display_path_is_new_per_build(self):
        source = os.path.join(self.cfg.output_dir, "output_tint_combine.exr")
        _write(source, b"first")
        first = ghb.tint_display_path(self.cfg, source)
        self.assertEqual(first, ghb.tint_display_path(self.cfg, source))
        with open(first, "rb") as handle:
            self.assertEqual(handle.read(), b"first")
        os.remove(source)  # Gaea writing a new build
        _write(source, b"second build")
        os.utime(source, ns=(1, 2_000_000_000_000_000_000))
        second = ghb.tint_display_path(self.cfg, source)
        self.assertNotEqual(first, second)
        self.assertFalse(os.path.exists(first))  # old map cleaned up
        with open(second, "rb") as handle:
            self.assertEqual(handle.read(), b"second build")
        self.assertEqual(os.path.normpath(os.path.dirname(second)), os.path.normpath(
            os.path.join(self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR)))

    def test_fresh_display_path_is_always_new(self):
        source = os.path.join(self.cfg.output_dir, "output_tint_combine.exr")
        _write(source, b"map")
        first = ghb.tint_display_path(self.cfg, source, fresh=True)
        second = ghb.tint_display_path(self.cfg, source, fresh=True)
        self.assertNotEqual(first, second)
        self.assertFalse(os.path.exists(first))
        with open(second, "rb") as handle:
            self.assertEqual(handle.read(), b"map")

    def test_rewritten_tint_listed_after_layers(self):
        _write(os.path.join(self.cfg.output_dir, "output_height.exr"))
        _write(os.path.join(self.cfg.output_dir, " output_tint_combine.exr"))
        self.assertEqual(ghb.updated_outputs(self.cfg, 0), ["height", "tint"])

    def test_build_tint_in_cache_signature(self):
        self._project()
        self.assertFalse(self.cfg.build_tint)  # off by default
        first = ghb.build_settings(self.cfg)
        self.cfg.build_tint = True
        self.assertNotEqual(first, ghb.build_settings(self.cfg))


class MaskInputTests(unittest.TestCase):
    def test_auto_prefers_a_painted_mask(self):
        self.assertEqual(ghb.choose_mask_layer(
            {"height": (-60, 80), "mask": (0, 0.7)}), ("mask", 0.0, 1.0))

    def test_auto_falls_back_to_height_for_empty_mask(self):
        # e.g. a heightfield_noise used as a procedural mask
        self.assertEqual(ghb.choose_mask_layer(
            {"height": (-60, 80), "mask": (0, 0)}), ("height", -60.0, 80.0))

    def test_auto_single_volume_and_out_of_range_mask(self):
        self.assertEqual(ghb.choose_mask_layer({"density": (0, 5)}),
                         ("density", 0.0, 5.0))
        self.assertEqual(ghb.choose_mask_layer({"mask": (-1, 3)}),
                         ("mask", -1.0, 3.0))  # stretched, not clamped

    def test_constant_layers(self):
        layer, low, high = ghb.choose_mask_layer({"height": (5, 5)}, "height")
        self.assertTrue(low < 5 <= high)  # maps to 1
        layer, low, high = ghb.choose_mask_layer({"height": (0, 0)}, "height")
        self.assertTrue(low <= 0 < high)  # maps to 0

    def test_explicit_layer(self):
        self.assertEqual(ghb.choose_mask_layer(
            {"height": (0, 10), "mask": (0, 1)}, "height")[0], "height")
        with self.assertRaises(ValueError):
            ghb.choose_mask_layer({"mask": (0, 1)}, "flow")
        with self.assertRaises(ValueError):
            ghb.choose_mask_layer({})

    def _project(self, tmp, mask_path):
        cfg = ghb.BridgeConfig(bridge_dir=os.path.join(tmp, "b"),
                               gaea_project=os.path.join(tmp, "p.terrain"))
        nodes = {
            "828": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 828,
                    "Name": "File", "FileName": cfg.input_path},
            "883": {"$type": "QuadSpinner.Gaea.Nodes.File, Gaea.Nodes", "Id": 883,
                    "Name": "File", "FileName": mask_path},
            "363": {"$type": "QuadSpinner.Gaea.Nodes.Erosion2, Gaea.Nodes",
                    "Id": 363, "Name": "Erosion2", "Ports": {"$values": [
                        {"Name": "In", "Record": {"From": 828, "ToPort": "In"}},
                        {"Name": "Mask", "Record": {"From": 883, "ToPort": "Mask"}}]}},
            "475": {"$type": "QuadSpinner.Gaea.Nodes.Export, Gaea.Nodes",
                    "Name": "output_height", "Location": "Custom",
                    "OutputPath": cfg.output_dir},
        }
        with open(cfg.gaea_project, "w", encoding="utf-8") as handle:
            json.dump({"Assets": {"$values": [{"Terrain": {"Nodes": nodes}}]}}, handle)
        return cfg

    def test_mask_file_detected_and_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._project(tmp, "")
            with open(cfg.gaea_project, encoding="utf-8") as handle:
                masks = ghb.mask_file_nodes(json.load(handle))
            self.assertEqual([m["Id"] for m in masks], [883])
            problems = " ".join(ghb.check_project_paths(cfg))
            self.assertIn("Mask port", problems)
            self.assertIn("input_mask.exr", problems)
            # Template mode fixes it in the copy instead of complaining.
            self.assertEqual(ghb.check_project_paths(cfg, fix_mask_paths=True), [])

    def test_mask_file_ok_when_pointing_to_the_mask(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._project(tmp, "")
            cfg = self._project(tmp, cfg.mask_input_path)
            self.assertEqual(ghb.check_project_paths(cfg), [])

    def test_template_copy_points_mask_file_to_the_mask(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._project(tmp, "")
            dst = os.path.join(tmp, "copy.terrain")
            self.assertIn("mask file", ghb.write_template_copy(cfg, dst))
            with open(dst, encoding="utf-8") as handle:
                data = json.load(handle)
            mask = ghb.mask_file_nodes(data)[0]
            self.assertTrue(ghb._same_path(mask["FileName"], cfg.mask_input_path))
            height = data["Assets"]["$values"][0]["Terrain"]["Nodes"]["828"]
            self.assertTrue(ghb._same_path(height["FileName"], cfg.input_path))


class PostprocessSnippetTests(unittest.TestCase):
    ENC = {"span": 500.0, "offset": -62.5, "max_value": 0.3}

    def test_full_snippet(self):
        vex = ghb.import_postprocess_snippet(
            self.ENC, {"wear": 0.05, "flow": 1.0}, "wear"
        )
        self.assertIn("f@height = f@height * 500.0 + -62.5;", vex)
        self.assertIn("f@wear = clamp(f@wear / 0.05, 0, 1);", vex)
        self.assertIn("f@flow = clamp(f@flow / 1.0, 0, 1);", vex)
        self.assertTrue(vex.rstrip().endswith("f@mask = f@wear;"))

    def test_skips_empty_masks_and_optional_parts(self):
        vex = ghb.import_postprocess_snippet(None, {"sediment": 0.0}, "")
        self.assertNotIn("height", vex)
        self.assertNotIn("sediment", vex)  # all-zero layer: nothing to normalize
        self.assertNotIn("f@mask", vex)


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=self.tmp)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_removes_input_and_manifest_keeps_outputs(self):
        _write(self.cfg.input_path)
        _write(self.cfg.manifest_path)
        for layer in self.cfg.output_maps:
            _write(self.cfg.output_path(layer))
        removed = ghb.cleanup_temp(self.cfg, remove_input=True, remove_outputs=False)
        self.assertFalse(os.path.isfile(self.cfg.input_path))
        self.assertFalse(os.path.isfile(self.cfg.manifest_path))
        self.assertTrue(os.path.isfile(self.cfg.output_path("height")))
        self.assertIn(self.cfg.input_path, removed)

    def test_remove_outputs_option(self):
        for layer in self.cfg.output_maps:
            _write(self.cfg.output_path(layer))
        ghb.cleanup_temp(self.cfg, remove_input=False, remove_outputs=True)
        self.assertFalse(os.path.isfile(self.cfg.output_path("flow")))

    def test_never_deletes_outside_bridge_dir(self):
        # A sibling of bridge_dir, reached via a relative input_name that escapes it.
        parent = os.path.dirname(self.tmp)
        outside = os.path.join(parent, "precious.exr")
        _write(outside)
        try:
            cfg = ghb.BridgeConfig(
                bridge_dir=self.tmp,
                input_name=os.path.join("..", "precious.exr"),
            )
            # Sanity: the crafted input really does resolve outside bridge_dir.
            self.assertFalse(ghb._is_within(cfg.input_path, cfg.bridge_dir))
            removed = ghb.cleanup_temp(cfg, remove_input=True)
            self.assertTrue(os.path.isfile(outside), "file outside bridge_dir deleted")
            self.assertNotIn(outside, removed)
        finally:
            if os.path.isfile(outside):
                os.remove(outside)

    def test_is_within_helper(self):
        self.assertTrue(ghb._is_within(os.path.join(self.tmp, "a", "b"), self.tmp))
        self.assertFalse(ghb._is_within(os.path.dirname(self.tmp), self.tmp))


class ExportGuardTests(unittest.TestCase):
    """A failed or truncated export never reaches Gaea as a flat terrain."""

    ENC = {"offset": -105.0, "span": 628.0, "max_value": 0.25}

    def test_parse_stats(self):
        text = ("x.exr : 5024 x 5024, 1 channel, float openexr\n"
                "    Stats Min: 0.000000 (float)\n    Stats Max: 0.250100 (float)\n"
                "    Stats Avg: 0.1 (float)\n")
        self.assertEqual(ghb.parse_stats_range(text), (0.0, 0.2501))
        rgb = "    Stats Min: 0.1 0.1 0.1 (float)\n    Stats Max: 0.2 0.2 0.2 (float)\n"
        self.assertEqual(ghb.parse_stats_range(rgb), (0.1, 0.2))
        self.assertIsNone(ghb.parse_stats_range("oiiotool ERROR: read"))

    def test_check_values(self):
        self.assertEqual(ghb.check_values((0.0, 0.25), self.ENC), "")
        # The user's failed Thermal2 export: all zeros for a 157 m relief.
        self.assertIn("all values are 0.0000", ghb.check_values((0.0, 0.0), self.ENC))
        self.assertIn("can't be read", ghb.check_values(None, self.ENC))
        self.assertIn("expected 0..0.2500", ghb.check_values((0.0, 0.9), self.ENC))
        self.assertIn("expected", ghb.check_values((0.0, 0.05), self.ENC))  # too low
        flat = dict(self.ENC, max_value=0.0)
        self.assertEqual(ghb.check_values((0.0, 0.0), flat), "")

    def test_write_failure_messages(self):
        warnings = ("Cook error in input: flip1.",
                    'Failed closing file "x.exr : No space left on device".',
                    "Render failed.")
        message = ghb.write_failure(warnings)
        self.assertIn("No space left on device", message)
        self.assertIn("Render failed", message)
        self.assertEqual(ghb.write_failure(("Some harmless note.",)), "")
        self.assertEqual(ghb.write_failure(()), "")

    def test_disk_space(self):
        path = os.path.join(tempfile.gettempdir(), "input_height.exr")
        ghb.check_disk_space(path, (5024, 5024), "fp32", free=10 * 1024 ** 3)
        # The user's failed export: 5024 x 5024 float with ~0.49 GB free.
        with self.assertRaises(RuntimeError) as raised:
            ghb.check_disk_space(path, (5024, 5024), "fp32", free=500 * 1024 ** 2)
        self.assertIn("Not enough disk space", str(raised.exception))
        self.assertIn("500.0 MB free", str(raised.exception))
        # a half-float mask needs half as much data
        ghb.check_disk_space(path, (5024, 5024), "fp16", free=500 * 1024 ** 2)


class FootprintTests(unittest.TestCase):
    """Where the import puts Gaea's square result back."""

    def test_footprint_from_manifest(self):
        manifest = {"footprint": {"center": [350.0, -150.0], "size": [2000.0, 1200.0]},
                    "houdini_width": 2000.0}
        self.assertEqual(ghb.footprint_from_manifest(manifest),
                         (350.0, -150.0, 2000.0, 1200.0))

    def test_older_manifest_falls_back_to_centered_square(self):
        self.assertEqual(ghb.footprint_from_manifest({"houdini_width": 1500.0}),
                         (0.0, 0.0, 1500.0, 1500.0))
        self.assertEqual(ghb.footprint_from_manifest(None), (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(ghb.footprint_from_manifest({"footprint": {"center": [1]}}),
                         (0.0, 0.0, 0.0, 0.0))


class InputReuseTests(unittest.TestCase):
    """Export skips rewriting an input EXR whose source didn't change."""

    ENC = {"offset": -10.0, "span": 200.0, "max_value": 0.08}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = {"height": os.path.join(self.tmp, "input_height.exr"),
                      "mask": os.path.join(self.tmp, "input_mask.exr")}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_keys_follow_what_each_file_is_written_from(self):
        base = ghb.input_keys("h1", self.ENC, (2048, 2048), "m1")
        self.assertEqual(base, ghb.input_keys("h1", dict(self.ENC), [2048, 2048], "m1"))
        other_height = ghb.input_keys("h2", self.ENC, (2048, 2048), "m1")
        self.assertNotEqual(base["height"], other_height["height"])
        self.assertEqual(base["mask"], other_height["mask"])  # mask unaffected
        other_mask = ghb.input_keys("h1", self.ENC, (2048, 2048), "m2")
        self.assertEqual(base["height"], other_mask["height"])
        self.assertNotEqual(base["mask"], other_mask["mask"])
        rescaled = ghb.input_keys("h1", dict(self.ENC, span=300.0), (2048, 2048), "m1")
        self.assertNotEqual(base["height"], rescaled["height"])  # encoding counts
        smaller = ghb.input_keys("h1", self.ENC, (1024, 1024), "m1")
        self.assertNotEqual(base["height"], smaller["height"])
        self.assertNotEqual(base["mask"], smaller["mask"])

    def test_reuse_needs_same_key_and_the_file(self):
        keys = ghb.input_keys("h1", self.ENC, (512, 512), "m1")
        manifest = {"input_keys": dict(keys)}
        self.assertEqual(ghb.reusable_inputs(manifest, keys, self.paths), set())
        _write(self.paths["height"])
        _write(self.paths["mask"])
        self.assertEqual(ghb.reusable_inputs(manifest, keys, self.paths),
                         {"height", "mask"})
        changed = ghb.input_keys("h2", self.ENC, (512, 512), "m1")
        self.assertEqual(ghb.reusable_inputs(manifest, changed, self.paths), {"mask"})
        # no manifest (first export, Clear Cache) or one from an older bridge
        self.assertEqual(ghb.reusable_inputs(None, keys, self.paths), set())
        self.assertEqual(ghb.reusable_inputs({"signature": "x"}, keys, self.paths), set())
        _write(self.paths["mask"], b"")  # an empty file is never kept
        self.assertEqual(ghb.reusable_inputs(manifest, keys, self.paths), {"height"})


class ClearCacheTests(unittest.TestCase):
    """Clear Unused / Clear All: exactly the files bridges wrote, nothing else."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = ghb.BridgeConfig(bridge_dir=os.path.join(self.tmp, "b"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _bridge_files(self):
        out = self.cfg.output_dir
        files = [self.cfg.input_path, self.cfg.mask_input_path, self.cfg.manifest_path,
                 ghb.template_build_path(self.cfg),
                 os.path.join(out, "output_height.exr"),
                 os.path.join(out, " Output_Flow.exr"),        # Gaea's odd naming
                 os.path.join(out, "output_wear.tif"),         # other export format
                 os.path.join(out, " output_tint_combine.exr")]
        for path in files:
            _write(path, b"x" * 10)
        display = os.path.join(self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR)
        os.makedirs(display)
        link = os.path.join(display, "tint_1_10.exr")
        os.link(files[-1], link)  # display copies are hard links
        return files + [link]

    def test_lists_only_bridge_files(self):
        expected = self._bridge_files()
        foreign = [os.path.join(self.cfg.output_dir, "notes.txt"),
                   os.path.join(self.cfg.output_dir, "my_render.exr"),
                   os.path.join(self.cfg.bridge_dir, "keep.hip"),
                   os.path.join(self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR, "other.exr")]
        for path in foreign:
            _write(path)
        self.assertEqual(sorted(map(os.path.normcase, ghb.cache_files(self.cfg))),
                         sorted(map(os.path.normcase, expected)))

    def test_clear_deletes_and_reports_size_once_per_link(self):
        files = self._bridge_files()
        keep = os.path.join(self.cfg.output_dir, "my_render.exr")
        _write(keep)
        self.assertEqual(ghb.cache_size(files), 10 * (len(files) - 1))
        result = ghb.clear_cache_folders([self.cfg.bridge_dir], self.tmp)
        self.assertEqual(len(result["removed"]), len(files))
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["bytes"], 10 * (len(files) - 1))
        self.assertFalse(any(os.path.exists(p) for p in files))
        self.assertTrue(os.path.isfile(keep))
        self.assertFalse(os.path.isdir(
            os.path.join(self.cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR)))
        self.assertEqual(ghb.cache_files(self.cfg), [])

    def test_supercolor_outputs_and_display(self):
        cfg = ghb.BridgeConfig(bridge_dir=self.cfg.bridge_dir,
                               output_maps=ghb.output_maps_for_kind("SuperColor"))
        sc = os.path.join(cfg.output_dir, "output_supercolor.exr")
        shown = os.path.join(cfg.bridge_dir, ghb.TINT_DISPLAY_SUBDIR, "supercolor_5_1.exr")
        height = os.path.join(cfg.output_dir, "output_height.exr")  # not its output
        for path in (sc, shown, height):
            _write(path)
        listed = ghb.cache_files(cfg)
        self.assertIn(sc, listed)
        self.assertIn(shown, listed)
        self.assertNotIn(height, listed)

    def test_clear_removes_the_emptied_folders(self):
        self._bridge_files()
        result = ghb.clear_cache_folders([self.cfg.bridge_dir], self.tmp)
        self.assertFalse(os.path.exists(self.cfg.bridge_dir))  # output/ and all
        self.assertEqual(result["folders"], 1)

    def _layout(self):
        """gh_bridge with a scene node's folder, a deleted node's and an empty
        leftover; returns (root, live config, deleted node's folder)."""
        root = os.path.join(self.tmp, "gh_bridge")
        live = ghb.BridgeConfig(bridge_dir=os.path.join(root, "gaea_erosion2_bridge1"))
        _write(live.input_path, b"x" * 10)
        _write(live.manifest_path)
        _write(os.path.join(live.output_dir, "output_height.exr"), b"x" * 10)
        old = os.path.join(root, "gaea_thermal2_bridge1")
        for name in ("input_height.exr", "gh_bridge_manifest.json", "output/output_wear.exr"):
            _write(os.path.join(old, name))
        os.makedirs(os.path.join(root, "gaea_erosion1_bridge1", "output"))
        return root, live, old

    def test_clear_unused_keeps_the_scene_nodes_folders(self):
        root, live, old = self._layout()
        unused = ghb.unused_cache_folders(root, [live.bridge_dir + os.sep])
        self.assertEqual(sorted(os.path.basename(f) for f in unused),
                         ["gaea_erosion1_bridge1", "gaea_thermal2_bridge1"])
        ghb.clear_cache_folders(unused, root)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(os.path.join(root, "gaea_erosion1_bridge1")))
        self.assertTrue(os.path.isfile(live.input_path))  # the scene node's cache stays
        self.assertEqual(ghb.unused_cache_folders(root, [live.bridge_dir]), [])

    def test_clear_all_cleans_every_bridge_folder_and_nothing_else(self):
        root = os.path.join(self.tmp, "gh_bridge")
        live = ghb.BridgeConfig(bridge_dir=os.path.join(root, "gaea_erosion2_bridge1"))
        _write(live.input_path, b"x" * 10)
        _write(live.manifest_path)
        _write(os.path.join(live.output_dir, "output_height.exr"), b"x" * 10)
        # A deleted Thermal2 node's folder, with its extra mask input.
        old = os.path.join(root, "gaea_thermal2_bridge1")
        for name in ("input_height.exr", "gh_bridge_manifest.json",
                     "input_sediment_removal.exr", "output/output_wear.exr"):
            _write(os.path.join(old, name))
        # Left by an earlier Clear Cache: only an empty output folder.
        empty = os.path.join(root, "gaea_erosion1_bridge1", "output")
        os.makedirs(empty)
        # Not a bridge's: no marker file, so untouched even with a matching name.
        other = os.path.join(root, "my_stuff")
        _write(os.path.join(other, "output", "output_height.exr"))
        # The user's own file in a bridge folder keeps that folder.
        mine = os.path.join(live.output_dir, "my_render.exr")
        _write(mine)

        folders = ghb.bridge_cache_folders(root)
        self.assertEqual(sorted(os.path.basename(f) for f in folders),
                         ["gaea_erosion1_bridge1", "gaea_erosion2_bridge1",
                          "gaea_thermal2_bridge1"])
        result = ghb.clear_cache_folders(folders, root)
        self.assertEqual(result["folders"], 3)
        self.assertEqual(len(result["removed"]), 7)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(os.path.dirname(empty)))
        self.assertTrue(os.path.isfile(mine))
        self.assertFalse(os.path.exists(live.input_path))
        self.assertTrue(os.path.isfile(os.path.join(other, "output", "output_height.exr")))
        self.assertTrue(os.path.isdir(root))  # the root itself stays
        self.assertEqual(ghb.clear_cache_folders(
            ghb.bridge_cache_folders(root), root)["removed"], [])

    def test_empty_folder_and_sizes(self):
        self.assertEqual(ghb.cache_files(self.cfg), [])
        self.assertEqual(ghb.clear_cache_folders([self.cfg.bridge_dir])["removed"], [])
        self.assertEqual(ghb.format_size(512), "512 bytes")
        self.assertEqual(ghb.format_size(3 * 1024 * 1024), "3.0 MB")
        self.assertEqual(ghb.format_size(5 * 1024 ** 3), "5.0 GB")


class _GraphNode:
    """A node in a fake SOP network: inputs(), sessionId(), parm(), isBypassed()."""

    _ids = iter(range(1, 10000))

    def __init__(self, name, bridge=False, bypassed=False, inputs=()):
        self._name = name
        self._id = next(self._ids)
        self._bridge = bridge
        self._bypassed = bypassed
        self._inputs = list(inputs)

    def name(self):
        return self._name

    def sessionId(self):  # noqa: N802 (mirrors the hou API)
        return self._id

    def inputs(self):
        return tuple(self._inputs)

    def isBypassed(self):  # noqa: N802
        return self._bypassed

    def parm(self, name):
        return _FakeParm(0) if self._bridge and name in ghb.BRIDGE_MARKER_PARMS else None


class BuildChainOrderTests(unittest.TestCase):
    def test_upstream_bridges_in_dependency_order(self):
        # noise -> A -> distort -> B -> C, with a mask branch noise -> M -> C (input 2)
        noise = _GraphNode("noise")
        a = _GraphNode("A", bridge=True, inputs=[noise])
        distort = _GraphNode("distort", inputs=[a])
        b = _GraphNode("B", bridge=True, inputs=[distort])
        m = _GraphNode("M", bridge=True, inputs=[noise])
        c = _GraphNode("C", bridge=True, inputs=[b, m])
        order = [n.name() for n in ghb.upstream_bridges(c)]
        self.assertEqual(order[-1], "C")
        self.assertEqual(sorted(order), ["A", "B", "C", "M"])
        self.assertLess(order.index("A"), order.index("B"))

    def test_shared_upstream_built_once_and_bypassed_skipped(self):
        noise = _GraphNode("noise")
        a = _GraphNode("A", bridge=True, inputs=[noise])
        off = _GraphNode("off", bridge=True, bypassed=True, inputs=[a])
        c = _GraphNode("C", bridge=True, inputs=[off, a])  # A reached twice
        self.assertEqual([n.name() for n in ghb.upstream_bridges(c)], ["A", "C"])

    def test_node_alone_and_unwired_inputs(self):
        c = _GraphNode("C", bridge=True, inputs=[None])
        self.assertEqual([n.name() for n in ghb.upstream_bridges(c)], ["C"])

    def test_deep_network_without_recursion_limit(self):
        prev = _GraphNode("start")
        for i in range(3000):
            prev = _GraphNode("n{}".format(i), bridge=(i % 1000 == 0), inputs=[prev])
        order = [n.name() for n in ghb.upstream_bridges(prev)]
        self.assertEqual(order, ["n0", "n1000", "n2000", "n2999"])


class HeightScaleTests(unittest.TestCase):
    TERRAIN = {
        "$id": "1",
        "Assets": {"$values": [{"Terrain": {
            "Nodes": {"741": {"Width": 1, "Name": "not the definition"}},
            "Width": 5000.0, "Height": 2500.0, "Ratio": 0.5,
        }}]},
    }

    def _terrain_file(self, tmp, data):
        path = os.path.join(tmp, "p.terrain")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return path

    def test_reads_terrain_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._terrain_file(tmp, self.TERRAIN)
            self.assertEqual(ghb.read_gaea_terrain_size(path), (5000.0, 2500.0))

    def test_unreadable_terrain_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.terrain")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("not json")
            self.assertIsNone(ghb.read_gaea_terrain_size(bad))
            self.assertIsNone(ghb.read_gaea_terrain_size(os.path.join(tmp, "nope")))
            self.assertIsNone(ghb.read_gaea_terrain_size(""))

    def test_world_size_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._terrain_file(tmp, self.TERRAIN)
            explicit = ghb.BridgeConfig(gaea_project=path, gaea_width=1000,
                                        gaea_height=400)
            self.assertEqual(ghb.gaea_world_size(explicit), (1000.0, 400.0, "config"))
            project = ghb.BridgeConfig(gaea_project=path)
            self.assertEqual(ghb.gaea_world_size(project), (5000.0, 2500.0, "project"))
        default = ghb.BridgeConfig(gaea_project="")
        self.assertEqual(
            ghb.gaea_world_size(default),
            (ghb.GAEA_DEFAULT_WIDTH, ghb.GAEA_DEFAULT_HEIGHT, "default"),
        )

    def test_encoding_preserves_proportions(self):
        # 1000-unit Houdini terrain, relief -63..85, Gaea world 5000 x 2500 m.
        enc = ghb.height_encoding(-63.0, 85.0, 1000.0, 5000.0, 2500.0)
        self.assertAlmostEqual(enc["span"], 500.0)
        self.assertAlmostEqual(enc["offset"], -63.0)
        self.assertAlmostEqual(enc["max_value"], 148.0 / 500.0)
        # Relief/width ratio in Houdini == ratio Gaea will display.
        gaea_relief_m = enc["max_value"] * 2500.0
        self.assertAlmostEqual(gaea_relief_m / 5000.0, 148.0 / 1000.0)
        # Round trip: h -> v -> h.
        v = (40.0 - enc["offset"]) / enc["span"]
        self.assertAlmostEqual(v * enc["span"] + enc["offset"], 40.0)

    def test_encoding_flags_relief_taller_than_gaea(self):
        enc = ghb.height_encoding(0.0, 900.0, 1000.0, 5000.0, 2500.0)
        self.assertGreater(enc["max_value"], 1.0)

    def test_encoding_rejects_zero_sizes(self):
        with self.assertRaises(ValueError):
            ghb.height_encoding(0.0, 1.0, 0.0, 5000.0, 2500.0)


class _FakeParm:
    def __init__(self, value):
        self._value = value

    def eval(self):
        return self._value

    def evalAsString(self):  # noqa: N802 (mirrors the hou API)
        return str(self._value)


class _FakeNode:
    """Stands in for an HDA instance: parm(name) -> parm or None."""

    def __init__(self, values):
        self._parms = {k: _FakeParm(v) for k, v in values.items()}

    def parm(self, name):
        return self._parms.get(name)

    def parmTuple(self, name):  # noqa: N802 (mirrors the hou API)
        return self._parms.get(name)


class NodeOverridesTests(unittest.TestCase):
    HDA_VALUES = {
        "downsample": "3",
        "gaea_width": 1000.0,
        "gaea_height": 500.0,
        "mask_layer": "wear",
        "bridge_dir": "/bridge",
        "gaea_project": "/p.terrain",
        "gaea_exe": "/Gaea.exe",
    }

    def test_full_node(self):
        cfg = ghb.BridgeConfig.load(
            path="", overrides=ghb.overrides_from_node(_FakeNode(self.HDA_VALUES))
        )
        self.assertEqual(cfg.bridge_dir, "/bridge")
        self.assertEqual(cfg.downsample, 3)
        self.assertEqual(cfg.gaea_exe, "/Gaea.exe")
        self.assertEqual((cfg.gaea_width, cfg.gaea_height), (1000.0, 500.0))
        self.assertEqual(cfg.mask_layer, "wear")
        # The node no longer filters layers: everything found is imported.
        self.assertEqual(cfg.output_maps, ghb.DEFAULT_OUTPUT_MAPS)

    def test_mask_none_means_no_viewport_mask(self):
        overrides = ghb.overrides_from_node(_FakeNode({"mask_layer": "none"}))
        cfg = ghb.BridgeConfig.load(path="", overrides=overrides)
        self.assertEqual(cfg.mask_layer, "")

    def test_missing_parms_fall_back_to_defaults(self):
        overrides = ghb.overrides_from_node(_FakeNode({}))
        cfg = ghb.BridgeConfig.load(path="", overrides=overrides)
        self.assertEqual(cfg.bridge_dir, ghb.DEFAULT_BRIDGE_DIR)
        self.assertEqual(cfg.downsample, 1)
        self.assertEqual((cfg.gaea_width, cfg.gaea_height), (0.0, 0.0))
        self.assertEqual(cfg.mask_layer, ghb.DEFAULT_MASK_LAYER)
        self.assertEqual(cfg.output_maps, ghb.DEFAULT_OUTPUT_MAPS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
