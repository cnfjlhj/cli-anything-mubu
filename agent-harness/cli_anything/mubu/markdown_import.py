"""Markdown -> Mubu outline, with explicit unsupported-format errors."""
from __future__ import annotations

import html
from typing import Any, cast
from urllib.parse import urlsplit

import mistune

import mubu_probe


def inline_html(tokens: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for token in tokens:
        kind = token["type"]
        if kind == "text":
            parts.append(html.escape(token["raw"]))
        elif kind in {"softbreak", "linebreak"}:
            parts.append("<br>")
        elif kind in {"strong", "emphasis", "codespan"}:
            tag = {"strong": "b", "emphasis": "i", "codespan": "code"}[kind]
            body = html.escape(token["raw"]) if kind == "codespan" else inline_html(token["children"])
            parts.append(f"<{tag}>{body}</{tag}>")
        elif kind == "link":
            url = token["attrs"]["url"]
            if urlsplit(url).scheme.lower() not in {"http", "https", "mailto"}:
                raise ValueError("Markdown links require an absolute http(s) or mailto URL")
            parts.append(f'<a href="{html.escape(url, quote=True)}">{inline_html(token["children"])}</a>')
        else:
            raise ValueError(f"unsupported Markdown inline format: {kind}")
    return "".join(parts)


def make_node(text: str) -> dict[str, Any]:
    return {"id": mubu_probe.generate_node_id(), "text": f"<span>{text}</span>", "children": []}


def block_nodes(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    headings: list[tuple[int, dict[str, Any]]] = []
    for block in blocks:
        kind = block["type"]
        if kind == "blank_line":
            continue
        target = headings[-1][1]["children"] if headings else nodes
        if kind == "heading":
            level = block["attrs"]["level"]
            while headings and headings[-1][0] >= level:
                headings.pop()
            target = headings[-1][1]["children"] if headings else nodes
            node = make_node(inline_html(block["children"]))
            target.append(node)
            headings.append((level, node))
        elif kind in {"paragraph", "block_text"}:
            target.append(make_node(inline_html(block["children"])))
        elif kind == "list":
            for item in block["children"]:
                children = list(item["children"])
                if children and children[0]["type"] in {"block_text", "paragraph"}:
                    node = make_node(inline_html(children.pop(0)["children"]))
                else:
                    node = make_node("")
                node["children"] = block_nodes(children)
                target.append(node)
        elif kind == "block_code":
            target.append(make_node(html.escape(block["raw"].rstrip("\n")).replace("\n", "<br>")))
        else:
            raise ValueError(f"unsupported Markdown block format: {kind}")
    return nodes


def markdown_definition(markdown: str) -> dict[str, Any]:
    """Support headings, paragraphs, lists, emphasis, links and fenced code.

    Images, tables, HTML and blockquotes fail before any network mutation.
    Code blocks preserve text, not syntax highlighting or language metadata.
    """
    parser = mistune.create_markdown(renderer="ast", plugins=["table"])
    nodes = block_nodes(cast(list[dict[str, Any]], parser(markdown)))
    if not nodes:
        raise ValueError("Markdown document must contain at least one non-empty block")
    return {"nodes": nodes}


def outline_signature(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare semantic text, links and hierarchy without generated IDs/styles."""
    from html.parser import HTMLParser

    class TextLinks(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.text: list[str] = []
            self.links: list[str] = []

        def handle_data(self, data: str) -> None:
            self.text.append(data)

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag == "br":
                self.text.append("\n")
            if tag == "a":
                self.links.extend(value for key, value in attrs if key == "href" and value is not None)

    result = []
    for node in nodes:
        parser = TextLinks()
        parser.feed(node.get("text", ""))
        result.append({"text": "".join(parser.text), "links": parser.links,
                       "children": outline_signature(node.get("children", []))})
    return result
