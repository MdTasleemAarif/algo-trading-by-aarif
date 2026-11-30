"""Deployment rejects bad source even when a previous bytecode cache is valid."""
from pathlib import Path
import py_compile
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from source_integrity import check_sources


class SourceIntegrityTests(unittest.TestCase):
    def test_valid_bytecode_cannot_hide_corrupted_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "services" / "example.py"
            path.parent.mkdir()
            path.write_text("value = 42\n", encoding="utf-8")
            py_compile.compile(str(path), doraise=True)
            path.write_bytes(b"\x00\xffunreadable")
            result = check_sources(root)
            self.assertFalse(result["passed"])
            self.assertEqual(result["failures"], [{"path": "services/example.py", "reason": "INVALID_UTF8"}])

    def test_syntax_is_compiled_without_running_module_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "services" / "example.py"
            path.parent.mkdir()
            path.write_text("raise RuntimeError('must never execute')\n", encoding="utf-8")
            self.assertTrue(check_sources(root)["passed"])
            path.write_text("def invalid(:\n", encoding="utf-8")
            self.assertEqual(check_sources(root)["failures"][0]["reason"], "PYTHON_SYNTAX")
