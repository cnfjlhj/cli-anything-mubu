from __future__ import annotations

import json
import os
import tempfile
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from click.testing import CliRunner
import mubu_probe as probe
from cli_anything.mubu.markdown_import import compile_markdown, markdown_definition, outline_signature
from cli_anything.mubu.mubu_cli import cli


class StorageDiscoveryTests(unittest.TestCase):
    def test_legacy_and_x64_users_are_discovered(self):
        for prefix in ("mubu_desktop_app", "mubu_desktop_app_x64"):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                collection = root / f"{prefix}-rxdb-1-users"
                collection.mkdir()
                (collection / "000001.log").write_text(json.dumps({"id": 1, "|u": "test-token", "|h": 100}))
                user = probe.get_active_user(root)
                self.assertEqual(user["user_id"], "1")

    def test_v2_metadata_uses_id_when_plain_id_is_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            collection = root / "mubu_desktop_app_x64-rxdb-2-document_meta"
            collection.mkdir()
            (collection / "000001.log").write_text(json.dumps({"_id": "doc-test", "|n": "Test", "|h": "folder-test"}))
            metas = probe.load_document_metas(root, log_root=None)
            self.assertEqual(len(metas), 1)
            self.assertEqual(metas[0]["doc_id"], "doc-test")

    def test_x64_folders_are_discovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            collection = root / "mubu_desktop_app_x64-rxdb-2-folders"
            collection.mkdir()
            (collection / "000001.log").write_text(json.dumps({"id": "folder-test", "|o": "Test", "|h": "0"}))
            self.assertEqual(probe.load_folders(root)[0]["folder_id"], "folder-test")


class MarkdownImportTests(unittest.TestCase):
    def test_headings_lists_links_and_escaping(self):
        definition = markdown_definition("# Topic\n\n- Parent **bold**\n  - Child [source](https://mubu.com/docABC)\n\n## Next\n\nA & B\n")
        tree = outline_signature(definition["nodes"])
        self.assertEqual(tree[0]["text"], "Topic")
        self.assertEqual(tree[0]["children"][0]["text"], "Parent bold")
        self.assertEqual(tree[0]["children"][0]["children"][0]["links"], ["https://mubu.com/docABC"])
        self.assertEqual(tree[0]["children"][1]["text"], "Next")
        self.assertEqual(tree[0]["children"][1]["children"][0]["text"], "A & B")

    def test_common_formats_are_not_rejected(self):
        for text in ("![image](https://example.com/a.png)", "> quote", "<div>raw</div>", "| A | B |\n|---|---|\n| 1 | 2 |"):
            with self.subTest(text=text):
                self.assertTrue(markdown_definition(text)["nodes"])

    def test_empty_document_is_rejected(self):
        with self.assertRaises(ValueError):
            markdown_definition("")

    def test_code_preserves_line_breaks(self):
        nodes = markdown_definition("```python\na = 1\nb = 2\n```\n")["nodes"]
        self.assertEqual(outline_signature(nodes)[0]["text"], "a = 1\nb = 2")

    def test_unsafe_or_unresolved_links_are_retained_without_becoming_active(self):
        for text in ("[bad](javascript:alert)", "[relative](./note.md)"):
            with self.subTest(text=text):
                compiled = compile_markdown(text)
                signature = outline_signature(compiled["definition"]["nodes"])[0]
                self.assertEqual(signature["links"], [])
                self.assertTrue(compiled["warnings"])
                self.assertIn("bad" if "javascript" in text else "relative", signature["text"])


class TodayStartSafetyTests(unittest.TestCase):
    def test_default_is_preview_and_never_copies_document(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"CLI_ANYTHING_MUBU_STATE_DIR": tmp}):
            with (
                mock.patch("cli_anything.mubu.mubu_cli.resolve_daily_folder_documents", return_value=("Daily", [{"doc_id": "template", "title": "26.3.22模板"}], {"folder_id": "daily", "path": "Daily"})),
                mock.patch.object(probe, "current_local_date", return_value=date(2026, 3, 23)),
                mock.patch.object(probe, "perform_copy_document") as copy,
                mock.patch.object(probe, "perform_rename_document") as rename,
            ):
                result = CliRunner().invoke(cli, ["workflow", "today-start", "--json"])
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertTrue(json.loads(result.output)["dry_run"])
                copy.assert_not_called()
                rename.assert_not_called()

    def test_contradictory_flags_fail_before_any_lookup(self):
        with mock.patch("cli_anything.mubu.mubu_cli.resolve_daily_folder_documents") as lookup:
            result = CliRunner().invoke(cli, ["workflow", "today-start", "--execute", "--dry-run"])
            self.assertNotEqual(result.exit_code, 0)
            lookup.assert_not_called()


class SkillContractTests(unittest.TestCase):
    def test_generated_skill_matches_the_single_packaged_guide(self):
        harness = Path(__file__).resolve().parents[3]
        canonical = harness / "cli_anything/mubu/skills/SKILL.md"
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "SKILL.md"
            result = subprocess.run(
                [sys.executable, str(harness / "skill_generator.py"), str(harness), "--output", str(output)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            content = output.read_text(encoding="utf-8")
            self.assertEqual(content, canonical.read_text(encoding="utf-8"))
            self.assertIn("  mubu-cli\n", content)
            self.assertNotIn("{{", content)
            for name in cli.commands["workspace"].commands:
                self.assertIn(f"workspace {name}", content)

    def test_basic_operation_reference_is_discoverable_and_explicit(self):
        harness = Path(__file__).resolve().parents[3]
        root = harness / "cli_anything/mubu/skills"
        self.assertIn("references/basic-operations.md", (root / "SKILL.md").read_text(encoding="utf-8"))
        manual = (root / "references/basic-operations.md").read_text(encoding="utf-8")
        for contract in ("$HOME/.local/bin/mubu-cli", "new_child.node_id", "matches_requested_text", "node_deleted", "needs_reconciliation", "--from-folder-id", "--parent-node-id", "workspace status", "--daily-folder"):
            self.assertIn(contract, manual)

    def test_compatibility_skill_files_are_only_pointers(self):
        root = Path(__file__).resolve().parents[4]
        for path in (root / "SKILL.md", root / "cli_anything/mubu/skills/SKILL.md"):
            content = path.read_text(encoding="utf-8")
            self.assertIn("agent-harness/cli_anything/mubu/skills/SKILL.md", content)
            self.assertNotIn("description:", content)


if __name__ == "__main__":
    unittest.main()
