"""Exporter contracts tested with synthetic source and live-proxy substitutes."""
import hashlib
import importlib.util
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "export_rs_api", Path(__file__).resolve().parents[1] / "tools" / "export_rs_api.py")
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


class ExportTests(unittest.TestCase):
    def test_source_overloads_defaults_properties_aliases_and_no_execution(self):
        source = '''from typing import overload
from somewhere import Beam as BeamAlias
raise RuntimeError("source must never be imported")
class Beam:
    def __getitem__(self, key: str) -> "Segment": ...
    @overload
    def Compute(self, dose: float, /, *, force: bool = False) -> None: ...
    @overload
    def Compute(self, dose: list, /, *, force: bool = False) -> list: ...
    def Dynamic(self, *args, **kwargs): ...
    @property
    def Count(self) -> int: ...
    @Count.setter
    def Count(self, value: int) -> None: ...
    @staticmethod
    def Make(self: str, maybe=None) -> "Beam": ...
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "api.pyi"
            path.write_text(source)
            c = exporter.Collector()
            c.scan_location(path, "rs_test")
        overloads = [r for r in c.records if r["name"] == "Compute"]
        self.assertEqual(len(overloads), 2)
        self.assertNotEqual(overloads[0]["id"], overloads[1]["id"])
        self.assertEqual([p["name"] for p in overloads[0]["arguments"]], ["dose", "force"])
        self.assertEqual(overloads[0]["arguments"][0]["kind"], "POSITIONAL_ONLY")
        self.assertTrue(overloads[0]["arguments"][0]["required"])
        self.assertEqual(overloads[0]["arguments"][1]["default"]["value"], False)
        self.assertEqual(overloads[0]["returns"]["type"], "None")
        self.assertEqual(len([r for r in c.records if r["name"] == "Count"]), 2)
        make = next(r for r in c.records if r["name"] == "Make")
        self.assertEqual(make["arguments"][0]["name"], "self")
        self.assertEqual(make["arguments"][1]["default"],
                         {"known": True, "expression": "None", "value": None})
        self.assertEqual(next(r for r in c.records if r["name"] == "Dynamic")["signature_status"], "variadic")
        self.assertTrue(any(r["name"] == "__getitem__" for r in c.records))
        self.assertTrue(any(r["kind"] == "import_alias" and r["name"] == "BeamAlias" for r in c.records))

    def test_no_property_reads_no_method_calls_and_dynamic_paths_restricted(self):
        calls = []
        class Proxy:
            @property
            def PatientName(self):
                calls.append("property read")
                raise AssertionError("must not read values")
            def Save(self, force=False) -> None:
                calls.append("Save called")
            def __dir__(self):
                return ["Save", "PatientName", "DangerousDynamic"]
            def __getattr__(self, name):
                calls.append("dynamic:" + name)
                raise RuntimeError("PATIENT_PRIVATE_VALUE")
        c = exporter.Collector()
        c.inspect_object(Proxy(), "Patient", ("Save",))
        self.assertEqual(calls, [])
        save = next(r for r in c.records if r["name"] == "Save")
        self.assertEqual(save["returns"]["type"], "None")
        self.assertEqual([p["name"] for p in save["arguments"]], ["force"])
        unknown = next(r for r in c.records if r["name"] == "DangerousDynamic")
        self.assertEqual(unknown["kind"], "unresolved_member")
        prop = next(r for r in c.records if r["name"] == "PatientName")
        self.assertEqual(prop["kind"], "property")
        self.assertFalse(prop["write_access"])

    def test_dynamic_method_doc_preserved_without_calling(self):
        class Method:
            __doc__ = ":type RoiName: str\n:rtype: list[float]"
            def __call__(self, *args, **kwargs):
                raise AssertionError("must never call method")
        class Proxy:
            def __dir__(self):
                return ["Query"]
            def __getattr__(self, name):
                if name == "Query":
                    return Method()
                raise AttributeError(name)
        c = exporter.Collector()
        c.inspect_object(Proxy(), "BeamSet.FractionDose", ("Query",))
        result = c.records[0]
        self.assertEqual(result["signature_status"], "variadic")
        self.assertEqual(result["returns"]["type"], "list[float]")
        self.assertEqual(result["returns"]["source"], "docstring_sphinx")

    def test_empty_and_unavailable_roots_and_exception_values_omitted(self):
        module = types.ModuleType("fake_rs")
        def get_current(name):
            if name == "Patient":
                return None
            if name == "Case":
                return types.SimpleNamespace(PatientModel=None)
            raise RuntimeError("PATIENT_PRIVATE_VALUE")
        module.get_current = get_current
        c = exporter.Collector()
        c.runtime(module, (("Case.PatientModel", ("CreateRoi",)),))
        self.assertEqual(c.root_status[0], {"root": "Patient", "status": "not_selected"})
        self.assertTrue(any(r["category"] == "reviewed_path_unavailable" for r in c.diagnostics))
        self.assertNotIn("PATIENT_PRIVATE_VALUE", json.dumps(c.diagnostics))
        self.assertNotIn("PATIENT_PRIVATE_VALUE", json.dumps(c.root_status))

    def test_signature_unavailable_does_not_drop_documentation(self):
        class Method:
            __doc__ = "Parameters:\n  RoiName (str)\nReturns:\n  float[]"
            __signature__ = "not an inspect.Signature"
            def __call__(self):
                raise AssertionError()
        module = types.ModuleType("fake")
        module.Query = Method()
        c = exporter.Collector()
        c.inspect_member(module, "fake", "Query")
        self.assertEqual(c.records[0]["signature_status"], "unknown")
        self.assertIn("RoiName", c.records[0]["documentation"])
        self.assertEqual(c.records[0]["returns"]["status"], "described")
        self.assertIsNone(c.records[0]["returns"]["type"])
        self.assertEqual(c.records[0]["returns"]["description"], "float[]")

    def test_proxy_docstring_signature_and_partial_sphinx_arguments(self):
        class Method:
            __doc__ = "Query(RoiName: str, *, Force=False) -> list[float]"
            def __call__(self, *args, **kwargs):
                raise AssertionError()
        class Partial:
            __doc__ = ":param RoiName: ROI to query\n:type RoiName: str\n:rtype: float"
            def __call__(self, *args, **kwargs):
                raise AssertionError()
        module = types.ModuleType("fake")
        module.Query = Method()
        module.Partial = Partial()
        c = exporter.Collector()
        c.inspect_member(module, "fake", "Query")
        c.inspect_member(module, "fake", "Partial")
        query, partial = c.records
        self.assertEqual(query["signature_status"], "documented")
        self.assertEqual(query["returns"]["type"], "list[float]")
        self.assertEqual(query["arguments"][1]["default"]["value"], False)
        self.assertEqual(partial["signature_status"], "partial_documentation")
        self.assertEqual(partial["arguments"][0]["type"], "str")
        self.assertIsNone(partial["arguments"][0]["required"])

    def test_runtime_staticmethod_keeps_first_argument(self):
        def build(self: str):
            raise AssertionError()

        class Model:
            Build = staticmethod(build)
        c = exporter.Collector()
        c.inspect_member(Model(), "Case", "Build")
        self.assertEqual(c.records[0]["arguments"][0]["name"], "self")

    def test_file_byte_member_and_time_limits_and_parse_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.pyi").write_text("def One(): ...\ndef Two(): ...\n")
            (root / "b.pyi").write_text("def Three(): ...\n")
            (root / "broken.pyi").write_text("def Invalid(:\n")
            c = exporter.Collector(max_members=1)
            c.scan_location(root, "rs")
            self.assertEqual(len(c.records), 1)
            self.assertIn("member_count", c.limits)
            c = exporter.Collector(max_files=1)
            c.scan_location(root, "rs")
            self.assertEqual(len(c.files), 1)
            self.assertIn("source_file_count", c.limits)
            c = exporter.Collector(max_source_bytes=1)
            c.scan_location(root, "rs")
            self.assertIn("source_bytes", c.limits)
            c = exporter.Collector()
            c.scan_location(root, "rs")
            self.assertTrue(any(e["exception_type"] == "SyntaxError" for e in c.diagnostics))
            c = exporter.Collector(max_seconds=1)
            c.started -= 2
            c.scan_location(root, "rs")
            self.assertEqual(c.records, [])
            self.assertIn("elapsed_time", c.limits)

    def test_export_schema_manifest_unknown_coverage_and_unique_run_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "api.pyi"
            source.write_text("def Foo(value: int = 2) -> str: ...\n")
            args = ["--offline", "--metadata-dir", str(source), "--output", str(Path(tmp) / "output"),
                    "--rs-build", "Synthetic Build"]
            run = exporter.main(args)
            catalog = json.loads((run / "api_catalog.json").read_text())
            self.assertEqual(catalog["schema_version"], "1.0")
            self.assertEqual(catalog["environment"]["rs_build"], "Synthetic Build")
            self.assertEqual(catalog["members"][0]["returns"]["type"], "str")
            coverage = json.loads((run / "coverage.json").read_text())
            self.assertIsNone(coverage["total_api_coverage_percent"])
            self.assertEqual(coverage["scope"], "discovered_subset")
            self.assertFalse(coverage["runtime_interface_available"])
            manifest = json.loads((run / "manifest.json").read_text())
            self.assertEqual(len(manifest["files"]), 4)
            for name, digest in manifest["files"].items():
                self.assertEqual(hashlib.sha256((run / name).read_bytes()).hexdigest(), digest)
            self.assertNotEqual(run, exporter.main(args))

    def test_offline_does_not_import_rs_and_missing_rs_produces_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(exporter.importlib, "import_module", side_effect=ImportError("secret")) as imp:
            run = exporter.main(["--offline", "--output", tmp])
            imp.assert_not_called()
            self.assertEqual(json.loads((run / "coverage.json").read_text())["member_observations"], 0)
            run = exporter.main(["--output", tmp])
            self.assertEqual(imp.call_count, 2)
            diag = (run / "diagnostics.json").read_text()
            self.assertIn("no_rs_interface_loaded", diag)
            self.assertNotIn("secret", diag)

    def test_source_and_stub_ids_are_distinct_and_auto_discovery_reads_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for ext in ("py", "pyi"):
                (root / ("__init__." + ext)).write_text("def Foo(value: int) -> int: ...\n")
            module = types.ModuleType("fake_rs")
            module.__path__ = [str(root)]
            module.get_current = lambda name: None
            with patch.dict(exporter.sys.modules, {"fake_rs": module}):
                run = exporter.main(["--module", "fake_rs", "--output", str(root / "output")])
            data = json.loads((run / "api_catalog.json").read_text())
            ids = [r["id"] for r in data["members"]]
            self.assertEqual(len(ids), len(set(ids)))
            static = [r for r in data["members"] if r["source"]["method"] == "static_python_source"]
            self.assertEqual(len(static), 2)
            self.assertTrue(json.loads((run / "coverage.json").read_text())["runtime_interface_available"])

    def test_popup_saves_all_results_directly_in_selected_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            selected = Path(tmp) / "selected"
            selected.mkdir()
            source = Path(tmp) / "api.pyi"
            source.write_text("def Query(value: int) -> str: ...\n")
            (selected / "keep.txt").write_text("unrelated file")
            (selected / "keep-directory").mkdir()
            with patch.object(exporter, "choose_output_directory", return_value=selected) as picker, \
                    patch.object(exporter, "show_export_result") as popup:
                run = exporter.main(["--offline", "--metadata-dir", str(source)])
            picker.assert_called_once_with()
            self.assertEqual(run, selected)
            self.assertEqual((selected / "keep.txt").read_text(), "unrelated file")
            self.assertTrue(all((selected / name).is_file() for name in exporter.RESULT_FILES))
            self.assertFalse(any(selected.glob("rs_api_*")))
            manifest = json.loads((selected / "manifest.json").read_text())
            self.assertEqual(set(manifest["files"]), set(exporter.RESULT_FILES) - {"manifest.json"})
            popup.assert_called_once()

    def test_popup_cancellation_happens_before_rs_imports_or_writes(self):
        with patch.object(exporter, "choose_output_directory", return_value=None), \
                patch.object(exporter.importlib, "import_module") as importer, \
                patch.object(exporter.Collector, "write") as writer, \
                patch.object(exporter, "show_export_result") as popup:
            self.assertIsNone(exporter.main([]))
        importer.assert_not_called()
        writer.assert_not_called()
        popup.assert_not_called()

    def test_folder_picker_cancel_and_declined_replacement_destroy_window(self):
        from unittest.mock import MagicMock
        tk = types.ModuleType("tkinter")
        root = MagicMock()
        tk.Tk = MagicMock(return_value=root)
        tk.filedialog = types.SimpleNamespace(askdirectory=MagicMock())
        tk.messagebox = types.SimpleNamespace(askyesno=MagicMock(return_value=False))
        with tempfile.TemporaryDirectory() as tmp:
            selected = Path(tmp)
            marker = selected / "api_catalog.json"
            marker.write_text("original result")
            tk.filedialog.askdirectory.side_effect = [str(selected), ""]
            with patch.dict(exporter.sys.modules, {"tkinter": tk}):
                self.assertIsNone(exporter.choose_output_directory())
            tk.messagebox.askyesno.assert_called_once()
            root.destroy.assert_called_once()
            self.assertEqual(marker.read_text(), "original result")

    def test_save_error_popup_does_not_claim_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(exporter, "choose_output_directory", return_value=Path(tmp)), \
                    patch.object(exporter.Collector, "write", side_effect=PermissionError("no write access")), \
                    patch.object(exporter, "show_export_result") as popup, self.assertRaises(PermissionError):
                exporter.main(["--offline"])
            popup.assert_called_once()
            self.assertTrue(popup.call_args[1]["failed"])

    def test_raystation_object_help_recovers_methods_without_dynamic_lookup(self):
        help_text = """--------------------------------------------------------------------------
Help on dynamic ScriptObject
 |  Methods defined here:
 |
 |    QueryItems(..)
 |      Read item metadata.
 |      Example:
 |        NotAnApi()
 |      Parameters:
 |        Filter - Regular expression filter.
 |          Possible keys:
 |            *Name
 |            *Status
 |        lockMode - Lock mode (optional).
 |          Allowed values:
 |            Read - Open readonly.
 |            Write - Open for writing.
 |      Returns:
 |        A list of dictionaries.
 |          *Name
 |          *Status
 |
 |    GetNames()
 |      Returns:
 |        A list of names.
 |
 |  Data descriptors defined here:
 |    NeverRead - Descriptor documentation.
"""
        lookups = []
        class Proxy:
            __doc__ = help_text
            def __dir__(self):
                return ["QueryItems", "GetNames", "NeverRead"]
            def __getattr__(self, name):
                lookups.append(name)
                raise AssertionError("No dynamic method/property lookup allowed")
        c = exporter.Collector()
        c.inspect_object(Proxy(), "PatientDB", ("QueryItems",))
        self.assertEqual(lookups, [])
        methods = [r for r in c.records if r["kind"] == "method"]
        self.assertEqual({r["name"] for r in methods}, {"QueryItems", "GetNames"})
        query = next(r for r in methods if r["name"] == "QueryItems")
        self.assertEqual([p["name"] for p in query["arguments"]], ["Filter", "lockMode"])
        self.assertIn("*Name", query["arguments"][0]["description"])
        self.assertIn("Read - Open readonly", query["arguments"][1]["description"])
        self.assertIsNone(query["arguments"][1]["required"])
        self.assertIsNone(query["arguments"][1]["type"])
        self.assertFalse(query["arguments"][1]["default"]["known"])
        self.assertEqual(query["returns"]["status"], "described")
        self.assertIsNone(query["returns"]["type"])
        self.assertIn("A list of dictionaries.", query["returns"]["description"])
        names = next(r for r in methods if r["name"] == "GetNames")
        self.assertEqual(names["arguments"], [])
        self.assertEqual(names["signature_status"], "documented")
        self.assertEqual(next(r for r in c.records if r["name"] == "NeverRead")["kind"], "unresolved_member")

    def test_direct_method_sections_preserve_declared_types_and_unknown_returns(self):
        module = types.ModuleType("fake")
        def Query(Filter: str) -> list:
            """Query(Filter)
  Parameters:
    Filter - Filter expression.
  Returns:
    List of matches.
"""
            raise AssertionError()
        module.Query = Query
        c = exporter.Collector()
        c.inspect_member(module, "fake", "Query")
        r = c.records[0]
        self.assertEqual(r["arguments"][0]["type"], "builtins.str")
        self.assertTrue(r["arguments"][0]["required"])
        self.assertEqual(r["returns"]["type"], "builtins.list")
        self.assertEqual(r["returns"]["status"], "declared")
        self.assertEqual(r["returns"]["description"], "List of matches.")
        no_return = exporter.base_record("Case", "SetThing", "method", {"id": "test"})
        no_return["documentation"] = "SetThing(..)\n  Parameters:\n    Value - Value to set."
        exporter.add_doc_contract(no_return)
        self.assertEqual(no_return["returns"]["status"], "unknown")
        self.assertEqual(no_return["arguments"][0]["name"], "Value")

    def test_object_help_examples_are_not_signatures_and_reparse_rewrites_results(self):
        source = {"id": "runtime:BeamSet", "method": "raystation_object_help", "authority": "documented_runtime_surface"}
        record = exporter.base_record("BeamSet", "GenerateConformalArcSegments", "method", source)
        record["documentation"] = ("GenerateConformalArcSegments(..)\n  Example: \n"
                                   "    beam_set.GenerateConformalArcSegments(Beams=[\"beam1\", \"beam2\"])\n"
                                   "  Parameters:\n    Beams - Beams.\n    IgnoreSmartAngles - If true, no smart angles.")
        exporter.add_doc_contract(record)
        self.assertEqual([a["name"] for a in record["arguments"]], ["Beams", "IgnoreSmartAngles"])
        self.assertFalse(record["arguments"][0]["default"]["known"])  # an example value is not a default
        self.assertEqual(record["signature_status"], "partial_documentation")
        empty = exporter.base_record("Beam", "GetSSD", "method", source)
        empty["documentation"] = "GetSSD()\n  Example:\n    beam.GetSSD(Unit='cm')"
        exporter.add_doc_contract(empty)
        self.assertEqual((empty["arguments"], empty["signature_status"]), ([], "documented"))

        with tempfile.TemporaryDirectory() as tmp:
            c = exporter.Collector()
            stale = exporter.base_record("BeamSet", "GenerateConformalArcSegments", "method", source)
            stale.update(id="x", documentation=record["documentation"], signature_status="documented",
                         arguments=[{"name": "Beams", "kind": "KEYWORD", "type": None, "required": False}],
                         argument_source="docstring_signature")
            c.records = [stale]
            c.write(Path(tmp), {"rs_build": "unknown", "interface_module": "connect"}, allow_existing=True)
            exporter.reparse(tmp)
            catalog = json.loads((Path(tmp) / "api_catalog.json").read_text(encoding="utf-8"))
            member = catalog["members"][0]
            self.assertEqual([a["name"] for a in member["arguments"]], ["Beams", "IgnoreSmartAngles"])
            self.assertEqual((member["id"], catalog["environment"]["reparsed_with"]), ("x", exporter.EXPORTER_VERSION))
            self.assertIn("`IgnoreSmartAngles`", (Path(tmp) / "api_reference.md").read_text(encoding="utf-8"))

    def test_completion_popup_identifies_missing_patient_and_plan_context(self):
        module = types.ModuleType("fake_rs")
        def get_current(name):
            if name in ("PatientDB", "MachineDB", "ClinicDB"):
                return types.SimpleNamespace()
            raise RuntimeError("No current patient")
        module.get_current = get_current
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(exporter.sys.modules, {"fake_rs": module}), \
                patch.object(exporter, "choose_output_directory", return_value=Path(tmp)), \
                patch.object(exporter, "show_export_result") as popup:
            run = exporter.main(["--module", "fake_rs"])
            message = popup.call_args[0][1]
            self.assertIn("Patient/plan API collection is incomplete", message)
            self.assertIn("BeamSet", message)
            environment = json.loads((run / "api_catalog.json").read_text())["environment"]
            self.assertEqual(environment["exporter_version"], exporter.EXPORTER_VERSION)

    def test_object_help_overloads_and_nested_sections_keep_their_scope(self):
        help_text = """ |  Methods defined here:
 |    Query(..)
 |      Parameters:
 |        Settings - Settings to use.
 |          Returns:
 |            This heading belongs to Settings.
 |        Name - Item name.
 |      Returns:
 |        First result.
 |    Query()
 |      Returns:
 |        Second result.
"""
        parsed = exporter.raystation_help_methods(help_text)
        self.assertEqual(len(parsed["Query"]), 2)
        c = exporter.Collector()
        class Proxy:
            __doc__ = help_text
            def __dir__(self):
                return []
        c.inspect_object(Proxy(), "Case", ())
        self.assertEqual(len({r["id"] for r in c.records}), 2)
        self.assertEqual([p["name"] for p in c.records[0]["arguments"]], ["Settings", "Name"])
        self.assertEqual(c.records[0]["returns"]["description"], "First result.")
        self.assertEqual(c.records[1]["returns"]["description"], "Second result.")

    def test_instance_details_are_redacted_from_catalog_and_reference(self):
        class Proxy:
            __doc__ = """Help on dynamic ScriptObject
<<ScriptObject id=-123456, 'PRIVATE_PATIENT_LABEL_42'>>
 |  Methods defined here:
 |    Save()
 |      Saves state.
"""
            def __dir__(self):
                return ["Save"]
        c = exporter.Collector()
        c.inspect_object(Proxy(), "Patient", ())
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "export"
            c.write(output, {"rs_build": "synthetic", "interface_module": "fake"})
            for filename in exporter.RESULT_FILES:
                data = (output / filename).read_text()
                self.assertNotIn("PRIVATE_PATIENT_LABEL_42", data)
                self.assertNotIn("-123456", data)
            catalog = json.loads((output / "api_catalog.json").read_text())
            self.assertIn("instance details omitted", catalog["sources"][0]["documentation"])
            self.assertEqual(catalog["members"][0]["name"], "Save")
            self.assertEqual(catalog["members"][0]["source"]["line"], 4)
        self.assertEqual(exporter.text_doc("  <<ScriptObject id=9, 'NAME'"),
                         "<<ScriptObject instance details omitted>>")
        self.assertEqual(exporter.text_doc("Type documentation"), "Type documentation")

    def test_script_syntax_is_compatible_with_python38(self):
        import ast
        script = Path(exporter.__file__).read_text()
        ast.parse(script, feature_version=(3, 8))


if __name__ == "__main__":
    unittest.main()
