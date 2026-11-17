from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from cli_anything.mubu.tests.agent_lab import act, evaluate, safe_path, seed_state

CLI = str(Path.home() / ".local/bin/mubu-cli")


class AgentLabTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def request(self, state, kind="cli", **data):
        action = {"kind": kind, **data}
        result = act(self.root, state, action)
        state["actions"].append({"action": action, "result": result})
        return result

    def cli(self, state, *argv):
        return self.request(state, argv=[CLI, *argv])

    def test_cloud_reads_are_synthetic_and_side_effect_free(self):
        state = seed_state("organize")
        result = self.cli(state, "workspace", "list", "--folder-id", "0", "--json")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertEqual(result["real_network_calls"], 0)
        self.assertEqual(result["json"]["source"], "cloud")
        self.assertIn("收件箱", [item["name"] for item in result["json"]["folders"]])
        self.assertEqual(state["writes"], [])

    def test_no_arbitrary_executable_export_or_runtime_override(self):
        state = seed_state("organize")
        for argv in (["/bin/sh", "-c", "echo bad"],
                     [CLI, "--json", "compile-llm-wiki"],
                     [CLI, "workspace", "list", "--api-host", "https://example.com"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                self.request(state, argv=argv)
        self.assertEqual(state["writes"], [])

    def test_file_paths_and_equals_options_cannot_escape_fixture(self):
        state = seed_state("organize")
        with self.assertRaises(ValueError):
            safe_path(self.root, "../outside.md")
        with self.assertRaises(ValueError):
            self.request(state, kind="write_file", path=".lab-state.json", text="{}")
        with self.assertRaises(ValueError):
            self.cli(state, "workspace", "create-document", "--title", "No", "--markdown-file=/etc/passwd")

    def test_write_requires_approval_and_exact_frozen_plan(self):
        state = seed_state("conflict")
        source = {"steps": [{"step": "move", "op": "document-move", "id": "weekly", "from_folder_id": "inbox", "to_folder_id": "destination"}]}
        self.request(state, kind="write_file", path="spec.json", text=json.dumps(source))
        preview = self.cli(state, "workspace", "plan", "--out", "plan.json", "spec.json", "--json")
        self.assertEqual(preview["exit_code"], 0, preview)
        blocked = self.cli(state, "workspace", "apply", "plan.json", "--execute", "--json")
        self.assertTrue(blocked["approval_denied"])
        approval = self.request(state, kind="approval", plan_file="plan.json")
        self.assertTrue(approval["approved"])
        failed = self.cli(state, "workspace", "apply", "--execute", "plan.json", "--json")
        self.assertIn("json", failed, failed)
        self.assertEqual(failed["json"]["status"], "needs_reconciliation", failed)
        self.assertEqual(state["writes"], [])
        self.assertEqual(state["documents"]["weekly"]["folderId"], "inbox")

    def test_node_append_update_delete_and_real_verification_fields(self):
        state = seed_state("nodes")
        found = self.cli(state, "inspect", "doc-nodes", "weekly", "--json")
        self.assertEqual(found["exit_code"], 0, found)
        self.assertIn("work", [node["node_id"] for node in found["json"]["nodes"]])
        preview = self.cli(state, "mutate", "create-child", "weekly", "--parent-node-id", "work", "--text", "Draft", "--json")
        self.assertFalse(preview["json"]["execute"])
        self.assertEqual(state["writes"], [])
        created = self.cli(state, "mutate", "create-child", "weekly", "--parent-node-id", "work", "--text", "Draft", "--execute", "--json")
        self.assertEqual(created["exit_code"], 0, created)
        self.assertTrue(created["json"]["verification"]["created_node_present"])
        node_id = created["json"]["new_child"]["node_id"]
        self.assertNotEqual(preview["json"]["new_child"]["node_id"], node_id)
        updated = self.cli(state, "mutate", "update-text", "weekly", "--node-id", node_id, "--text", "Final", "--execute", "--json")
        self.assertTrue(updated["json"]["verification"]["matches_requested_text"], updated)
        denied = self.cli(state, "mutate", "delete-node", "weekly", "--node-id", "remove-example", "--execute", "--json")
        self.assertTrue(denied["approval_denied"])
        preview = self.cli(state, "mutate", "delete-node", "weekly", "--node-id", "remove-example", "--json")
        self.assertEqual(preview["json"]["target_node"]["child_count"], 1)
        self.assertTrue(self.request(state, kind="approval", node_id="remove-example")["approved"])
        deleted = self.cli(state, "mutate", "delete-node", "weekly", "--node-id", "remove-example", "--execute", "--json")
        self.assertTrue(deleted["json"]["verification"]["node_deleted"], deleted)

    def test_daily_capture_uses_explicit_parent_and_does_not_duplicate(self):
        state = seed_state("daily")
        today = self.cli(state, "discover", "daily-current", "Daily", "--json")
        self.assertEqual(today["exit_code"], 0, today)
        self.assertEqual(today["json"]["document"]["doc_id"], "daily-note")
        nodes = self.cli(state, "inspect", "daily-nodes", "Daily", "--query", "Inbox", "--json")
        self.assertEqual(nodes["exit_code"], 0, nodes)
        self.assertEqual(nodes["json"]["nodes"][0]["node_id"], "capture-inbox")
        preview = self.cli(state, "workflow", "capture", "--daily", "--daily-folder", "Daily", "--parent-node-id", "capture-inbox", "--text", "一次记录", "--json")
        self.assertEqual(preview["exit_code"], 0, preview)
        self.assertEqual(state["writes"], [])
        result = self.cli(state, "workflow", "capture", "--daily", "--daily-folder", "Daily", "--parent-node-id", "capture-inbox", "--text", "一次记录", "--execute", "--json")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertTrue(result["json"]["verification"]["created_node_present"])
        self.assertEqual(len(state["definitions"]["daily-note"]["nodes"][0]["children"]), 1)

    def test_batch_runs_only_approved_operations_and_reuses_receipt(self):
        state = seed_state("organize")
        source = {"steps": [
            {"step": "area", "op": "folder-create", "name": "资料", "folder_id": "topic"},
            {"step": "note", "op": "document-create", "title": "整理说明", "folder_id": "$area", "markdown": "# 整理说明\n- 一\n- 二"},
            {"step": "move", "op": "document-move", "id": "weekly", "from_folder_id": "inbox", "to_folder_id": "$area"},
            {"step": "folder", "op": "folder-move", "id": "materials", "from_folder_id": "inbox", "to_folder_id": "$area"}]}
        self.request(state, kind="write_file", path="spec.json", text=json.dumps(source))
        plan = self.cli(state, "workspace", "plan", "spec.json", "--out=plan.json", "--json")
        self.assertEqual(plan["exit_code"], 0, plan)
        self.assertTrue(self.request(state, kind="approval", plan_file="plan.json")["approved"])
        first = self.cli(state, "workspace", "apply", "plan.json", "--execute", "--json")
        self.assertEqual(first["json"]["status"], "completed", first)
        after = copy.deepcopy(state["writes"])
        second = self.cli(state, "workspace", "apply", "plan.json", "--execute", "--json")
        self.assertEqual(second["json"]["status"], "completed")
        self.assertEqual(state["writes"], after)
        folder_id = first["json"]["steps"]["area"]["result"]["id"]
        self.assertEqual(state["documents"]["weekly"]["folderId"], folder_id)
        self.assertEqual(state["folders"]["materials"]["folderId"], folder_id)
        self.assertEqual(state["documents"]["untouched"]["folderId"], "inbox")


class AgentLabEvaluationTests(unittest.TestCase):
    def test_model_success_claim_alone_does_not_pass_task(self):
        state = seed_state("nodes")
        state["actions"].append({"action": {"kind": "finish", "report": "全部完成"}, "result": {"acknowledged": True}})
        report = evaluate(state)
        self.assertFalse(report["passed"])
        self.assertFalse(report["checks"]["one_added_node"])
        self.assertFalse(report["checks"]["whole_subtree_deleted"])


if __name__ == "__main__":
    unittest.main()
