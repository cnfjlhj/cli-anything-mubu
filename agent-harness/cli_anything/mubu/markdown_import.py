"""Markdown/HTML -> native Mubu outlines, tables and image references."""
from __future__ import annotations

import html
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import mistune
from bs4 import BeautifulSoup

import mubu_probe
from cli_anything.mubu.markdown_assets import inline_image_size, inspect_image
from cli_anything.mubu.markdown_html import html_blocks
from cli_anything.mubu.markdown_links import resolve_reference


class MarkdownCompiler:
    def __init__(self, source_dir: Path | None, base_url: str | None, link_map: dict[str, str] | None) -> None:
        self.source_dir = source_dir
        self.base_url = base_url
        self.link_map = link_map
        self.assets: list[dict[str, Any]] = []
        self.warnings: list[dict[str, str]] = []

    def warn(self, code: str, message: str) -> None:
        item = {"code": code, "message": message}
        if item not in self.warnings:
            self.warnings.append(item)

    def image(self, token: dict[str, Any], node: dict[str, Any]) -> str:
        reference = token.get("attrs", {}).get("url", "")
        title = token.get("attrs", {}).get("title")
        alt = "".join(part.get("raw", "") for part in token.get("children", []))
        uri = resolve_reference(reference, link_map=self.link_map)
        width = height = 0
        if reference.startswith("data:image/"):
            try:
                width, height = inline_image_size(reference)
                uri = reference
            except (OSError, ValueError) as exc:
                self.warn("unavailable-image", f"Embedded image retained as its original reference: {exc}")
                return html.escape(f"![{alt}]({reference})")
        if uri is not None and urlsplit(uri).scheme not in {"http", "https", "data"}:
            uri = None
        if uri is None:
            try:
                asset = inspect_image(reference, self.source_dir, "asset-" + str(len(self.assets) + 1))
                previous = next((item for item in self.assets if item["path"] == asset["path"]), None)
                if previous is not None:
                    asset = previous
                else:
                    self.assets.append(asset)
                width, height = asset["width"], asset["height"]
                uri = "mubu-cli-asset:" + asset["id"]
                if asset["conversion"]:
                    self.warn("image-conversion", "A local image will be converted to PNG/APNG without resizing; animation frames are retained.")
            except (OSError, ValueError) as exc:
                candidate = resolve_reference(reference, base_url=self.base_url, link_map=self.link_map) if isinstance(exc, FileNotFoundError) or self.source_dir is None else None
                if candidate is not None and urlsplit(candidate).scheme in {"http", "https"}:
                    uri = candidate
                else:
                    self.warn("unavailable-image", f"An image could not be prepared and its original reference is retained: {exc}")
                    return html.escape(f"![{alt}]({reference})")
        image = {"id": mubu_probe.generate_node_id(), "uri": uri, "ow": width, "oh": height,
                 "w": min(width, 400, width / height * 400) if width and height else 0}
        node.setdefault("images", []).append(image)
        if title:
            note = f"<span>图片标题：{html.escape(str(title))}</span>"
            node["note"] = node.get("note", "") + ("<br>" if node.get("note") else "") + note
        return html.escape(alt)

    def inline(self, tokens: list[dict[str, Any]], node: dict[str, Any]) -> str:
        parts: list[str] = []
        if any(token["type"] == "inline_html" for token in tokens):
            fragment = "".join(token["raw"] if token["type"] == "inline_html" else self.inline([token], node) for token in tokens)
            for block in html_blocks(fragment, self.warn):
                if block["type"] in {"paragraph", "block_text", "heading"}:
                    parts.append(self.inline(block["children"], node))
                elif block["type"] == "block_code":
                    parts.append(html.escape(block["raw"]))
                else:
                    node["children"].extend(self.blocks([block]))
            return "".join(parts)
        for token in tokens:
            kind = token["type"]
            if kind == "text":
                parts.append(html.escape(token["raw"]))
            elif kind in {"softbreak", "linebreak"}:
                parts.append("<br>")
            elif kind == "codespan":
                parts.append('<span class="codespan">' + html.escape(token["raw"]) + "</span>")
            elif kind in {"strong", "emphasis", "strikethrough", "underline"}:
                body = self.inline(token["children"], node)
                tag = {"strong": "b", "emphasis": "i", "strikethrough": "s", "underline": "u"}[kind]
                parts.append(f"<{tag}>{body}</{tag}>")
            elif kind == "styled_html":
                parts.append(f'<span style="{html.escape(token["attrs"]["style"], quote=True)}">{self.inline(token["children"], node)}</span>')
            elif kind == "link":
                reference = token["attrs"]["url"]
                target = resolve_reference(reference, base_url=self.base_url, link_map=self.link_map)
                body = self.inline(token["children"], node)
                if target is None:
                    self.warn("unresolved-link", "A link has no safe known target; its label and original reference are retained as text. Use base_url or link_map to resolve local references.")
                    parts.append(body + "（" + html.escape(reference) + "）")
                else:
                    title = token["attrs"].get("title")
                    attribute = f' title="{html.escape(str(title), quote=True)}"' if title else ""
                    parts.append(f'<a class="content-link" href="{html.escape(target, quote=True)}"{attribute}>{body}</a>')
            elif kind == "image":
                parts.append(self.image(token, node))
            else:
                self.warn("retained-inline", f"Inline format {kind} is retained without specialized styling.")
                parts.append(self.inline(token["children"], node) if token.get("children") else html.escape(token.get("raw", "")))
        return "".join(parts)

    def node(self, tokens: list[dict[str, Any]] | None = None, text: str = "") -> dict[str, Any]:
        node: dict[str, Any] = {"id": mubu_probe.generate_node_id(), "text": "", "children": []}
        node["text"] = "<span>" + (self.inline(tokens, node) if tokens is not None else text) + "</span>"
        return node

    def table(self, block: dict[str, Any]) -> dict[str, Any]:
        node = self.node()
        caption = block.get("attrs", {}).get("caption")
        if caption:
            caption_html = self.inline(caption, node)
            node["note"] = node.get("note", "") + ("<br>" if node.get("note") else "") + "<span>表格标题：" + caption_html + "</span>"
        header: list[dict[str, Any]] = []
        rows: list[list[dict[str, Any]]] = []
        for group in block["children"]:
            if group["type"] == "table_head":
                header = group["children"]
            elif group["type"] == "table_body":
                rows = [row["children"] for row in group["children"]]
        width = max([len(header), *(len(row) for row in rows)], default=0)

        def cells(values: list[dict[str, Any]], tag: str) -> str:
            output = []
            for index in range(width):
                token = values[index] if index < len(values) else {"children": [], "attrs": {}}
                body = self.inline(token["children"], node)
                align = token.get("attrs", {}).get("align")
                style = f' style="text-align:{align}"' if align in {"left", "center", "right"} else ""
                output.append(f'<{tag}{style}><span class="edit-area">{body}</span></{tag}>')
            return "".join(output)

        head = "<thead><tr>" + cells(header, "th") + "</tr></thead>"
        body = "<tbody>" + "".join("<tr>" + cells(row, "td") + "</tr>" for row in rows) + "</tbody>"
        node["text"] = '<div class="table-container"><table class="auto-table" border="1" cellspacing="0">' + head + body + "</table></div>"
        if node.get("images"):
            self.warn("table-images", "Images inside table cells are retained as native images on the table node; cell labels preserve their association.")
        source = block.get("attrs", {}).get("source_html")
        if source:
            node["note"] = node.get("note", "") + ("<br>" if node.get("note") else "") + '<span class="codespan">' + html.escape(source) + "</span>"
        return node

    def blocks(self, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
                node = self.node(block["children"])
                node["heading"] = min(level, 3)
                target.append(node)
                headings.append((level, node))
            elif kind in {"paragraph", "block_text"}:
                target.append(self.node(block["children"]))
            elif kind == "list":
                start = block.get("attrs", {}).get("start")
                start = 1 if start is None else start
                ordered = block.get("attrs", {}).get("ordered", False)
                for index, item in enumerate(block["children"]):
                    children = list(item["children"])
                    tokens = children.pop(0)["children"] if children and children[0]["type"] in {"block_text", "paragraph"} else []
                    if ordered:
                        tokens = [{"type": "text", "raw": f"{start + index}. "}, *tokens]
                    node = self.node(tokens)
                    if item["type"] == "task_list_item":
                        node["taskStatus"] = 2 if item.get("attrs", {}).get("checked") else 1
                    node["children"].extend(self.blocks(children))
                    target.append(node)
            elif kind == "block_quote":
                node = self.node(text="引用")
                node["children"] = self.blocks(block["children"])
                target.append(node)
            elif kind == "table":
                target.append(self.table(block))
            elif kind == "block_html":
                target.extend(self.blocks(html_blocks(block["raw"], self.warn)))
            elif kind == "block_code":
                node = self.node(text='<span class="codespan">' + html.escape(block["raw"].rstrip("\n")).replace("\n", "<br>") + "</span>")
                if block.get("attrs", {}).get("info"):
                    node["note"] = "<span>代码语言：" + html.escape(block["attrs"]["info"]) + "</span>"
                target.append(node)
            elif kind == "thematic_break":
                target.append(self.node(text="────────"))
            else:
                self.warn("retained-block", f"Block format {kind} is retained without specialized layout.")
                target.extend(self.blocks(block["children"])) if block.get("children") else target.append(self.node(text=html.escape(block.get("raw", ""))))
        return nodes


def compile_markdown(markdown: str, *, source_dir: Path | None = None, base_url: str | None = None,
                     link_map: dict[str, str] | None = None) -> dict[str, Any]:
    compiler = MarkdownCompiler(source_dir, base_url, link_map)
    parser = mistune.create_markdown(renderer="ast", plugins=["table", "strikethrough", "task_lists", "url"])
    nodes = compiler.blocks(cast(list[dict[str, Any]], parser(markdown)))
    if not nodes:
        raise ValueError("Markdown document must contain at least one non-empty block")
    return {"definition": {"nodes": nodes}, "assets": compiler.assets, "warnings": compiler.warnings}


def markdown_definition(markdown: str, **context: Any) -> dict[str, Any]:
    return compile_markdown(markdown, **context)["definition"]


def outline_signature(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare text, links, native tables/images, notes and hierarchy, not IDs."""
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

    def cell_text(cell: Any) -> str:
        parser = TextLinks()
        parser.feed(str(cell))
        return "".join(parser.text).strip("\n")

    result = []
    for node in nodes:
        parser = TextLinks()
        source = node.get("text", "")
        parser.feed(source)
        signature: dict[str, Any] = {"text": "".join(parser.text), "links": parser.links,
                                     "children": outline_signature(node.get("children", []))}
        soup = BeautifulSoup(source, "html.parser")
        tables = [[[cell_text(cell) for cell in row.find_all(["th", "td"], recursive=False)]
                   for row in table.find_all("tr")] for table in soup.find_all("table")]
        if tables:
            signature["tables"] = tables
        if node.get("images"):
            signature["images"] = [{key: image.get(key, 0) for key in ("uri", "ow", "oh", "w")} for image in node["images"]]
        if node.get("note"):
            note = TextLinks()
            note.feed(node["note"])
            signature["note"] = {"text": "".join(note.text), "links": note.links}
        for key in ("heading", "taskStatus"):
            if node.get(key):
                signature[key] = node[key]
        result.append(signature)
    return result
