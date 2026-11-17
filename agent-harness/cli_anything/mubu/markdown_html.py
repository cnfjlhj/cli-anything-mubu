"""Translate inert HTML fragments into the same outline AST as Markdown."""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from bs4 import BeautifulSoup
from bs4.element import Comment, NavigableString, Tag

BLOCKS = {"p", "div", "section", "article", "header", "footer", "blockquote", "ul", "ol", "pre", "table", "hr", "details", *{f"h{i}" for i in range(1, 7)}}
ACTIVE = {"script", "style", "iframe", "object", "embed", "form", "input", "button", "link", "meta"}


def html_blocks(source: str, warn: Callable[[str, str], None]) -> list[dict[str, Any]]:
    soup = BeautifulSoup(source, "html.parser")

    def text(value: str) -> dict[str, Any]:
        return {"type": "text", "raw": value}

    def contents(element: Tag) -> list[dict[str, Any]]:
        tokens: list[dict[str, Any]] = []
        for child in element.children:
            block = isinstance(child, Tag) and child.name.lower() in BLOCKS
            if block and tokens and tokens[-1]["type"] != "linebreak":
                tokens.append({"type": "linebreak"})
            tokens.extend(inline(child))
            if block and tokens and tokens[-1]["type"] != "linebreak":
                tokens.append({"type": "linebreak"})
        while tokens and tokens[0]["type"] == "linebreak":
            tokens.pop(0)
        while tokens and tokens[-1]["type"] == "linebreak":
            tokens.pop()
        return tokens

    def inline(element: Any) -> list[dict[str, Any]]:
        if isinstance(element, Comment):
            return []
        if isinstance(element, NavigableString):
            return [text(str(element))]
        if not isinstance(element, Tag):
            return []
        name = element.name.lower()
        if name in ACTIVE:
            warn("active-html", "Executable HTML was retained as inert code, not executed.")
            return [{"type": "codespan", "raw": str(element)}]
        if name == "br":
            return [{"type": "linebreak"}]
        children = contents(element)
        if name == "img":
            return [{"type": "image", "attrs": {"url": str(element.get("src", "")), "title": element.get("title")},
                     "children": [text(str(element.get("alt", "")))]}]
        if name == "a":
            return [{"type": "link", "attrs": {"url": str(element.get("href", "")), "title": element.get("title")}, "children": children}]
        if name == "code" or (name == "span" and "codespan" in (element.get("class") or ())):
            return [{"type": "codespan", "raw": element.get_text()}]
        wrappers = {"b": "strong", "strong": "strong", "i": "emphasis", "em": "emphasis",
                    "s": "strikethrough", "del": "strikethrough", "u": "underline"}
        if name in wrappers:
            return [{"type": wrappers[name], "children": children}]
        if name == "span":
            style = str(element.get("style", ""))
            kept = []
            for declaration in style.split(";"):
                key, separator, value = declaration.partition(":")
                key, value = key.strip().lower(), value.strip()
                if not separator:
                    continue
                if key in {"color", "background-color"} and re.fullmatch(r"[a-zA-Z0-9#(),.%\s-]+", value):
                    kept.append(f"{key}:{value}")
                elif key == "font-weight" and value in {"bold", "600", "700", "800", "900"}:
                    children = [{"type": "strong", "children": children}]
                elif key == "font-style" and value == "italic":
                    children = [{"type": "emphasis", "children": children}]
                elif key == "text-decoration" and value in {"underline", "line-through"}:
                    children = [{"type": "underline" if value == "underline" else "strikethrough", "children": children}]
                else:
                    warn("html-style", f"HTML style is not applied: {key}; visible content is retained.")
            if kept:
                return [{"type": "styled_html", "attrs": {"style": ";".join(kept)}, "children": children}]
        return children

    def table(element: Tag) -> dict[str, Any]:
        rows = []
        header = []
        for row in element.find_all("tr"):
            cells = row.find_all(["td", "th"], recursive=False)
            values = [{"type": "table_cell", "children": contents(cell),
                       "attrs": {"align": cell.get("align")}} for cell in cells]
            if any(cell.get("rowspan") or cell.get("colspan") for cell in cells):
                warn("merged-table-cells", "Merged HTML cells retain their source markup in the table note; the native grid uses individual cells.")
            if not rows and not header and any(cell.name == "th" for cell in cells):
                header = values
            elif values:
                rows.append({"type": "table_row", "children": values})
        if not header:
            width = max((len(row["children"]) for row in rows), default=0)
            header = [{"type": "table_cell", "children": [], "attrs": {}} for _ in range(width)]
        attrs: dict[str, Any] = {}
        caption = element.find("caption", recursive=False)
        if caption is not None:
            attrs["caption"] = contents(caption)
        if element.select_one("[colspan], [rowspan]") is not None:
            attrs["source_html"] = str(element)
        return {"type": "table", "children": [{"type": "table_head", "children": header},
                                                 {"type": "table_body", "children": rows}], "attrs": attrs}

    def blocks(elements: Any) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []

        def flush() -> None:
            if pending:
                if any(token.get("raw", "").strip() or token["type"] != "text" for token in pending):
                    result.append({"type": "paragraph", "children": list(pending)})
                pending.clear()

        for element in elements:
            if isinstance(element, Comment):
                continue
            if isinstance(element, Tag) and element.name.lower() not in BLOCKS | ACTIVE and element.find(list(BLOCKS), recursive=False):
                flush()
                result.extend(blocks(element.children))
                continue
            if not isinstance(element, Tag) or element.name.lower() not in BLOCKS | ACTIVE:
                pending.extend(inline(element))
                continue
            flush()
            name = element.name.lower()
            if name in ACTIVE:
                warn("active-html", "Executable HTML was retained as inert code, not executed.")
                result.append({"type": "block_code", "raw": str(element)})
            elif name in {f"h{i}" for i in range(1, 7)}:
                result.append({"type": "heading", "attrs": {"level": int(name[1])}, "children": inline(element)})
            elif name == "details":
                summary = element.find("summary", recursive=False)
                title = contents(summary) if summary is not None else [text("详细内容")]
                children = [child for child in element.children if child is not summary]
                result.append({"type": "list", "attrs": {"ordered": False},
                               "children": [{"type": "list_item", "children": [
                                   {"type": "paragraph", "children": title}, *blocks(children)]}]})
            elif name == "blockquote":
                result.append({"type": "block_quote", "children": blocks(element.children)})
            elif name in {"ul", "ol"}:
                start = str(element.get("start") or "1")
                start_number = int(start) if re.fullmatch(r"[+-]?\d+", start) else 1
                result.append({"type": "list", "attrs": {"ordered": name == "ol", "start": start_number},
                               "children": [{"type": "list_item", "children": blocks(item.children)}
                                            for item in element.find_all("li", recursive=False)]})
            elif name == "pre":
                result.append({"type": "block_code", "raw": element.get_text()})
            elif name == "table":
                result.append(table(element))
            elif name == "hr":
                result.append({"type": "thematic_break"})
            else:
                result.extend(blocks(element.children))
        flush()
        return result

    return blocks(soup.contents)
