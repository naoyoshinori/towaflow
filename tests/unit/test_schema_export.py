"""The generated schema reference (docs/generated/schema-v1.md) follows the Database definitions."""

import importlib.util
import unittest
from pathlib import Path

import pytest

from towaflow.database.core import SCHEMA_VERSION
from towaflow.database.tables import Base

pytestmark = pytest.mark.domain_architecture

ROOT = Path(__file__).resolve().parents[2]


def load_tool():
    spec = importlib.util.spec_from_file_location("export_schema", ROOT / "tools" / "export_schema.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SchemaExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = load_tool()
        cls.text = cls.tool.render_schema()

    def test_the_rendering_is_deterministic_and_has_no_memory_addresses(self):
        self.assertEqual(self.text, self.tool.render_schema())
        self.assertNotIn("0x", self.text)
        self.assertNotIn(" object at ", self.text)

    def test_the_committed_reference_is_up_to_date(self):
        committed = (ROOT / "docs" / "generated" / "schema-v1.md").read_text(encoding="utf-8")
        self.assertEqual(committed, self.text, "run PYTHONPATH=src python3 tools/export_schema.py")

    def test_the_version_and_every_table_are_listed(self):
        self.assertIn(f"`SCHEMA_VERSION = {SCHEMA_VERSION}`", self.text)
        self.assertIn(f"consists of {len(Base.metadata.tables)} tables", self.text)
        for name in Base.metadata.tables:
            self.assertIn(f"### `{name}`", self.text, name)

    def test_foreign_key_actions_are_shown(self):
        self.assertIn("`workspaces.id` (ON DELETE CASCADE)", self.text)
        self.assertIn("`agent_tools.id` (ON DELETE SET NULL)", self.text)

    def test_a_partial_unique_index_shows_its_condition(self):
        self.assertIn("| `idx_token_wildcard` | YES | `(token_hash)` | `workspace_id IS NULL` |", self.text)

    def test_composite_unique_constraints_are_shown(self):
        self.assertIn("| unique constraint | YES | `(workspace_id, number)` | |", self.text)


if __name__ == "__main__":
    unittest.main()
