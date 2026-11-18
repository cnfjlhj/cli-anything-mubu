from __future__ import annotations

import copy
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from cli_anything.mubu.workspace_api import WorkspaceAPI
from cli_anything.mubu.workspace_plan import apply_plan, prepare_plan
from cli_anything.mubu.mubu_cli import cli


class FakeAPI(WorkspaceAPI):
    def __init__(self):
        super().__init__({"user_id": "test-user", "token": "not-a-real-token"})
        self.folders = {"a": self.item("a", "Source", "0"), "b": self.item("b", "Target", "0"),
                        "c": self.item("c", "Child", "a")}
        self.documents = {"d": self.item("d", "Existing", "a")}
        self.definitions = {"d": {"nodes": []}}
        self.writes = []
        self.fail_readback = False

    @staticmethod
    def item(item_id, name, parent):
        return {"id": item_id, "name": name, "folderId": parent, "updateTime": 1, "encrypted": 0}

    def request(self, endpoint, data):
        if endpoint == "/v3/api/list/get":
            folder_id = data["folderId"]
            ancestors = []
            cursor = folder_id
            while cursor != "0":
                folder = self.folders[cursor]
                ancestors.append(copy.deepcopy(folder))
                cursor = folder["folderId"]
            keyword = data.get("keywords", "")
            return {"folders": [copy.deepcopy(x) for x in self.folders.values() if x["folderId"] == folder_id and keyword in x["name"]],
                    "documents": [copy.deepcopy(x) for x in self.documents.values() if x["folderId"] == folder_id and keyword in x["name"]],
                    "dir": ancestors}
        if endpoint == "/v3/api/document/get":
            if self.fail_readback:
                raise RuntimeError("simulated readback failure")
            return {"definition": json.dumps(self.definitions[data["docId"]]), "baseVersion": 7}
        if endpoint == "/v3/api/user/info":
            return {"id": "test-user", "name": "Test", "token": "secret", "phone": "secret", "email": "secret"}
        self.writes.append((endpoint, copy.deepcopy(data)))
        item_id = "new-" + str(len(self.writes))
        if endpoint == "/v3/api/list/create_folder":
            self.folders[item_id] = self.item(item_id, data["name"], data["folderId"])
            return {"folder": copy.deepcopy(self.folders[item_id])}
        if endpoint == "/v3/api/list/import_doc":
            self.documents[item_id] = self.item(item_id, data["name"], data["folderId"])
            self.definitions[item_id] = json.loads(data["define"])
            return {"id": item_id}
        if endpoint == "/v3/api/list/custom/drag":
            for source in data["src"]:
                items = self.documents if source["type"] == "doc" else self.folders
                items[source["id"]]["folderId"] = data["folderId"]
            return None
        if endpoint == "/v3/api/list/rename_doc":
            self.documents[data["documentId"]]["name"] = data["name"]
            return None
        if endpoint == "/v3/api/list/rename_folder":
            if data["id"] != data["folderId"]:
                raise AssertionError("folder payload must use its own ID")
            self.folders[data["id"]]["name"] = data["name"]
            return None
        raise AssertionError(endpoint)


def spec(op, **kwargs):
    return {"steps": [{"step": "one", "op": op, **kwargs}]}


class WorkspacePlanTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.journal = Path(self.temporary.name) / "receipt.json"

    def run_plan(self, source):
        return apply_plan(self.api, prepare_plan(self.api, source), self.journal)

    def test_document_rename_keeps_identity_parent_and_definition(self):
        self.api.definitions["d"]["nodes"] = [{"id": "n", "text": "Keep me"}]
        source = spec("document-rename", id="d", from_folder_id="a", name="Renamed")
        result = self.run_plan(source)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["steps"]["one"]["result"]["id"], "d")
        self.assertEqual(self.api.documents["d"]["folderId"], "a")
        self.assertEqual(self.api.definitions["d"]["nodes"], [{"id": "n", "text": "Keep me"}])
        self.assertEqual(self.api.writes, [("/v3/api/list/rename_doc", {"documentId": "d", "name": "Renamed"})])

    def test_can_use_renamed_parent_in_later_step(self):
        result = self.run_plan({"steps": [
            {"step": "name", "op": "folder-rename", "id": "a", "from_folder_id": "0", "name": "New name"},
            {"step": "add", "op": "folder-create", "folder_id": "a", "name": "New child"},
        ]})
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(self.api.writes[0], ("/v3/api/list/rename_folder", {"id": "a", "folderId": "a", "name": "New name"}))
        self.assertEqual(self.api.folders[result["steps"]["add"]["result"]["id"]]["folderId"], "a")

    def test_rename_stops_if_a_sibling_name_appears(self):
        plan = prepare_plan(self.api, spec("folder-rename", id="a", from_folder_id="0", name="New name"))
        self.api.folders["b"]["name"] = "New name"
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(self.api.writes, [])

    def test_rename_stops_if_parent_path_changes(self):
        plan = prepare_plan(self.api, spec("document-rename", id="d", from_folder_id="a", name="New name"))
        self.api.folders["a"]["name"] = "Changed after approval"
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(self.api.writes, [])

    def test_moving_a_child_can_advance_its_folder_clock_without_invalidating_plan(self):
        source = {"steps": [
            {"step": "doc", "op": "document-move", "id": "d", "from_folder_id": "a", "to_folder_id": "b"},
            {"step": "dir", "op": "folder-move", "id": "a", "from_folder_id": "0", "to_folder_id": "b"},
        ]}
        for interference in (None, "new-document", "rename"):
            with self.subTest(interference=interference):
                api = FakeAPI()
                plan = prepare_plan(api, source)
                request = api.request

                def bump_parent_clock(endpoint, data):
                    result = request(endpoint, data)
                    if endpoint.endswith("/drag") and data["src"][0]["id"] == "d":
                        api.folders["a"].update(updateTime=20, metaVersion=20)
                        if interference == "new-document":
                            api.documents["outside"] = api.item("outside", "Not approved", "a")
                        elif interference == "rename":
                            api.folders["a"]["name"] = "Not approved"
                    return result

                journal = self.journal.with_name(f"{interference}.json")
                with mock.patch.object(api, "request", side_effect=bump_parent_clock):
                    result = apply_plan(api, plan, journal)
                self.assertEqual(api.documents["d"]["folderId"], "b")
                if interference is None:
                    self.assertEqual(result["status"], "completed", result)
                    self.assertEqual(api.folders["a"]["folderId"], "b")
                    self.assertEqual(len(api.writes), 2)
                else:
                    self.assertEqual(result["status"], "needs_reconciliation", result)
                    self.assertEqual(api.folders["a"]["folderId"], "0")
                    self.assertEqual(len(api.writes), 1)

    def test_every_preparation_is_read_only(self):
        sources = [spec("folder-create", name="New", folder_id="a"),
                   spec("document-create", title="New", markdown="# Topic\n- Child", folder_id="a"),
                   spec("document-move", id="d", from_folder_id="a", to_folder_id="b"),
                   spec("folder-move", id="c", from_folder_id="a", to_folder_id="b")]
        for source in sources:
            self.assertTrue(prepare_plan(self.api, source)["dry_run"])
        self.assertEqual(self.api.writes, [])

    def test_folder_create_consumes_nested_folder_response(self):
        result = self.run_plan(spec("folder-create", name="New", folder_id="a"))
        self.assertEqual(result["status"], "completed")
        item_id = result["steps"]["one"]["result"]["id"]
        self.assertEqual(self.api.folders[item_id]["folderId"], "a")
        self.assertEqual(stat.S_IMODE(self.journal.stat().st_mode), 0o600)

    def test_imports_at_root_then_moves_and_verifies_by_identity(self):
        result = self.run_plan(spec("document-create", title="New", markdown="# Topic\n- [Source](https://mubu.com/docA)", folder_id="b"))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.api.writes[0][1]["folderId"], "0")
        self.assertIsInstance(self.api.writes[0][1]["define"], str)
        self.assertEqual(self.api.writes[1][1]["src"][0]["type"], "doc")
        self.assertIsNone(self.api.writes[1][1]["dst"])
        item_id = result["steps"]["one"]["result"]["id"]
        self.assertEqual(self.api.documents[item_id]["folderId"], "b")

    def test_document_and_folder_moves_keep_ids(self):
        for op, item_id, items in (("document-move", "d", self.api.documents), ("folder-move", "c", self.api.folders)):
            with self.subTest(op=op):
                self.journal.unlink(missing_ok=True)
                result = self.run_plan(spec(op, id=item_id, from_folder_id="a", to_folder_id="b"))
                self.assertEqual(result["status"], "completed")
                self.assertEqual(items[item_id]["folderId"], "b")

    def test_destination_rename_and_reparent_stops_before_move(self):
        plan = prepare_plan(self.api, spec("document-move", id="d", from_folder_id="a", to_folder_id="b"))
        self.api.folders["b"]["name"] = "Repurposed after approval"
        self.api.folders["b"]["folderId"] = "c"
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertIn("destination path changed", result["error"])
        self.assertEqual(self.api.writes, [])

    def test_destination_ancestor_rename_stops_before_create(self):
        plan = prepare_plan(self.api, spec("folder-create", name="New", folder_id="c"))
        self.api.folders["a"]["name"] = "Different purpose"
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(self.api.writes, [])

    def test_destination_is_checked_again_between_import_and_followup_move(self):
        plan = prepare_plan(self.api, spec("document-create", title="New", markdown="Text", folder_id="b"))
        verify = self.api.verify_document

        def concurrent_rename(doc_id, definition):
            verify(doc_id, definition)
            self.api.folders["b"]["name"] = "Changed during import"

        with mock.patch.object(self.api, "verify_document", side_effect=concurrent_rename):
            result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(len(self.api.writes), 1)
        self.assertEqual(self.api.writes[0][0], "/v3/api/list/import_doc")
        item_id = result["steps"]["one"]["result"]["id"]
        self.assertEqual(self.api.documents[item_id]["folderId"], "0")

    def test_new_folder_reference_detects_drift_between_batch_steps(self):
        from cli_anything.mubu.workspace_plan import perform_step

        source = {"steps": [{"step": "area", "op": "folder-create", "name": "Area"},
                             {"step": "doc", "op": "document-create", "title": "New", "markdown": "Text", "folder_id": "$area"}]}

        def concurrent_rename(api, step, results, checkpoint):
            result = perform_step(api, step, results, checkpoint)
            if step["step"] == "area":
                api.folders[result["id"]]["name"] = "Renamed outside the plan"
            return result

        with mock.patch("cli_anything.mubu.workspace_plan.perform_step", side_effect=concurrent_rename):
            result = self.run_plan(source)
        self.assertEqual(result["steps"]["area"]["status"], "completed")
        self.assertEqual(result["steps"]["doc"]["status"], "needs_reconciliation")
        self.assertEqual(len(self.api.writes), 1)

    def test_approved_ancestor_move_does_not_cause_a_false_destination_conflict(self):
        source = {"steps": [{"step": "reparent", "op": "folder-move", "id": "a", "from_folder_id": "0", "to_folder_id": "b"},
                             {"step": "doc", "op": "document-create", "title": "New", "markdown": "Text", "folder_id": "c"}]}
        result = self.run_plan(source)
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(self.api.folders["a"]["folderId"], "b")
        doc_id = result["steps"]["doc"]["result"]["id"]
        self.assertEqual(self.api.documents[doc_id]["folderId"], "c")

    def test_destination_timestamp_change_alone_is_not_a_path_conflict(self):
        plan = prepare_plan(self.api, spec("folder-create", name="New", folder_id="b"))
        self.api.folders["b"]["updateTime"] = 99
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "completed")

    def test_old_plan_without_destination_snapshot_cannot_start_new_writes(self):
        plan = prepare_plan(self.api, spec("folder-create", name="New"))
        del plan["steps"][0]["destination_path"]
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertIn("destination snapshot", result["error"])
        self.assertEqual(self.api.writes, [])

    def test_source_change_stops_before_write(self):
        plan = prepare_plan(self.api, spec("document-move", id="d", from_folder_id="a", to_folder_id="b"))
        self.api.documents["d"]["name"] = "Edited concurrently"
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(self.api.writes, [])

    def test_folder_cannot_move_into_its_descendant(self):
        with self.assertRaisesRegex(ValueError, "descendant"):
            prepare_plan(self.api, spec("folder-move", id="a", from_folder_id="0", to_folder_id="c"))
        self.assertEqual(self.api.writes, [])

    def test_unknown_fields_and_deletion_are_rejected(self):
        for source in (spec("folder-create", name="New", force=True), spec("document-delete", id="d")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                prepare_plan(self.api, source)
        self.assertEqual(self.api.writes, [])

    def test_same_name_conflicts_and_explicit_reuse(self):
        with self.assertRaises(ValueError):
            prepare_plan(self.api, spec("folder-create", name="Source"))
        result = self.run_plan(spec("folder-create", name="Source", reuse=True))
        self.assertTrue(result["steps"]["one"]["result"]["reused"])
        self.assertEqual(self.api.writes, [])

    def test_refs_create_navigation_document_in_new_folder(self):
        source = {"steps": [{"step": "area", "op": "folder-create", "name": "Area"},
                             {"step": "index", "op": "document-create", "title": "Index", "markdown": "# Index\n- [Existing](https://mubu.com/docD)", "folder_id": "$area"}]}
        result = self.run_plan(source)
        self.assertEqual(result["status"], "completed")
        area = result["steps"]["area"]["result"]["id"]
        doc = result["steps"]["index"]["result"]["id"]
        self.assertEqual(self.api.documents[doc]["folderId"], area)

    def test_future_and_wrong_kind_refs_are_rejected(self):
        for source in (spec("document-create", title="New", markdown="Text", folder_id="$future"),
                       {"steps": [{"step": "doc", "op": "document-create", "title": "New", "markdown": "Text"},
                                  {"step": "folder", "op": "folder-create", "name": "Bad", "folder_id": "$doc"}]}):
            with self.subTest(source=source), self.assertRaises(ValueError):
                prepare_plan(self.api, source)

    def test_completed_batch_never_duplicates_writes(self):
        plan = prepare_plan(self.api, spec("folder-create", name="New"))
        first = apply_plan(self.api, plan, self.journal)
        count = len(self.api.writes)
        second = apply_plan(self.api, plan, self.journal)
        self.assertEqual(first["status"], second["status"])
        self.assertEqual(len(self.api.writes), count)

    def test_readback_failure_keeps_created_id_and_blocks_blind_retry(self):
        plan = prepare_plan(self.api, spec("document-create", title="New", markdown="Text"))
        self.api.fail_readback = True
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertIn("id", result["steps"]["one"]["result"])
        count = len(self.api.writes)
        again = apply_plan(self.api, plan, self.journal)
        self.assertEqual(again["status"], "needs_reconciliation")
        self.assertEqual(len(self.api.writes), count)

    def test_changed_plan_or_wrong_account_cannot_reuse_receipt(self):
        plan = prepare_plan(self.api, spec("folder-create", name="New"))
        apply_plan(self.api, plan, self.journal)
        changed = copy.deepcopy(plan)
        changed["steps"][0]["name"] = "Different"
        with self.assertRaisesRegex(ValueError, "changed"):
            apply_plan(self.api, changed, self.journal)
        changed["account_id"] = "different-account"
        with self.assertRaisesRegex(ValueError, "account"):
            apply_plan(self.api, changed, self.journal)

    def test_partial_batch_reports_completed_and_pending(self):
        source = {"steps": [{"step": "area", "op": "folder-create", "name": "Area"},
                             {"step": "doc", "op": "document-create", "title": "New", "markdown": "Text"},
                             {"step": "later", "op": "folder-create", "name": "Later"}]}
        plan = prepare_plan(self.api, source)
        self.api.fail_readback = True
        result = apply_plan(self.api, plan, self.journal)
        self.assertEqual(result["steps"]["area"]["status"], "completed")
        self.assertEqual(result["steps"]["doc"]["status"], "needs_reconciliation")
        self.assertEqual(result["pending"], ["later"])


class WorkspaceReadTests(unittest.TestCase):
    def test_account_never_exposes_credentials_or_contacts(self):
        result = FakeAPI().account()["user"]
        self.assertEqual(set(result), {"id", "name"})

    def test_read_returns_document_path_and_role_without_sharing_or_author_details(self):
        api = WorkspaceAPI({"user_id": "test-user", "token": "test-only"})
        response = {"name": "Note", "role": 0, "baseVersion": 2, "definition": '{"nodes": []}',
                    "directory": [{"id": "a", "name": "Parent", "userId": "private"}, {"id": "b", "name": "Child"}],
                    "author": {"name": "Private"}, "sharePassword": "not-for-output"}
        with mock.patch.object(api, "request", return_value=response):
            result = api.read_document("d")
        self.assertEqual(result["document"], {"id": "d", "name": "Note", "folder_id": "b"})
        self.assertEqual(result["ancestors"], [{"id": "a", "name": "Parent"}, {"id": "b", "name": "Child"}])
        self.assertEqual(result["definition"], {"nodes": []})
        self.assertEqual(result["role"], 0)
        self.assertNotIn("author", result)
        self.assertNotIn("sharePassword", result)

    def test_read_distinguishes_root_from_missing_path(self):
        api = WorkspaceAPI({"user_id": "test-user", "token": "test-only"})
        for extra, folder_id in (({"directory": []}, "0"), ({}, None)):
            with self.subTest(extra=extra), mock.patch.object(api, "request", return_value={"definition": {"nodes": []}, **extra}):
                self.assertEqual(api.read_document("d")["document"]["folder_id"], folder_id)

    def test_search_uses_evidenced_get_keywords_contract(self):
        api = WorkspaceAPI({"user_id": "test-user", "token": "test-only"})
        with mock.patch.object(api, "request", return_value={"documents": [], "folders": []}) as request:
            api.search("topic", "a")
            request.assert_called_once_with("/v3/api/list/get", {"keywords": "topic", "folderId": "a"})

    def test_context_search_uses_cloud_doc_id_without_leaking_snippets(self):
        api = WorkspaceAPI({"user_id": "test-user", "token": "test-only"})
        data = {"documents": [
            {"id": "d", "name": "Note", "paths": [{"id": "a", "name": "Folder"}],
             "total": 1, "nodes": [{"id": "n", "text": "Private snippet"}]},
            {"id": "other", "name": "Other"},
        ]}
        with mock.patch.object(api, "request", return_value=data) as request:
            result = api.search("test", doc_id="d")
        request.assert_called_once_with("/v3/api/list/search", {"keywords": "test", "docId": "d"})
        self.assertEqual([item["id"] for item in result["documents"]], ["d"])
        self.assertEqual(result["documents"][0]["folder_id"], "a")
        self.assertEqual(result["documents"][0]["matched_node_ids"], ["n"])
        self.assertNotIn("Private snippet", json.dumps(result))

    def test_metadata_search_orders_by_name_or_updated_time(self):
        api = WorkspaceAPI({"user_id": "test-user", "token": "test-only"})
        data = {"documents": [
            {"id": "1", "folderId": "a", "name": "Zebra", "updateTime": 5},
            {"id": "2", "folderId": "a", "name": "Ant", "updateTime": 2},
        ]}
        with mock.patch.object(api, "request", return_value=data):
            self.assertEqual([item["id"] for item in api.search("test", sort="name")["documents"]], ["2", "1"])
            self.assertEqual([item["id"] for item in api.search("test")["documents"]], ["1", "2"])


class WorkspaceCLITests(unittest.TestCase):
    def test_help_exposes_new_commands_on_root_entrypoint(self):
        result = CliRunner().invoke(cli, ["workspace", "--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        for command in ("create-document", "create-folder", "move-document", "move-folder", "plan", "apply", "status", "account"):
            self.assertIn(command, result.output)

    def test_default_folder_creation_is_preview_only(self):
        api = FakeAPI()
        with mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI", return_value=api):
            result = CliRunner().invoke(cli, ["workspace", "create-folder", "--name", "New", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(json.loads(result.output)["dry_run"])
        self.assertEqual(api.writes, [])

    def test_single_step_result_exposes_new_id_for_readback(self):
        api = FakeAPI()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI", return_value=api),
            mock.patch.dict("os.environ", {"CLI_ANYTHING_MUBU_STATE_DIR": tmp}),
        ):
            result = CliRunner().invoke(cli, ["workspace", "create-folder", "--name", "New", "--folder-id", "a", "--execute", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["status"], "completed")
        item_id = payload["steps"]["operation"]["result"]["id"]
        self.assertEqual(api.find_item("a", "folder", item_id)["name"], "New")

    def test_apply_without_execute_never_loads_auth(self):
        api = FakeAPI()
        with tempfile.TemporaryDirectory() as tmp:
            plan = prepare_plan(api, spec("folder-create", name="New"))
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(plan))
            with mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI") as constructor:
                result = CliRunner().invoke(cli, ["workspace", "apply", str(path), "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            constructor.assert_not_called()

    def test_failed_batch_emits_one_json_result_with_nonzero_exit(self):
        api = FakeAPI()
        plan = prepare_plan(api, spec("document-move", id="d", from_folder_id="a", to_folder_id="b"))
        api.folders["b"]["name"] = "Changed after preview"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(plan))
            with mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI", return_value=api), mock.patch.dict("os.environ", {"CLI_ANYTHING_MUBU_STATE_DIR": tmp}):
                result = CliRunner().invoke(cli, ["workspace", "apply", str(path), "--execute", "--json"])
        self.assertEqual(result.exit_code, 1, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["status"], "needs_reconciliation")
        self.assertIn("destination path changed", payload["error"])
        self.assertEqual(api.writes, [])

    def test_errors_are_machine_readable_and_nonzero(self):
        with mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI", side_effect=RuntimeError("No auth")):
            result = CliRunner().invoke(cli, ["workspace", "account", "--json"])
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(json.loads(result.output), {"ok": False, "error": "No auth"})


if __name__ == "__main__":
    unittest.main()
