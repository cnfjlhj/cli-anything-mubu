"""Scoped rich-text edits using the existing collaboration update event."""
from __future__ import annotations

from html import escape
from typing import Any

import mubu_probe as probe
from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

from cli_anything.mubu.workspace_api import WorkspaceAPI

STYLES = ("bold", "italic", "underline", "strikethrough")
Run = tuple[str, tuple[str, ...]]


def text_runs(value: Any) -> list[Run]:
    """Accept native flat text spans only; don't flatten links or richer nodes."""
    if not isinstance(value, str):
        raise ValueError("format-node supports HTML text spans, not structured rich-text segments")
    runs: list[Run] = []

    def add(text: str, styles: tuple[str, ...]) -> None:
        if not text:
            return
        if runs and runs[-1][1] == styles:
            runs[-1] = (runs[-1][0] + text, styles)
        else:
            runs.append((text, styles))

    def text_or_break(node: Any, styles: tuple[str, ...]) -> None:
        if isinstance(node, NavigableString) and not isinstance(node, Comment):
            add(str(node), styles)
        elif isinstance(node, Tag) and node.name == "br" and not node.attrs:
            add("\n", styles)
        else:
            raise ValueError("format-node will not rewrite links, tables, nested formatting or active content")

    for node in BeautifulSoup(value, "html.parser").contents:
        if isinstance(node, Tag) and node.name == "span" and set(node.attrs) <= {"class"}:
            classes = node.get("class")
            tokens = classes.split() if isinstance(classes, str) else classes or []
            styles = tuple(sorted(set(tokens)))
            for child in node.children:
                text_or_break(child, styles)
        else:
            text_or_break(node, ())
    return runs


def render_runs(runs: list[Run]) -> str:
    parts = []
    for text, styles in runs:
        attribute = f' class="{escape(" ".join(styles))}"' if styles else ""
        body = escape(text).replace("\n", "<br>")
        parts.append(f"<span{attribute}>{body}</span>")
    return "".join(parts)


def find_node(doc: dict[str, Any], node_id: str) -> tuple[dict[str, Any], tuple[Any, ...]]:
    matches = [(node, ("nodes", *path)) for path, node in probe.iter_nodes(doc["definition"]["nodes"])
               if node.get("id") == node_id]
    if len(matches) != 1:
        raise ValueError("node ID must occur exactly once in the specified document")
    return matches[0]


def format_node(api: WorkspaceAPI, doc_id: str, node_id: str, field: str, styles: tuple[str, ...], *,
                remove: bool, expected_version: int | None, execute: bool) -> dict[str, Any]:
    if execute and expected_version is None:
        raise ValueError("--execute requires --expected-version from the preview")
    doc = api.read_document(doc_id)
    version = doc.get("version")
    if type(version) is not int:
        raise RuntimeError("cloud document has no version; no node write performed")
    if expected_version is not None and expected_version != version:
        raise RuntimeError("document version changed after preview; no node write performed")
    node, path = find_node(doc, node_id)
    original = text_runs(node.get(field))
    if not original:
        raise ValueError("cannot style an empty node field")
    requested = set(styles)
    requested_html = render_runs([
        (text, tuple(sorted(set(classes) - requested if remove else set(classes) | requested)))
        for text, classes in original
    ])
    updated = text_runs(requested_html)
    context = probe.latest_doc_member_context(probe.load_change_events(doc_id=doc_id), doc_id)
    result = {"id": doc_id, "node_id": node_id, "field": field, "version": version,
              "before": node[field], "after": requested_html, "changed": original != updated,
              "execute_ready": context is not None, "dry_run": not execute}
    if not execute or original == updated:
        return result
    if not context:
        raise RuntimeError("no member context found for this document; sync it in Mubu desktop and preview again")
    request = probe.build_text_update_request(doc_id, context["member_id"], version, node, path, "", field)
    request["data"]["events"][0]["updated"][0]["updated"][field] = requested_html
    api.request(request["pathname"], request["data"])
    refreshed = api.read_document(doc_id)
    actual, actual_path = find_node(refreshed, node_id)
    if actual_path != path or text_runs(actual.get(field)) != updated:
        raise RuntimeError("format write did not verify; read the current node before retrying")
    result["verification"] = {"matches_requested_styles": True, "version_after": refreshed["version"]}
    return result
