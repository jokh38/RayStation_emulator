import importlib.util
import unittest
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "tools" / "audit_public_script.py"
_SPEC = importlib.util.spec_from_file_location("audit_public_script", _TOOL)
audit_tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit_tool)


class StaticAuditTests(unittest.TestCase):
    def test_signatures_are_candidates_and_script_is_not_executed(self):
        source = b'''raise RuntimeError("must not execute")
case = get_current("Case")
case.Export(Corner=point, **kwargs)
x.Export(Other=1)
y.unmatched()
'''
        catalog = {"profile": "fixture", "types": {
            "Case": {"methods": {"Export": {
                "parameters": ["Corner"], "signature_status": "documented"
            }}},
            "Other": {"methods": {"Export": {"parameters": None}}},
        }}
        result = audit_tool.audit(source, catalog)
        by_line = {call["line"]: call for call in result["attribute_calls"]}
        self.assertEqual(result["declared_current_roots"], ["Case"])
        self.assertEqual(len(result["source_sha256"]), 64)
        self.assertTrue(by_line[3]["has_dynamic_arguments"])
        self.assertEqual(by_line[3]["name_matches"][0]["keywords_not_in_capture"], [])
        self.assertIsNone(by_line[3]["name_matches"][1]["keywords_not_in_capture"])
        self.assertEqual(by_line[4]["name_matches"][0]["keywords_not_in_capture"], ["Other"])
        self.assertEqual(by_line[5]["name_matches"], [])

    def test_honors_python_encoding_cookie(self):
        result = audit_tool.audit(
            b'# coding: latin-1\nlabel = "\xe9"\n', {"types": {}}
        )
        self.assertEqual(result["attribute_calls"], [])

    def test_invalid_python_fails_without_execution(self):
        with self.assertRaises(SyntaxError):
            audit_tool.audit(b"not python !", {"types": {}})
