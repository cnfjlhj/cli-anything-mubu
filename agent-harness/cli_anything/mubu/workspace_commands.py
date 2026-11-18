"""Cloud workspace commands; all mutations are previews without --execute."""
from __future__ import annotations

import json
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

import click

from cli_anything.mubu.workspace_api import WorkspaceAPI
from cli_anything.mubu.workspace_nodes import STYLES, format_node as apply_node_style
from cli_anything.mubu.workspace_plan import (
    FORMAT,
    apply_plan,
    prepare_plan,
    private_json,
)


def emit(value: Any) -> None:
    click.echo(json.dumps(value, ensure_ascii=False, indent=2))


def json_result(function: Callable) -> Callable:
    @wraps(function)
    def wrapped(*args: Any, json_output: bool = False, **kwargs: Any) -> Any:
        try:
            return function(*args, **kwargs)
        except click.exceptions.Exit:
            raise
        except (RuntimeError, ValueError, OSError, KeyError) as exc:
            emit({"ok": False, "error": str(exc)})
            raise click.exceptions.Exit(1) from exc
    return click.option("--json", "json_output", is_flag=True, help="Emit JSON (workspace commands always use JSON).")(wrapped)


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def journal_for(plan: dict[str, Any]) -> Path:
    import uuid

    from cli_anything.mubu.mubu_cli import session_state_dir
    plan_id = plan.get("plan_id", "")
    if not isinstance(plan_id, str) or uuid.UUID(plan_id).hex != plan_id:
        raise ValueError("invalid plan_id")
    return session_state_dir() / "operations" / (plan_id + ".json")


def one_step(step: dict[str, Any], execute: bool) -> None:
    api = WorkspaceAPI()
    plan = prepare_plan(api, {"steps": [{"step": "operation", **step}]})
    if not execute:
        emit(plan)
        return
    result = apply_plan(api, plan, journal_for(plan))
    emit(result)
    if result["status"] != "completed":
        raise click.exceptions.Exit(1)


@click.group()
def workspace() -> None:
    """Independent cloud reads, document/folder operations and approved batches."""


@workspace.command("list")
@click.option("--folder-id", default="0", show_default=True)
@json_result
def list_folder(folder_id: str) -> None:
    """List current cloud documents and folders, with source and observation time."""
    emit(WorkspaceAPI().list_folder(folder_id))


@workspace.command("read")
@click.argument("doc_id")
@json_result
def read_document(doc_id: str) -> None:
    """Read a current cloud document definition, not a local backup."""
    emit(WorkspaceAPI().read_document(doc_id))


@workspace.command("search")
@click.argument("keywords")
@click.option("--folder-id", help="Folder hint for the cloud backend; defaults to root.")
@click.option("--doc-id", help="Search within this cloud document. Do not combine with --folder-id.")
@click.option("--sort", type=click.Choice(["time", "name"]), default="time", show_default=True)
@json_result
def search(keywords: str, folder_id: str | None, doc_id: str | None, sort: str) -> None:
    """Search cloud metadata, or match nodes in one document with --doc-id."""
    if doc_id is not None and folder_id is not None:
        raise ValueError("choose either --doc-id or --folder-id")
    emit(WorkspaceAPI().search(keywords, folder_id or "0", doc_id=doc_id, sort=sort))


@workspace.command("account")
@json_result
def account() -> None:
    """Read allowlisted account fields; never return a token, phone or email."""
    emit(WorkspaceAPI().account())


@workspace.command("create-document")
@click.option("--title", required=True)
@click.option("--markdown-file", type=click.Path(exists=True, dir_okay=False, path_type=Path), required=True)
@click.option("--base-url", help="Web base URL for resolving relative links and image URLs.")
@click.option("--link-map", type=click.Path(exists=True, dir_okay=False, path_type=Path), help="JSON mapping from relative note links to known absolute URLs.")
@click.option("--folder-id", default="0", show_default=True)
@click.option("--execute", is_flag=True)
@json_result
def create_document(title: str, markdown_file: Path, folder_id: str, base_url: str | None,
                    link_map: Path | None, execute: bool) -> None:
    """Preview importing Markdown; --execute creates then verifies text/links/hierarchy."""
    step: dict[str, Any] = {"op": "document-create", "title": title, "markdown": markdown_file.read_text(encoding="utf-8"),
            "folder_id": folder_id, "source_dir": str(markdown_file.resolve().parent)}
    if base_url:
        step["base_url"] = base_url
    if link_map:
        step["link_map"] = read_json(link_map)
    one_step(step, execute)


@workspace.command("create-folder")
@click.option("--name", required=True)
@click.option("--folder-id", default="0", show_default=True, help="Parent folder ID.")
@click.option("--reuse", is_flag=True, help="Explicitly reuse one existing same-name folder.")
@click.option("--execute", is_flag=True)
@json_result
def create_folder(name: str, folder_id: str, reuse: bool, execute: bool) -> None:
    """Preview creating a folder; duplicate names fail unless --reuse is explicit."""
    one_step({"op": "folder-create", "name": name, "folder_id": folder_id, "reuse": reuse}, execute)


def move_options(function: Callable) -> Callable:
    function = click.option("--execute", is_flag=True)(function)
    function = click.option("--to-folder-id", required=True)(function)
    function = click.option("--from-folder-id", required=True)(function)
    return click.argument("item_id")(function)


@workspace.command("move-document")
@move_options
@json_result
def move_document(item_id: str, from_folder_id: str, to_folder_id: str, execute: bool) -> None:
    """Preview moving one document by identity; requires its expected source folder."""
    one_step({"op": "document-move", "id": item_id, "from_folder_id": from_folder_id,
              "to_folder_id": to_folder_id}, execute)


@workspace.command("move-folder")
@move_options
@json_result
def move_folder(item_id: str, from_folder_id: str, to_folder_id: str, execute: bool) -> None:
    """Preview moving a folder; moving into itself/descendants is rejected."""
    one_step({"op": "folder-move", "id": item_id, "from_folder_id": from_folder_id,
              "to_folder_id": to_folder_id}, execute)


def rename_options(function: Callable) -> Callable:
    function = click.option("--execute", is_flag=True)(function)
    function = click.option("--from-folder-id", required=True, help="Current direct parent folder ID.")(function)
    function = click.option("--name", required=True)(function)
    return click.argument("item_id")(function)


@workspace.command("rename-document")
@rename_options
@json_result
def rename_document(item_id: str, name: str, from_folder_id: str, execute: bool) -> None:
    """Preview renaming a document in its current folder; retain its ID."""
    one_step({"op": "document-rename", "id": item_id, "name": name, "from_folder_id": from_folder_id}, execute)


@workspace.command("rename-folder")
@rename_options
@json_result
def rename_folder(item_id: str, name: str, from_folder_id: str, execute: bool) -> None:
    """Preview renaming a folder in place; retain its ID and contents."""
    one_step({"op": "folder-rename", "id": item_id, "name": name, "from_folder_id": from_folder_id}, execute)


@workspace.command("format-node")
@click.argument("doc_id")
@click.option("--node-id", required=True)
@click.option("--field", type=click.Choice(["text", "note"]), default="text", show_default=True)
@click.option("--style", type=click.Choice(STYLES), multiple=True, required=True)
@click.option("--remove", is_flag=True, help="Remove the specified styles instead of adding them.")
@click.option("--expected-version", type=int, help="Use the document version returned by the preview.")
@click.option("--execute", is_flag=True)
@json_result
def format_node(doc_id: str, node_id: str, field: str, style: tuple[str, ...], remove: bool,
                expected_version: int | None, execute: bool) -> None:
    """Preview styling a whole node field without changing its text."""
    emit(apply_node_style(WorkspaceAPI(), doc_id, node_id, field, style,
                          remove=remove, expected_version=expected_version, execute=execute))


@workspace.command("plan")
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--out", type=click.Path(dir_okay=False, path_type=Path), help="Save the frozen preview as private JSON.")
@json_result
def plan_batch(spec_file: Path, out: Path | None) -> None:
    """Freeze a batch spec with current source snapshots. Makes no cloud changes."""
    if out and out.exists():
        raise ValueError("output already exists; choose a new plan path")
    plan = prepare_plan(WorkspaceAPI(), read_json(spec_file), source_dir=spec_file.resolve().parent)
    if out:
        private_json(out, plan)
    emit(plan)


@workspace.command("apply")
@click.argument("plan_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--execute", is_flag=True, help="Apply the exact frozen plan after batch approval.")
@json_result
def apply_batch(plan_file: Path, execute: bool) -> None:
    """Display a frozen plan, or execute it with a durable private progress journal."""
    plan = read_json(plan_file)
    if plan.get("format") != FORMAT:
        raise ValueError("not a frozen workspace plan; first run workspace plan")
    if not execute:
        emit(plan)
        return
    result = apply_plan(WorkspaceAPI(), plan, journal_for(plan))
    emit(result)
    if result["status"] != "completed":
        raise click.exceptions.Exit(1)


@workspace.command("status")
@click.argument("plan_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@json_result
def batch_status(plan_file: Path) -> None:
    """Read local batch progress without network access or note bodies."""
    path = journal_for(read_json(plan_file))
    if not path.exists():
        emit({"status": "not_started", "journal": str(path)})
        return
    journal = read_json(path)
    emit({"status": journal["status"], "steps": journal["steps"], "error": journal.get("error"), "journal": str(path)})
