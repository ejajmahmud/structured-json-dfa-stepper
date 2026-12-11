import contextlib
import io
import json
import os
import tempfile
import unittest
from structured_json_dfa_stepper import (
    DfaSyntaxError,
    JsonSchemaDfaStepper,
    SchemaCompileError,
)
from structured_json_dfa_stepper.cli import main


class TestStructuredJsonDfaStepper(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["ok", "error"]},
                "count": {"type": "integer", "minimum": 0},
                "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "active": {"type": "boolean"},
            },
            "required": ["status", "count"],
        }

    def test_accepts_valid_complete_json(self):
        stepper = JsonSchemaDfaStepper.from_schema(self.schema)
        doc = '{"status":"ok","count":42,"tags":["fast","kv"],"active":true}'
        stepper.feed_text(doc)
        self.assertTrue(stepper.is_complete())
        self.assertEqual(json.loads(stepper.current_text())["count"], 42)

    def test_enforces_required_keys_before_closing_brace(self):
        stepper = JsonSchemaDfaStepper.from_schema(self.schema)
        stepper.feed_text('{"status":"ok"')
        allowed = stepper.allowed_chars()
        self.assertIn(",", allowed)
        self.assertNotIn("}", allowed)
        with self.assertRaises(DfaSyntaxError):
            stepper.step_char("}")

    def test_rejects_unknown_property_and_invalid_enum_value(self):
        stepper = JsonSchemaDfaStepper.from_schema(self.schema)
        stepper.feed_text('{"')
        self.assertEqual(stepper.allowed_chars(), frozenset({"s", "c", "t", "a"}))
        with self.assertRaises(DfaSyntaxError):
            stepper.feed_text("bogus")

        s2 = JsonSchemaDfaStepper.from_schema(self.schema)
        with self.assertRaises(DfaSyntaxError):
            s2.feed_text('{"status":"pending"')

    def test_prevents_trailing_commas_and_enforces_array_min_items(self):
        stepper = JsonSchemaDfaStepper.from_schema(self.schema)
        stepper.feed_text('{"status":"ok","count":1,"tags":[')
        self.assertNotIn("]", stepper.allowed_chars())
        stepper.feed_text('"a"')
        self.assertIn("]", stepper.allowed_chars())
        stepper.feed_text(",")
        self.assertNotIn("]", stepper.allowed_chars())
        stepper.feed_text('"b"]}')
        self.assertTrue(stepper.is_complete())

    def test_vocab_token_filtering_and_number_bounds(self):
        stepper = JsonSchemaDfaStepper.from_schema({"type": "object", "properties": {"n": {"type": "integer", "minimum": 10}}, "required": ["n"]})
        stepper.feed_text('{"n":')
        vocab = ["1", "-5", '"str"', "15}", "true"]
        masked = stepper.filter_vocab(vocab)
        self.assertIn("1", masked)
        self.assertIn("15}", masked)
        self.assertNotIn("-5", masked)
        self.assertNotIn('"str"', masked)

    def test_compile_errors_and_atomic_rollback(self):
        with self.assertRaises(SchemaCompileError):
            JsonSchemaDfaStepper.from_schema({"type": "object", "properties": {}, "required": ["missing"]})
        stepper = JsonSchemaDfaStepper.from_schema(self.schema)
        stepper.feed_text('{"status":"ok"')
        with self.assertRaises(DfaSyntaxError):
            stepper.feed_text(',"unknown":1')
        # Rollback preserves prior prefix cleanly
        self.assertEqual(stepper.current_text(), '{"status":"ok"')

    def test_cli_demo_and_schema_file(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(main([]), 0)
        out = json.loads(buf.getvalue())
        self.assertTrue(out["isComplete"])

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump({"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}, fh)
            path = fh.name
        try:
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                self.assertEqual(main(["--schema", path, "--prefix", '{"ok":false}']), 0)
            self.assertTrue(json.loads(buf2.getvalue())["isComplete"])
        finally:
            os.remove(path)
