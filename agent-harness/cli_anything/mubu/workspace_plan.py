"""Previewed workspace batches with conflict checks and durable progress.

No deletion is part of this protocol. A failed/uncertain write is never retried
blindly. Journals contain private note content and are created with mode 0600.
"""
from __future__ import annotations

import copy
import json
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cli_anything.mubu.markdown_assets import materialize_images
from cli_anything.mubu.markdown_import import compile_markdown
from cli_anything.mubu.workspace_api import WorkspaceAPI, observed_at

FORMAT = "mubu-workspace-plan/v1"
FIELDS = {
    "folder-create": {"name", "folder_id", "reuse"},
    "document-create": {"title", "markdown", "folder_id", "source_dir", "base_url", "link_map"},
    "document-move": {"id", "from_folder_id", "to_folder_id"},
    "folder-move": {"id", "from_folder_id", "to_folder_id"},
    "document-rename": {"id", "from_folder_id", "name"},
    "folder-rename": {"id", "from_folder_id", "name"},
}


def private_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def resolve(value: str, results: dict[str, dict[str, Any]]) -> str:
    if value.startswith("$"):
        return str(results[value[1:]]["id"])
    return value


def item_state(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in ("id", "name", "folder_id", "updated_at", "version", "encrypted")}


def check_step(step: dict[str, Any], seen: dict[str, str]) -> None:
    op = step.get("op")
    if op not in FIELDS:
        raise ValueError(f"unsupported operation: {op}; deletion is not supported in workspace plans")
    unknown = set(step) - FIELDS[op] - {"step", "op"}
    if unknown:
        raise ValueError(f"unknown step fields: {sorted(unknown)}")
    if not isinstance(step.get("step"), str) or not step["step"] or step["step"] in seen:
        raise ValueError("each step needs a unique non-empty 'step' name")
    required = {"folder-create": ("name",), "document-create": ("title", "markdown"),
                "document-move": ("id", "from_folder_id", "to_folder_id"),
                "folder-move": ("id", "from_folder_id", "to_folder_id"),
                "document-rename": ("id", "from_folder_id", "name"),
                "folder-rename": ("id", "from_folder_id", "name")}[op]
    for field in required:
        if not isinstance(step.get(field), str) or not step[field].strip():
            raise ValueError(f"{op} requires non-empty string {field}")
    if "reuse" in step and not isinstance(step["reuse"], bool):
        raise ValueError("reuse must be true or false")
    if op == "document-create":
        for field in ("source_dir", "base_url"):
            if field in step and (not isinstance(step[field], str) or not step[field].strip()):
                raise ValueError(f"{field} must be a non-empty string")
        if "link_map" in step and (not isinstance(step["link_map"], dict) or
                                  not all(isinstance(key, str) and isinstance(value, str) for key, value in step["link_map"].items())):
            raise ValueError("link_map must map reference strings to absolute URL strings")
    for field in ("folder_id", "from_folder_id", "to_folder_id", "id"):
        if field not in step:
            continue
        value = step[field]
        if not isinstance(value, str) or not value:
            raise ValueError(f"{field} must be a non-empty string")
        if value.startswith("$"):
            previous = seen.get(value[1:])
            expected = "document-create" if field == "id" and op.startswith("document-") else "folder-create"
            if previous != expected:
                raise ValueError(f"{field} references a missing, later, or wrong-kind create step: {value}")
    if op.startswith("folder-") and step.get("id") == "0":
        raise ValueError("cannot move or rename the root folder")


def ensure_destination(api: WorkspaceAPI, folder_id: str, moving_folder: str | None = None) -> dict[str, Any]:
    listing = api.list_folder(folder_id)
    ancestors = listing.get("ancestors", [])
    if any(x.get("encrypted") for x in ancestors):
        raise ValueError("encrypted destination paths are not supported")
    if moving_folder and (folder_id == moving_folder or any(str(x.get("id")) == moving_folder for x in ancestors)):
        raise ValueError("cannot move a folder into itself or its descendant")
    return listing


def folder_identity(item: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(item["id"]), "name": item.get("name", ""),
            "folder_id": str(item.get("folder_id", item.get("folderId")) or "0"),
            "encrypted": bool(item.get("encrypted"))}


def folder_path(listing: dict[str, Any]) -> list[dict[str, Any]]:
    return [folder_identity(item) for item in listing["ancestors"] if str(item["id"]) != "0"]


def checked_destination(api: WorkspaceAPI, step: dict[str, Any], folder_id: str,
                        results: dict[str, dict[str, Any]], moving_folder: str | None = None,
                        ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if "destination_path" not in step:
        raise ValueError("plan lacks a destination snapshot; prepare a new plan before executing")
    expected = step["destination_path"]
    if expected is None:
        reference = step.get("folder_id") or step.get("to_folder_id") or step["from_folder_id"]
        expected = results[reference[1:]]["folder_path"]
    identities = {item["id"]: item for item in expected}
    # Earlier approved folder moves/creates update the expected tree, not its
    # unrelated live state. This avoids treating our own changes as conflicts.
    for result in results.values():
        for item in result.get("folder_path", []):
            identities[item["id"]] = item
    path: list[dict[str, Any]] = []
    cursor = folder_id
    visited: set[str] = set()
    while cursor != "0":
        if cursor in visited or cursor not in identities:
            raise ValueError("destination snapshot is incomplete; prepare a new plan")
        visited.add(cursor)
        item = identities[cursor]
        path.append(item)
        cursor = item["folder_id"]
    listing = ensure_destination(api, folder_id, moving_folder)
    actual = folder_path(listing)
    if sorted(path, key=lambda item: item["id"]) != sorted(actual, key=lambda item: item["id"]):
        raise RuntimeError("destination path changed after preview; stopped before the next write; prepare a new plan")
    return listing, actual


def kind_for_op(op: str) -> str:
    return "document" if op.startswith("document-") else "folder"


def check_rename_collision(listing: dict[str, Any], kind: str, item_id: str, name: str) -> None:
    key = "documents" if kind == "document" else "folders"
    if any(x["id"] != item_id and x["name"] == name for x in listing[key]):
        raise ValueError("same-name sibling already exists; no rename performed")


def folder_contents(api: WorkspaceAPI, folder_id: str) -> list[dict[str, Any]]:
    listing = api.list_folder(folder_id)
    return [{"kind": kind, **item_state(item)}
            for key, kind in (("documents", "document"), ("folders", "folder"))
            for item in sorted(listing[key], key=lambda item: item["id"])]


def matches_source(api: WorkspaceAPI, step: dict[str, Any], item: dict[str, Any],
                   results: dict[str, dict[str, Any]]) -> bool:
    expected = step["expected"]
    if expected is None:
        return True
    if "expected_contents" not in step:
        return item_state(item) == expected
    folder_id = item["id"]
    departed = {result["id"] for result in results.values()
                if result.get("from_folder_id") == folder_id and result["folder_id"] != folder_id
                and result.get("item", {}).get("kind") == "document"}
    # Moving a child document advances the containing folder's metadata clock.
    # Accept only that clock change, and require the approved remaining contents.
    if departed:
        if folder_identity(item) != folder_identity(expected):
            return False
    elif item_state(item) != expected:
        return False
    remaining = [entry for entry in step["expected_contents"]
                 if entry["kind"] != "document" or entry["id"] not in departed]
    return folder_contents(api, folder_id) == remaining


def prepare_plan(api: WorkspaceAPI, spec: dict[str, Any], *, source_dir: Path | None = None) -> dict[str, Any]:
    if set(spec) != {"steps"} or not isinstance(spec["steps"], list) or not spec["steps"]:
        raise ValueError("spec must contain only a non-empty 'steps' list")
    seen: dict[str, str] = {}
    compiled: list[dict[str, Any]] = []
    edited: set[str] = set()
    document_moves_from: set[str] = set()
    for source in spec["steps"]:
        if not isinstance(source, dict):
            raise ValueError("each step must be an object")
        check_step(source, seen)
        step = copy.deepcopy(source)
        op = step["op"]
        step["destination_path"] = None
        if op.endswith("create"):
            step.setdefault("folder_id", "0")
            folder_id = step["folder_id"]
            if not folder_id.startswith("$"):
                listing = ensure_destination(api, folder_id)
                step["destination_path"] = folder_path(listing)
                key = "folders" if op == "folder-create" else "documents"
                name = step["name"] if op == "folder-create" else step["title"]
                matches = [x for x in listing[key] if x["name"] == name]
                if matches and not (op == "folder-create" and step.get("reuse") and len(matches) == 1 and not matches[0]["encrypted"]):
                    raise ValueError(f"same-name target already exists in folder {folder_id}; inspect before creating")
                step["existing"] = item_state(matches[0]) if matches else None
            else:
                step["existing"] = None
            if op == "document-create":
                directory = Path(step["source_dir"]).expanduser() if step.get("source_dir") else source_dir
                if directory is not None and not directory.is_absolute() and source_dir is not None:
                    directory = source_dir / directory
                step.update(compile_markdown(step["markdown"], source_dir=directory,
                                             base_url=step.get("base_url"), link_map=step.get("link_map")))
                step["import_folder_id"] = "0"  # desktop import contract; then move by ID if needed
        else:
            item_id = step["id"]
            if item_id in edited:
                raise ValueError("move or rename an object at most once per plan")
            edited.add(item_id)
            if not step["from_folder_id"].startswith("$") and not item_id.startswith("$"):
                kind = kind_for_op(op)
                step["expected"] = item_state(api.find_item(step["from_folder_id"], kind, item_id))
            else:
                step["expected"] = None
            target = step.get("to_folder_id", step["from_folder_id"])
            if not target.startswith("$"):
                listing = ensure_destination(api, target, item_id if op == "folder-move" else None)
                step["destination_path"] = folder_path(listing)
                if op.endswith("rename"):
                    check_rename_collision(listing, kind_for_op(op), item_id, step["name"])
            if op == "folder-move" and item_id in document_moves_from and step["expected"] is not None:
                step["expected_contents"] = folder_contents(api, item_id)
            if op == "document-move" and target != step["from_folder_id"]:
                document_moves_from.add(step["from_folder_id"])
        seen[step["step"]] = op
        compiled.append(step)
    return {"format": FORMAT, "plan_id": uuid.uuid4().hex, "account_id": api.user["user_id"],
            "created_at": observed_at(), "steps": compiled, "dry_run": True}


def created_id(data: Any) -> str:
    if isinstance(data, dict):
        folder = data.get("folder")
        if isinstance(folder, dict) and folder.get("id"):
            return str(folder["id"])
        value = data.get("id") or data.get("documentId")
        if value:
            return str(value)
    if isinstance(data, str) and data:
        return data
    raise RuntimeError("write response did not identify the created object; reconcile before retrying")


def perform_step(api: WorkspaceAPI, step: dict[str, Any], results: dict[str, dict[str, Any]],
                 checkpoint: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    op = step["op"]
    if op.endswith("create"):
        folder_id = resolve(step["folder_id"], results)
        listing, parent_path = checked_destination(api, step, folder_id, results)
        kind = "folder" if op == "folder-create" else "document"
        key = "folders" if kind == "folder" else "documents"
        name = step["name"] if kind == "folder" else step["title"]
        matches = [x for x in listing[key] if x["name"] == name]
        expected = step["existing"]
        if expected:
            if len(matches) != 1 or item_state(matches[0]) != expected:
                raise RuntimeError("existing folder changed after preview; prepare a new plan")
            return {"id": matches[0]["id"], "folder_id": folder_id, "reused": True,
                    "folder_path": parent_path + [folder_identity(matches[0])], "verified_at": observed_at()}
        if matches:
            raise RuntimeError("same-name target appeared after preview; no write performed")
        uploaded: list[dict[str, Any]] = []
        definition = step.get("definition", {})
        if kind == "folder":
            data = api.request("/v3/api/list/create_folder", {"name": name, "folderId": folder_id})
        else:
            definition, uploaded = materialize_images(step["definition"], step.get("assets", []), api.upload_image,
                                                       lambda images: checkpoint({"uploaded_images": images}))
            if uploaded:
                current, _ = checked_destination(api, step, folder_id, results)
                if any(item["name"] == name for item in current["documents"]):
                    raise RuntimeError("same-name target appeared during image upload; stopped before document creation")
            data = api.request("/v3/api/list/import_doc", {"name": name, "folderId": "0",
                               "define": json.dumps(definition, ensure_ascii=False), "itemCount": 0})
        result = {"id": created_id(data), "folder_id": folder_id if kind == "folder" else "0",
                  "target_folder_id": folder_id, "reused": False}
        if kind == "document":
            result.update(uploaded_images=uploaded, warnings=step.get("warnings", []))
        checkpoint(result)  # durable ID before any follow-up move or read-back
        if kind == "document":
            api.verify_document(result["id"], definition)
            if folder_id != "0":
                checked_destination(api, step, folder_id, results)
                api.request("/v3/api/list/custom/drag", {"dst": None, "src": [{"id": result["id"], "type": "doc"}], "folderId": folder_id})
                result["folder_id"] = folder_id
                checkpoint(result)
        item = api.find_item(folder_id, kind, result["id"])
        if item["name"] != name:
            raise RuntimeError("created name does not match the approved plan")
        path_result = {"folder_path": parent_path + [folder_identity(item)]} if kind == "folder" else {}
        return {**result, **path_result, "item": item, "verified_at": observed_at()}

    kind = kind_for_op(op)
    item_id = resolve(step["id"], results)
    source = resolve(step["from_folder_id"], results)
    target = resolve(step.get("to_folder_id", step["from_folder_id"]), results)
    item = api.find_item(source, kind, item_id)
    if not matches_source(api, step, item, results):
        raise RuntimeError("source changed after preview; no write performed; prepare a new plan")
    listing, parent_path = checked_destination(api, step, target, results, item_id if op == "folder-move" else None)
    if op.endswith("rename"):
        name = step["name"]
        check_rename_collision(listing, kind, item_id, name)
        result = {"id": item_id, "folder_id": source, "previous_name": item["name"], "name": name}
        if item["name"] != name:
            api.rename_item(kind, item_id, name)
        checkpoint(result)
        actual = api.find_item(source, kind, item_id)
        if actual["name"] != name:
            raise RuntimeError("renamed object's name did not match the approved plan")
        path_result = {"folder_path": parent_path + [folder_identity(actual)]} if kind == "folder" else {}
        return {**result, **path_result, "item": actual, "verified_at": observed_at()}
    if source != target:
        api.request("/v3/api/list/custom/drag", {"dst": None, "src": [{"id": item_id, "type": "doc" if kind == "document" else "folder"}], "folderId": target})
    result = {"id": item_id, "folder_id": target, "from_folder_id": source}
    checkpoint(result)
    actual = api.find_item(target, kind, item_id)
    if actual["name"] != item["name"]:
        raise RuntimeError("moved object name changed unexpectedly")
    if source != target:
        key = "documents" if kind == "document" else "folders"
        if any(x["id"] == item_id for x in api.list_folder(source)[key]):
            raise RuntimeError("moved object still appears in source folder")
    path_result = {"folder_path": parent_path + [folder_identity(actual)]} if kind == "folder" else {}
    return {**result, **path_result, "item": actual, "verified_at": observed_at()}


def apply_plan(api: WorkspaceAPI, plan: dict[str, Any], journal_path: Path) -> dict[str, Any]:
    if plan.get("format") != FORMAT or plan.get("account_id") != api.user["user_id"]:
        raise ValueError("plan format or account mismatch")
    if not plan.get("steps"):
        raise ValueError("plan has no steps")
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    lock = journal_path.with_name(journal_path.name + ".lock")
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(f"plan is locked; inspect the owning process before removing {lock}") from exc
    os.close(fd)
    try:
        if journal_path.exists():
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
            if journal.get("plan") != plan:
                raise ValueError("plan changed since execution; do not reuse this journal")
        else:
            journal = {"plan": plan, "steps": {}, "status": "in_progress"}
        results: dict[str, dict[str, Any]] = {}
        for step in plan["steps"]:
            name = step["step"]
            previous = journal["steps"].get(name, {})
            if previous.get("status") == "completed":
                results[name] = previous["result"]
                continue
            if previous.get("status") in {"started", "needs_reconciliation"}:
                journal["status"] = "needs_reconciliation"
                journal["error"] = f"step {name} has an uncertain result; inspect its recorded ID and cloud state before retrying"
                break
            entry: dict[str, Any] = {"status": "started", "started_at": observed_at()}
            journal["steps"][name] = entry
            private_json(journal_path, journal)

            def checkpoint(result: dict[str, Any], current_entry: dict[str, Any] = entry) -> None:
                current_entry["result"] = result
                private_json(journal_path, journal)

            try:
                result = perform_step(api, step, results, checkpoint)
            except (RuntimeError, ValueError, OSError) as exc:
                entry.update(status="needs_reconciliation", error=str(exc))
                journal.update(status="needs_reconciliation", error=f"step {name}: {exc}")
                private_json(journal_path, journal)
                break
            entry.update(status="completed", result=result)
            results[name] = result
            private_json(journal_path, journal)
        else:
            journal["status"] = "completed"
        private_json(journal_path, journal)
        return {"plan_id": plan["plan_id"], "status": journal["status"], "dry_run": False,
                "steps": journal["steps"], "pending": [x["step"] for x in plan["steps"] if x["step"] not in journal["steps"]],
                "error": journal.get("error"), "journal": str(journal_path)}
    finally:
        lock.unlink(missing_ok=True)
