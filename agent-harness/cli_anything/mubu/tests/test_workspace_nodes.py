from __future__ import annotations

import unittest
from unittest import mock

from cli_anything.mubu.workspace_nodes import format_node, text_runs


class WorkspaceNodeFormatTests(unittest.TestCase):
    def setUp(self):
        self.api = mock.Mock()
        self.node = {"id": "t", "text": '<span>One &amp; two</span><span class="italic"> three<br>four</span>',
                     "note": "<span>Keep note</span>", "modified": 11}
        self.api.read_document.return_value = {"version": 1, "definition": {"nodes": [self.node]}}

    def format(self, *, execute=False, expected_version=None, remove=False):
        return format_node(self.api, "d", "t", "text", ("bold",), remove=remove,
                           expected_version=expected_version, execute=execute)

    @mock.patch("cli_anything.mubu.workspace_nodes.probe.load_change_events", return_value=[])
    def test_preview_preserves_text_and_other_styles_without_write(self, _events):
        result = self.format()
        self.assertTrue(result["dry_run"])
        self.assertFalse(result["execute_ready"])
        self.assertEqual(text_runs(result["after"]), [("One & two", ("bold",)), (" three\nfour", ("bold", "italic"))])
        self.api.request.assert_not_called()

    def test_version_conflict_stops_before_write(self):
        with self.assertRaisesRegex(RuntimeError, "version changed"):
            self.format(expected_version=2, execute=True)
        self.api.request.assert_not_called()

    @mock.patch("cli_anything.mubu.workspace_nodes.probe.load_change_events", return_value=[])
    def test_no_context_stops_before_write(self, _events):
        with self.assertRaisesRegex(RuntimeError, "no member context"):
            self.format(expected_version=1, execute=True)
        self.api.request.assert_not_called()

    @mock.patch("cli_anything.mubu.workspace_nodes.probe.load_change_events", return_value=[])
    def test_remove_does_not_remove_other_styles(self, _events):
        self.node["text"] = '<span class="bold underline">One</span><span class="italic">Two</span>'
        result = self.format(remove=True)
        self.assertEqual(text_runs(result["after"]), [("One", ("underline",)), ("Two", ("italic",))])
        self.api.request.assert_not_called()

    def test_linked_text_is_not_rewritten(self):
        self.node["text"] = '<a href="https://example.com">link</a>'
        with self.assertRaisesRegex(ValueError, "links"):
            self.format()
        self.api.request.assert_not_called()

    @mock.patch("cli_anything.mubu.workspace_nodes.probe.load_change_events", return_value=[])
    @mock.patch("cli_anything.mubu.workspace_nodes.probe.latest_doc_member_context", return_value={"member_id": "test"})
    def test_execute_checks_raw_styles_and_uses_versioned_update(self, _context, _events):
        preview = self.format()
        self.api.read_document.side_effect = [self.api.read_document.return_value, {
            "version": 2, "definition": {"nodes": [{**self.node, "text": preview["after"]}]},
        }]
        result = self.format(expected_version=1, execute=True)
        self.assertEqual(result["verification"], {"matches_requested_styles": True, "version_after": 2})
        endpoint, payload = self.api.request.call_args.args
        self.assertEqual(endpoint, "/v3/api/colla/events")
        self.assertEqual(payload["version"], 1)
        edit = payload["events"][0]["updated"][0]
        self.assertEqual(edit["updated"]["text"], preview["after"])
        self.assertNotIn("note", edit["updated"])
        self.assertEqual(edit["original"]["text"], self.node["text"])


if __name__ == "__main__":
    unittest.main()
