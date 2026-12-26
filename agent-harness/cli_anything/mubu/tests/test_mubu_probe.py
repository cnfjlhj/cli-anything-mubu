import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from mubu_probe import (
    build_api_headers,
    build_copy_doc_request,
    build_create_child_request,
    build_delete_node_request,
    build_rename_doc_request,
    build_text_update_request,
    choose_current_daily_document,
    choose_daily_template_source,
    document_links,
    extract_doc_links,
    extract_plain_text,
    find_daily_document_for_date,
    format_daily_title_for_date,
    folder_documents,
    latest_doc_member_context,
    list_document_nodes,
    load_document_metas,
    load_latest_backups,
    looks_like_daily_title,
    main,
    node_path_to_api_path,
    normalize_document_meta_record,
    normalize_folder_record,
    normalize_user_record,
    parse_daily_title_date,
    parent_context_for_path,
    parse_client_sync_line,
    recent_documents,
    resolve_document_reference,
    search_documents,
    snapshot_diff,
    show_document_by_reference,
)


class ExtractPlainTextTests(unittest.TestCase):
    def test_extract_plain_text_handles_html_and_segment_lists(self):
        self.assertEqual(extract_plain_text("<span>简历做一下</span>"), "简历做一下")
        self.assertEqual(
            extract_plain_text(
                [
                    {"type": 1, "text": "简历"},
                    {"type": 1, "text": "更新"},
                ]
            ),
            "简历更新",
        )


class BackupLoadingTests(unittest.TestCase):
    def test_load_latest_backups_picks_newest_file_per_document(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            doc_dir = root / "docA"
            doc_dir.mkdir()

            older = doc_dir / "2026-03-01 10'00.json"
            newer = doc_dir / "2026-03-01 11'00.json"
            older.write_text(json.dumps({"nodes": [{"text": "<span>旧</span>", "children": []}]}))
            newer.write_text(json.dumps({"nodes": [{"text": "<span>新</span>", "children": []}]}))

            older.touch()
            newer.touch()

            docs = load_latest_backups(root)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0]["doc_id"], "docA")
            self.assertTrue(docs[0]["backup_file"].endswith("11'00.json"))
            self.assertEqual(docs[0]["title"], "新")


class RecentBackupTests(unittest.TestCase):
    def test_recent_uses_backup_mtime_in_milliseconds(self):
        backups = [
            {"doc_id": "fresh", "title": "Fresh", "modified_at": 1_800_000_000.125},
            {"doc_id": "mixed", "title": "Mixed", "modified_at": 1_800_000_001.5},
        ]
        metas = [
            {"doc_id": "old", "title": "Old", "updated_at": 1_799_999_999_000},
            {"doc_id": "mixed", "title": "Mixed", "updated_at": 1_799_999_990_000},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            rows = recent_documents(backups, metas, [], log_root=Path(tmpdir))
        self.assertEqual([r["doc_id"] for r in rows], ["mixed", "fresh", "old"])
        self.assertEqual(rows[0]["sort_ts"], 1_800_000_001_500)
        self.assertEqual(rows[1]["sort_ts"], 1_800_000_000_125)
        self.assertEqual(rows[0]["backup_modified_at"], 1_800_000_001.5)

    def test_docs_command_uses_metadata_title_for_shared_template(self):
        docs = [
            {"doc_id": "a", "title": "Template", "backup_file": "a.json", "modified_at": 2},
            {"doc_id": "b", "title": "Template", "backup_file": "b.json", "modified_at": 1},
            {"doc_id": "c", "title": "Local heading", "backup_file": "c.json", "modified_at": 0},
        ]
        metas = [{"doc_id": "a", "title": "Day A"}, {"doc_id": "b", "title": "Day B"}]
        stdout = io.StringIO()
        with (
            mock.patch("mubu_probe.load_latest_backups", return_value=docs),
            mock.patch("mubu_probe.load_document_metas", return_value=metas),
            contextlib.redirect_stdout(stdout),
        ):
            result = main(["docs", "--json"])
        self.assertEqual(result, 0)
        rows = json.loads(stdout.getvalue())
        self.assertEqual([r["title"] for r in rows], ["Day A", "Day B", "Local heading"])
        self.assertEqual([r["title_source"] for r in rows], ["metadata", "metadata", "first_node"])


class SnapshotDiffTests(unittest.TestCase):
    def write(self, directory, name, nodes, mtime):
        path = directory / name
        path.write_text(json.dumps({"nodes": nodes}, ensure_ascii=False), encoding="utf-8-sig")
        os.utime(path, (mtime, mtime))
        return path

    def test_local_snapshots_report_only_real_node_changes_by_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            doc = root / "docA"
            doc.mkdir()
            self.write(doc, "old.json", [
                {"id": "stable", "text": "旧内容"},
                {"id": "removed", "text": "private removed"},
                {"id": "parent", "text": "parent", "children": [{"id": "moved", "text": "move me"}]},
                {"id": "untouched", "text": "unchanged"},
            ], 1_800_000_000)
            self.write(doc, "new.json", [
                {"id": "added", "text": "private added"},
                {"id": "stable", "text": "新内容"},
                {"id": "parent", "text": "parent", "children": []},
                {"id": "moved", "text": "move me"},
                {"id": "untouched", "text": "unchanged"},
            ], 1_800_000_001)
            result = snapshot_diff(root, "docA")
            self.assertEqual(result["counts"], {"added": 1, "removed": 1, "edited": 1, "reparented": 1})
            self.assertEqual(result["changed_nodes"], 4)
            self.assertNotIn("private", json.dumps(result))
            self.assertNotIn("旧内容", json.dumps(result, ensure_ascii=False))
            self.assertEqual(result["before"]["filename"], "old.json")
            self.assertEqual(result["after"]["filename"], "new.json")
            with_text = snapshot_diff(root, "docA", include_text=True, limit=2)
            self.assertEqual(with_text["changed_nodes"], 4)
            self.assertTrue(with_text["truncated"])
            self.assertEqual(len(with_text["changes"]), 2)
            edited = next(c for c in with_text["changes"] if c["node_id"] == "stable")
            self.assertEqual(edited["before"]["text"], "旧内容")
            self.assertEqual(edited["after"]["text"], "新内容")

    def test_previous_and_invalid_snapshot_inputs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            doc = root / "docA"
            doc.mkdir()
            self.write(doc, "one.json", [{"id": "a", "text": "one"}], 1)
            self.write(doc, "two.json", [{"id": "a", "text": "two"}], 2)
            self.write(doc, "three.json", [{"id": "a", "text": "two"}], 3)
            self.assertEqual(snapshot_diff(root, "docA")["changed_nodes"], 0)
            self.assertEqual(snapshot_diff(root, "docA", previous=2)["counts"]["edited"], 1)
            with self.assertRaises(ValueError):
                snapshot_diff(root, "../docA")
            with self.assertRaises(ValueError):
                snapshot_diff(root, "docA", previous=3)
            with self.assertRaises(ValueError):
                snapshot_diff(root, "docA", limit=-1)
            self.write(doc, "duplicate.json", [{"id": "a"}, {"id": "a"}], 4)
            with self.assertRaisesRegex(ValueError, "duplicate node IDs"):
                snapshot_diff(root, "docA")

    def test_probe_snapshot_diff_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            doc = root / "docA"
            doc.mkdir()
            self.write(doc, "a.json", [{"id": "n", "text": "first"}], 1)
            self.write(doc, "b.json", [{"id": "n", "text": "second"}], 2)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["snapshot-diff", "docA", "--root", str(root), "--json"]), 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["counts"]["edited"], 1)
            self.assertFalse(payload["text_included"])


class SearchTests(unittest.TestCase):
    def test_search_documents_finds_text_and_note(self):
        docs = [
            {
                "doc_id": "docA",
                "backup_file": "/tmp/docA.json",
                "title": "项目计划",
                "data": {
                    "nodes": [
                        {
                            "id": "n1",
                            "text": "<span>简历做一下更新</span>",
                            "note": "<span>今天处理</span>",
                            "children": [],
                        }
                    ]
                },
            }
        ]

        hits = search_documents(docs, "简历")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["doc_id"], "docA")
        self.assertEqual(hits[0]["node_id"], "n1")
        self.assertEqual(hits[0]["text"], "简历做一下更新")

    def test_search_command_prefers_metadata_title_when_available(self):
        docs = [
            {
                "doc_id": "docA",
                "backup_file": "/tmp/docA.json",
                "title": "backup title",
                "data": {
                    "nodes": [
                        {
                            "id": "n1",
                            "text": "<span>小确幸</span>",
                            "note": "",
                            "children": [],
                        }
                    ]
                },
            }
        ]
        metas = [
            {
                "doc_id": "docA",
                "folder_id": "dailyA",
                "title": "日记/复盘/小确幸 集结地（1）",
                "updated_at": 20,
            }
        ]

        stdout = io.StringIO()
        with (
            mock.patch("mubu_probe.load_latest_backups", return_value=docs),
            mock.patch("mubu_probe.load_document_metas", return_value=metas),
            contextlib.redirect_stdout(stdout),
        ):
            result = main(["search", "小确幸", "--json"])

        self.assertEqual(result, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload[0]["doc_id"], "docA")
        self.assertEqual(payload[0]["title"], "日记/复盘/小确幸 集结地（1）")


class ClientSyncParsingTests(unittest.TestCase):
    def test_parse_client_sync_line_extracts_change_request(self):
        line = (
            '[2026-03-17T17:18:40.006] [INFO] clientSync - Info:  Net request 45715 '
            '{"pathname":"/v3/api/colla/events","data":{"memberId":"7992964417993318",'
            '"type":"CHANGE","version":209,"documentId":"doc-demo-01","events":[{"name":"create"}]},'
            '"method":"POST"}'
        )

        parsed = parse_client_sync_line(line)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["timestamp"], "2026-03-17T17:18:40.006")
        self.assertEqual(parsed["kind"], "change_request")
        self.assertEqual(parsed["document_id"], "doc-demo-01")
        self.assertEqual(parsed["event_type"], "CHANGE")
        self.assertEqual(parsed["version"], 209)


class FolderNormalizationTests(unittest.TestCase):
    def test_normalize_folder_record_extracts_parent_children_and_timestamps(self):
        raw = {
            "id": "folder-root-01",
            "|o": "Workspace",
            "|h": "0",
            "|p": '[{"id":"doc-link-001","type":"doc"},{"id":"folder-daily-01","type":"folder"}]',
            "|d": 1753841934779,
            "|n": 1773313495971,
            "|t": 1773313495971,
            "|v": 1773313495971,
            "_rev": "2792-d896b5c6a897c7c7b5e61487029f29ad",
        }

        normalized = normalize_folder_record(raw)
        self.assertEqual(normalized["folder_id"], "folder-root-01")
        self.assertEqual(normalized["name"], "Workspace")
        self.assertEqual(normalized["parent_id"], "0")
        self.assertEqual(normalized["created_at"], 1753841934779)
        self.assertEqual(normalized["updated_at"], 1773313495971)
        self.assertEqual(normalized["children"][0]["id"], "doc-link-001")
        self.assertEqual(normalized["children"][1]["type"], "folder")


class DocumentMetaNormalizationTests(unittest.TestCase):
    def test_normalize_document_meta_record_extracts_folder_title_and_times(self):
        raw = {
            "id": "1kapleatfQ0",
            "|h": "folder-daily-01",
            "|n": "11.24",
            "|e": 1763865805160,
            "|z": 1764003928841,
            "|B": 1764003934105,
            "|m": 1764003934105,
            "|j": 48,
            "|d": "NewSyncApp",
            "_rev": "915-ca5340b309a22ea63f8990f806765fbc",
        }

        normalized = normalize_document_meta_record(raw)
        self.assertEqual(normalized["doc_id"], "1kapleatfQ0")
        self.assertEqual(normalized["folder_id"], "folder-daily-01")
        self.assertEqual(normalized["title"], "11.24")
        self.assertEqual(normalized["created_at"], 1763865805160)
        self.assertEqual(normalized["updated_at"], 1764003934105)
        self.assertEqual(normalized["word_count"], 48)
        self.assertEqual(normalized["source"], "NewSyncApp")

    def test_load_document_metas_merges_recent_app_log_document_name_for_template_created_doc(self):
        with tempfile.TemporaryDirectory() as storage_tmp, tempfile.TemporaryDirectory() as log_tmp:
            storage_root = Path(storage_tmp)
            log_root = Path(log_tmp)

            document_meta_dir = storage_root / "mubu_desktop_app-rxdb-1-document_meta"
            document_meta_dir.mkdir(parents=True)
            (document_meta_dir / "000001.log").write_text(
                "\n".join(
                    [
                        json.dumps(
                            {
                                "id": "doc-old",
                                "|h": "dailyA",
                                "|n": "26.3.18",
                                "|e": 100,
                                "|m": 200,
                                "|j": 1,
                                "|d": "NewSyncApp",
                                "_rev": "1-old",
                            },
                            ensure_ascii=False,
                        )
                    ]
                )
            )

            app_log_lines = [
                (
                    '[2026-03-22T15:39:15.103] [INFO] TransferNet - Intercept '
                    'URL[/v3/api/template/set_doc] options:  '
                    + json.dumps(
                        {
                            "url": "/v3/api/template/set_doc",
                            "data": {"docId": "doc-new", "folderId": "dailyA"},
                            "windowId": 1,
                        },
                        ensure_ascii=False,
                    )
                ),
                (
                    '[2026-03-22T15:39:43.627] [INFO] TransferNet - Pass '
                    'URL[/v3/api/document/get_doc_name] options: '
                    + json.dumps(
                        {
                            "url": "/v3/api/document/get_doc_name",
                            "data": {"docId": "doc-new"},
                            "windowId": 1,
                        },
                        ensure_ascii=False,
                    )
                ),
                (
                    '[2026-03-22T15:39:43.661] [INFO] TransferNet - Pass '
                    'URL[/v3/api/document/get_doc_name] Response:  '
                    + json.dumps(
                        {
                            "code": 0,
                            "data": json.dumps(
                                {"name": "26.3.22", "ct": 300, "ut": 400},
                                ensure_ascii=False,
                            ),
                        },
                        ensure_ascii=False,
                    )
                ),
            ]
            (log_root / "app.log").write_text("\n".join(app_log_lines))

            metas = load_document_metas(storage_root, log_root=log_root)
            folders = [
                {"folder_id": "rootA", "name": "博一", "parent_id": "0"},
                {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
            ]

            docs, folder, ambiguous = folder_documents(metas, folders, "博一/Daily tasks")
            selected, _ = choose_current_daily_document(docs)

        self.assertEqual(ambiguous, [])
        self.assertEqual(folder["folder_id"], "dailyA")
        self.assertEqual(selected["doc_id"], "doc-new")
        self.assertEqual(selected["title"], "26.3.22")


class LinkExtractionTests(unittest.TestCase):
    def test_extract_doc_links_finds_mubu_doc_mentions(self):
        markup = (
            '<span>参考</span>'
            '<a class="mention mm-iconfont" href="https://mubu.com/docdoc-link-001" '
            'data-token="doc-link-001">DDL表(To Do List)</a>'
        )

        links = extract_doc_links(markup)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["target_doc_id"], "doc-link-001")
        self.assertEqual(links[0]["label"], "DDL表(To Do List)")


class PathResolutionTests(unittest.TestCase):
    def setUp(self):
        self.folders = [
            {"folder_id": "rootA", "name": "Workspace", "parent_id": "0"},
            {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
            {"folder_id": "rootB", "name": "Archive", "parent_id": "0"},
            {"folder_id": "dailyB", "name": "Daily tasks", "parent_id": "rootB"},
        ]
        self.document_metas = [
            {"doc_id": "docA", "folder_id": "dailyA", "title": "26.03.16", "updated_at": 20},
            {"doc_id": "docA2", "folder_id": "dailyA", "title": "26.03.16", "updated_at": 25},
            {"doc_id": "docB", "folder_id": "dailyA", "title": "26.3.15", "updated_at": 10},
            {"doc_id": "docC", "folder_id": "dailyB", "title": "26.03.16", "updated_at": 30},
        ]
        self.backups = [
            {
                "doc_id": "docA2",
                "title": "today root",
                "backup_file": "/tmp/docA2.json",
                "modified_at": 123.0,
                "data": {"viewType": "OUTLINE", "nodes": [{"id": "n1", "text": "<span>today</span>", "children": []}]},
            }
        ]

    def test_folder_documents_supports_full_folder_path(self):
        docs, folder, ambiguous = folder_documents(self.document_metas, self.folders, "Workspace/Daily tasks")
        self.assertEqual(ambiguous, [])
        self.assertEqual(folder["folder_id"], "dailyA")
        self.assertEqual([doc["doc_id"] for doc in docs], ["docA2", "docB"])
        self.assertEqual(docs[0]["doc_path"], "Workspace/Daily tasks/26.03.16")

    def test_folder_documents_detects_ambiguous_folder_name(self):
        docs, folder, ambiguous = folder_documents(self.document_metas, self.folders, "Daily tasks")
        self.assertEqual(docs, [])
        self.assertIsNone(folder)
        self.assertEqual(len(ambiguous), 2)

    def test_resolve_document_reference_supports_full_doc_path(self):
        doc, ambiguous = resolve_document_reference(self.document_metas, self.folders, "Workspace/Daily tasks/26.03.16")
        self.assertEqual(ambiguous, [])
        self.assertEqual(doc["doc_id"], "docA2")
        self.assertEqual(doc["doc_path"], "Workspace/Daily tasks/26.03.16")

    def test_resolve_document_reference_detects_ambiguous_title(self):
        doc, ambiguous = resolve_document_reference(self.document_metas, self.folders, "26.03.16")
        self.assertIsNone(doc)
        self.assertEqual(len(ambiguous), 2)
        self.assertEqual({item["doc_id"] for item in ambiguous}, {"docA2", "docC"})

    def test_resolve_document_reference_collapses_same_path_duplicates_for_title(self):
        folders = [
            {"folder_id": "rootA", "name": "Workspace", "parent_id": "0"},
            {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
        ]
        metas = [
            {"doc_id": "old", "folder_id": "dailyA", "title": "26.03.18", "updated_at": 10},
            {"doc_id": "new", "folder_id": "dailyA", "title": "26.03.18", "updated_at": 20},
        ]

        doc, ambiguous = resolve_document_reference(metas, folders, "26.03.18")

        self.assertEqual(ambiguous, [])
        self.assertEqual(doc["doc_id"], "new")

    def test_resolve_document_reference_prefers_newer_timestamp_over_higher_revision_across_doc_ids(self):
        folders = [
            {"folder_id": "rootA", "name": "Workspace", "parent_id": "0"},
            {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
        ]
        metas = [
            {
                "doc_id": "old-high-rev",
                "folder_id": "dailyA",
                "title": "26.03.19",
                "updated_at": 10,
                "_rev": "999-older",
            },
            {
                "doc_id": "new-low-rev",
                "folder_id": "dailyA",
                "title": "26.03.19",
                "updated_at": 20,
                "_rev": "1-newer",
            },
        ]

        doc, ambiguous = resolve_document_reference(metas, folders, "Workspace/Daily tasks/26.03.19")

        self.assertEqual(ambiguous, [])
        self.assertEqual(doc["doc_id"], "new-low-rev")

    def test_resolve_document_reference_keeps_raw_doc_id_lookup_even_if_logical_path_dedupes_to_newer_doc(self):
        folders = [
            {"folder_id": "rootA", "name": "Workspace", "parent_id": "0"},
            {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
        ]
        metas = [
            {"doc_id": "old-doc", "folder_id": "dailyA", "title": "Shared", "updated_at": 10},
            {"doc_id": "new-doc", "folder_id": "dailyA", "title": "Shared", "updated_at": 20},
        ]

        doc, ambiguous = resolve_document_reference(metas, folders, "old-doc")

        self.assertEqual(ambiguous, [])
        self.assertEqual(doc["doc_id"], "old-doc")
        self.assertEqual(doc["doc_path"], "Workspace/Daily tasks/Shared")

    def test_resolve_document_reference_can_fallback_to_backup_doc_id_when_metadata_is_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_root = Path(tmpdir)
            doc_dir = backup_root / "doc-backup-only"
            doc_dir.mkdir()
            (doc_dir / "2026-03-23 09'00.json").write_text(
                json.dumps(
                    {
                        "nodes": [
                            {
                                "id": "n1",
                                "text": "<span>Backup Only Title</span>",
                                "children": [],
                            }
                        ]
                    }
                )
            )

            with mock.patch("mubu_probe.DEFAULT_BACKUP_ROOT", backup_root):
                doc, ambiguous = resolve_document_reference(self.document_metas, self.folders, "doc-backup-only")

        self.assertEqual(ambiguous, [])
        self.assertEqual(doc["doc_id"], "doc-backup-only")
        self.assertEqual(doc["title"], "Backup Only Title")
        self.assertEqual(doc["doc_path"], "doc-backup-only")

    def test_show_document_by_reference_uses_resolved_path(self):
        payload, ambiguous = show_document_by_reference(
            self.backups,
            self.document_metas,
            self.folders,
            "Workspace/Daily tasks/26.03.16",
        )
        self.assertEqual(ambiguous, [])
        self.assertEqual(payload["doc_id"], "docA2")
        self.assertEqual(payload["title"], "26.03.16")
        self.assertEqual(payload["folder_path"], "Workspace/Daily tasks")
        self.assertEqual(payload["doc_path"], "Workspace/Daily tasks/26.03.16")
        self.assertEqual(payload["nodes"][0]["text"], "today")


class DocumentMetadataOverlayTests(unittest.TestCase):
    def test_document_links_prefers_metadata_title_for_source_document(self):
        links = document_links(
            [
                {
                    "doc_id": "docA",
                    "title": "root node title",
                    "data": {
                        "nodes": [
                            {
                                "id": "n1",
                                "text": (
                                    '<a class="mention mm-iconfont" '
                                    'href="https://mubu.com/docdoc-target-1" '
                                    'data-token="doc-target-1">Target Doc</a>'
                                ),
                                "children": [],
                            }
                        ]
                    },
                }
            ],
            "docA",
            title_lookup={"docA": "26.03.18", "doc-target-1": "Target Doc"},
        )

        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["source_doc_title"], "26.03.18")

    def test_show_command_prefers_metadata_title_and_path_when_available(self):
        backups = [
            {
                "doc_id": "docA",
                "title": "root node title",
                "backup_file": "/tmp/docA.json",
                "modified_at": 123.0,
                "data": {
                    "viewType": "OUTLINE",
                    "nodes": [{"id": "n1", "text": "<span>today</span>", "children": []}],
                },
            }
        ]
        metas = [{"doc_id": "docA", "folder_id": "dailyA", "title": "26.03.18", "updated_at": 20}]
        folders = [
            {"folder_id": "rootA", "name": "Workspace", "parent_id": "0"},
            {"folder_id": "dailyA", "name": "Daily tasks", "parent_id": "rootA"},
        ]

        stdout = io.StringIO()
        with (
            mock.patch("mubu_probe.load_latest_backups", return_value=backups),
            mock.patch("mubu_probe.load_document_metas", return_value=metas),
            mock.patch("mubu_probe.load_folders", return_value=folders),
            contextlib.redirect_stdout(stdout),
        ):
            result = main(["show", "docA", "--json"])

        self.assertEqual(result, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["title"], "26.03.18")
        self.assertEqual(payload["folder_path"], "Workspace/Daily tasks")
        self.assertEqual(payload["doc_path"], "Workspace/Daily tasks/26.03.18")


class DocumentNodeListingTests(unittest.TestCase):
    def test_list_document_nodes_flattens_tree_for_agent_targeting(self):
        data = {
            "nodes": [
                {
                    "id": "root-1",
                    "text": "<span>日志流</span>",
                    "note": "<span>顶层</span>",
                    "modified": 10,
                    "children": [
                        {
                            "id": "child-1",
                            "text": "<span>简历做一下</span>",
                            "note": "",
                            "modified": 20,
                            "children": [],
                        }
                    ],
                }
            ]
        }

        nodes = list_document_nodes(data)
        self.assertEqual(len(nodes), 2)
        self.assertEqual(nodes[0]["node_id"], "root-1")
        self.assertEqual(nodes[0]["path"], ["nodes", 0])
        self.assertEqual(nodes[0]["depth"], 0)
        self.assertEqual(nodes[0]["text"], "日志流")
        self.assertEqual(nodes[1]["node_id"], "child-1")
        self.assertEqual(nodes[1]["path"], ["nodes", 0, 0])
        self.assertEqual(nodes[1]["depth"], 1)
        self.assertEqual(nodes[1]["text"], "简历做一下")

    def test_list_document_nodes_supports_query_and_max_depth(self):
        data = {
            "nodes": [
                {
                    "id": "root-1",
                    "text": "<span>日志流</span>",
                    "note": "",
                    "modified": 10,
                    "children": [
                        {
                            "id": "child-1",
                            "text": "<span>简历做一下</span>",
                            "note": "",
                            "modified": 20,
                            "children": [],
                        }
                    ],
                }
            ]
        }

        only_root = list_document_nodes(data, max_depth=0)
        self.assertEqual([item["node_id"] for item in only_root], ["root-1"])

        queried = list_document_nodes(data, query="简历")
        self.assertEqual([item["node_id"] for item in queried], ["child-1"])


class DailySelectionTests(unittest.TestCase):
    def test_parse_daily_title_date_accepts_template_suffixes_and_ranges(self):
        self.assertEqual(parse_daily_title_date("26.3.22模板"), date(2026, 3, 22))
        self.assertEqual(parse_daily_title_date("26.03.21模板更新"), date(2026, 3, 21))
        self.assertEqual(parse_daily_title_date("26.3.19-20"), date(2026, 3, 19))
        self.assertEqual(parse_daily_title_date("2026年3月18日"), date(2026, 3, 18))
        self.assertEqual(parse_daily_title_date("3.17模板", default_year=2026), date(2026, 3, 17))
        self.assertIsNone(parse_daily_title_date("DDL表"))

    def test_format_daily_title_for_date_preserves_source_style_and_strips_template_suffix(self):
        self.assertEqual(format_daily_title_for_date("26.3.22模板", date(2026, 3, 23)), "26.3.23")
        self.assertEqual(format_daily_title_for_date("26.03.22模板更新", date(2026, 3, 23)), "26.03.23")
        self.assertEqual(format_daily_title_for_date("2026年3月22日模板", date(2026, 3, 23)), "2026年3月23日")
        self.assertEqual(format_daily_title_for_date("3.22模板", date(2026, 3, 23)), "3.23")

    def test_looks_like_daily_title_accepts_date_titles_and_rejects_templates(self):
        self.assertTrue(looks_like_daily_title("26.03.16"))
        self.assertTrue(looks_like_daily_title("26.3.8-3.9"))
        self.assertTrue(looks_like_daily_title("2026-03-18"))
        self.assertTrue(looks_like_daily_title("2026年3月18日"))
        self.assertFalse(looks_like_daily_title("DDL表"))
        self.assertFalse(looks_like_daily_title("26.2.22模板更新"))

    def test_choose_current_daily_document_prefers_latest_date_titled_doc(self):
        docs = [
            {"doc_id": "template", "title": "26.2.22模板更新", "updated_at": 90},
            {"doc_id": "ddl", "title": "DDL表", "updated_at": 100},
            {"doc_id": "today", "title": "26.03.16", "updated_at": 120},
            {"doc_id": "yesterday", "title": "26.3.15", "updated_at": 110},
        ]

        selected, candidates = choose_current_daily_document(docs)
        self.assertEqual(selected["doc_id"], "today")
        self.assertEqual([item["doc_id"] for item in candidates], ["today", "yesterday"])

    def test_choose_current_daily_document_accepts_full_year_and_cn_date_titles(self):
        docs = [
            {"doc_id": "older", "title": "2026年3月17日", "updated_at": 90},
            {"doc_id": "latest", "title": "2026-03-18", "updated_at": 120},
            {"doc_id": "other", "title": "项目看板", "updated_at": 130},
        ]

        selected, candidates = choose_current_daily_document(docs)
        self.assertEqual(selected["doc_id"], "latest")
        self.assertEqual([item["doc_id"] for item in candidates], ["latest", "older"])

    def test_choose_current_daily_document_can_fallback_to_any_title(self):
        docs = [
            {"doc_id": "ddl", "title": "DDL表", "updated_at": 100},
            {"doc_id": "template", "title": "模板更新", "updated_at": 90},
        ]

        selected, candidates = choose_current_daily_document(docs, allow_non_daily_titles=True)
        self.assertEqual(selected["doc_id"], "ddl")
        self.assertEqual([item["doc_id"] for item in candidates], ["ddl", "template"])

    def test_find_daily_document_for_date_prefers_non_template_doc(self):
        docs = [
            {"doc_id": "today-template", "title": "26.3.23模板", "updated_at": 120},
            {"doc_id": "today", "title": "26.3.23", "updated_at": 110},
            {"doc_id": "older", "title": "26.3.22", "updated_at": 100},
        ]

        selected, candidates = find_daily_document_for_date(docs, date(2026, 3, 23))

        self.assertEqual(selected["doc_id"], "today")
        self.assertEqual([item["doc_id"] for item in candidates], ["today"])

    def test_choose_daily_template_source_prefers_latest_template_panel_for_latest_date(self):
        docs = [
            {"doc_id": "today", "title": "26.3.23", "updated_at": 140},
            {"doc_id": "latest-template", "title": "26.3.22模板", "updated_at": 130},
            {"doc_id": "latest-filled", "title": "26.3.22", "updated_at": 120},
            {"doc_id": "older-template", "title": "26.3.21模板", "updated_at": 200},
        ]

        selected, candidates = choose_daily_template_source(docs, date(2026, 3, 23))

        self.assertEqual(selected["doc_id"], "latest-template")
        self.assertEqual(
            [item["doc_id"] for item in candidates],
            ["latest-template", "latest-filled", "older-template"],
        )


class DocumentMutationRequestTests(unittest.TestCase):
    def test_build_copy_doc_request_uses_source_document_id(self):
        request = build_copy_doc_request("doc-source-1")

        self.assertEqual(request["pathname"], "/v3/api/list/copy_doc")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["data"], {"id": "doc-source-1"})

    def test_build_rename_doc_request_uses_document_id_and_name(self):
        request = build_rename_doc_request("doc-target-1", "26.3.23")

        self.assertEqual(request["pathname"], "/v3/api/list/rename_doc")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(
            request["data"],
            {"documentId": "doc-target-1", "name": "26.3.23"},
        )


class WritePathTests(unittest.TestCase):
    def test_node_path_to_api_path_expands_child_hops(self):
        self.assertEqual(node_path_to_api_path(("nodes", 3)), ["nodes", 3])
        self.assertEqual(
            node_path_to_api_path(("nodes", 3, 0, 2)),
            ["nodes", 3, "children", 0, "children", 2],
        )

    def test_normalize_user_record_extracts_auth_and_profile_fields(self):
        raw = {
            "id": 16166162,
            "|u": "jwt-token-value",
            "|i": "Example User",
            "|n": "15500000000",
            "|o": "https://document-image.mubu.com/photo/example.jpg",
            "|w": "20270221",
            "|h": 1773649029957,
            "_rev": "1-abc",
        }

        normalized = normalize_user_record(raw)
        self.assertEqual(normalized["user_id"], "16166162")
        self.assertEqual(normalized["token"], "jwt-token-value")
        self.assertEqual(normalized["display_name"], "Example User")
        self.assertEqual(normalized["phone"], "15500000000")
        self.assertEqual(normalized["updated_at"], 1773649029957)

    def test_latest_doc_member_context_picks_most_recent_member_id(self):
        events = [
            {"timestamp": "2026-03-17T17:18:40.006", "document_id": "doc-demo-01", "member_id": "old-member"},
            {"timestamp": "2026-03-17T18:32:48.609", "document_id": "other-doc", "member_id": "ignore-me"},
            {"timestamp": "2026-03-17T18:40:01.000", "document_id": "doc-demo-01", "member_id": "new-member"},
        ]

        context = latest_doc_member_context(events, "doc-demo-01")
        self.assertEqual(context["member_id"], "new-member")
        self.assertEqual(context["last_seen_at"], "2026-03-17T18:40:01.000")

    def test_build_api_headers_matches_desktop_shape(self):
        user = {"user_id": "16166162", "token": "jwt-token-value"}

        headers = build_api_headers(user, platform_version="10.0.26100")
        self.assertEqual(headers["mubu-desktop"], "true")
        self.assertEqual(headers["platform"], "windows")
        self.assertEqual(headers["platform-version"], "10.0.26100")
        self.assertEqual(headers["User-Agent"], "windows Mubu Electron")
        self.assertEqual(headers["userId"], "16166162")
        self.assertEqual(headers["token"], "jwt-token-value")
        self.assertEqual(headers["Content-Type"], "application/json;")

    def test_build_text_update_request_builds_server_side_change_payload(self):
        node = {
            "id": "node-1",
            "text": [{"type": 1, "text": "简历做一下"}],
            "modified": 1773739119771,
        }

        request = build_text_update_request(
            doc_id="doc-demo-01",
            member_id="7992964417993318",
            version=256,
            node=node,
            path=("nodes", 3, "children", 0),
            new_text="简历做一下更新",
            modified_ms=1773744000000,
        )

        self.assertEqual(request["pathname"], "/v3/api/colla/events")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["data"]["documentId"], "doc-demo-01")
        self.assertEqual(request["data"]["memberId"], "7992964417993318")
        self.assertEqual(request["data"]["version"], 256)
        event = request["data"]["events"][0]
        self.assertEqual(event["name"], "update")
        updated = event["updated"][0]
        self.assertEqual(updated["updated"]["id"], "node-1")
        self.assertEqual(updated["updated"]["text"], "<span>简历做一下更新</span>")
        self.assertEqual(updated["updated"]["modified"], 1773744000000)
        self.assertEqual(updated["original"]["text"], "<span>简历做一下</span>")
        self.assertEqual(updated["path"], ["nodes", 3, "children", 0])

    def test_build_create_child_request_builds_create_payload(self):
        parent_node = {
            "id": "node-demo1",
            "children": [
                {"id": "child-0"},
                {"id": "child-1"},
            ],
        }

        request = build_create_child_request(
            doc_id="doc-demo-01",
            member_id="7992964417993318",
            version=257,
            parent_node=parent_node,
            parent_path=("nodes", 3, 0),
            text="继续推进 create-child",
            note="先 dry-run",
            child_id="new-child-1",
            modified_ms=1773748000000,
        )

        self.assertEqual(request["pathname"], "/v3/api/colla/events")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["data"]["documentId"], "doc-demo-01")
        self.assertEqual(request["data"]["memberId"], "7992964417993318")
        self.assertEqual(request["data"]["version"], 257)
        event = request["data"]["events"][0]
        self.assertEqual(event["name"], "create")
        created = event["created"][0]
        self.assertEqual(created["index"], 2)
        self.assertEqual(created["parentId"], "node-demo1")
        self.assertEqual(
            created["path"],
            ["nodes", 3, "children", 0, "children", 2],
        )
        self.assertEqual(created["node"]["id"], "new-child-1")
        self.assertEqual(created["node"]["taskStatus"], 0)
        self.assertEqual(created["node"]["text"], "<span>继续推进 create-child</span>")
        self.assertEqual(created["node"]["note"], "<span>先 dry-run</span>")
        self.assertEqual(created["node"]["modified"], 1773748000000)
        self.assertEqual(created["node"]["children"], [])
        self.assertTrue(created["node"]["forceUpdate"])

    def test_parent_context_for_nested_node_path_returns_parent_and_index(self):
        data = {
            "nodes": [
                {
                    "id": "root-1",
                    "children": [
                        {
                            "id": "child-1",
                            "children": [
                                {
                                    "id": "leaf-1",
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ]
        }

        parent_node, parent_path, index = parent_context_for_path(data, ("nodes", 0, 0, 0))
        self.assertEqual(parent_node["id"], "child-1")
        self.assertEqual(parent_path, ("nodes", 0, 0))
        self.assertEqual(index, 0)

    def test_parent_context_for_root_node_path_returns_none_parent(self):
        data = {
            "nodes": [
                {
                    "id": "root-1",
                    "children": [],
                }
            ]
        }

        parent_node, parent_path, index = parent_context_for_path(data, ("nodes", 0))
        self.assertIsNone(parent_node)
        self.assertIsNone(parent_path)
        self.assertEqual(index, 0)

    def test_build_delete_node_request_builds_delete_payload(self):
        node = {
            "id": "child-2",
            "modified": 1773757000000,
            "text": "<span>临时删除节点</span>",
            "note": "<span>delete dry-run</span>",
            "children": [],
        }
        parent_node = {
            "id": "node-demo1",
        }

        request = build_delete_node_request(
            doc_id="doc-demo-01",
            member_id="7992964417993318",
            version=258,
            node=node,
            path=("nodes", 3, 0, 2),
            parent_node=parent_node,
        )

        self.assertEqual(request["pathname"], "/v3/api/colla/events")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["data"]["documentId"], "doc-demo-01")
        self.assertEqual(request["data"]["memberId"], "7992964417993318")
        self.assertEqual(request["data"]["version"], 258)
        event = request["data"]["events"][0]
        self.assertEqual(event["name"], "delete")
        deleted = event["deleted"][0]
        self.assertEqual(deleted["parentId"], "node-demo1")
        self.assertEqual(deleted["index"], 2)
        self.assertEqual(
            deleted["path"],
            ["nodes", 3, "children", 0, "children", 2],
        )
        self.assertEqual(deleted["node"]["id"], "child-2")
        self.assertEqual(deleted["node"]["text"], "<span>临时删除节点</span>")
        self.assertEqual(deleted["node"]["note"], "<span>delete dry-run</span>")


if __name__ == "__main__":
    unittest.main()
