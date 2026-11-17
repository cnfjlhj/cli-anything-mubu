"""Local Markdown image planning and explicit-execution resource uploads."""
from __future__ import annotations

import base64
import copy
import io
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageSequence


def inline_image_size(reference: str) -> tuple[int, int]:
    header, separator, payload = reference.partition(",")
    if not separator or not header.lower().startswith("data:image/") or not header.lower().endswith(";base64"):
        raise ValueError("embedded image must be an image/base64 data URI")
    data = base64.b64decode("".join(payload.split()), validate=True)
    with Image.open(io.BytesIO(data)) as image:
        size = image.size
        image.verify()
    return size


def image_path(reference: str, source_dir: Path | None) -> Path:
    parts = urlsplit(reference)
    if parts.scheme == "file":
        if parts.netloc not in {"", "localhost"}:
            raise ValueError("network file URLs need an explicitly accessible local path")
        local = unquote(parts.path)
        if re.match(r"^/[A-Za-z]:[/\\]", local):
            local = "/mnt/" + local[1].lower() + "/" + local[4:].replace("\\", "/")
        path = Path(local)
    elif len(parts.scheme) == 1 and len(reference) > 2 and reference[1] == ":":
        path = Path("/mnt/" + parts.scheme.lower() + "/" + reference[2:].lstrip("/\\").replace("\\", "/"))
    elif parts.scheme:
        raise ValueError("image source is neither a web URL nor a local path")
    else:
        path = Path(unquote(parts.path))
    if not path.is_absolute():
        if source_dir is None:
            raise ValueError("relative image needs the Markdown file directory or source_dir")
        path = source_dir / path
    return path.expanduser().resolve()


def inspect_image(reference: str, source_dir: Path | None, asset_id: str) -> dict[str, Any]:
    """Read local metadata only. No network access, upload or source modification."""
    path = image_path(reference, source_dir)
    stat = path.stat()
    with Image.open(path) as image:
        width, height = image.size
        image_format = image.format
        frames = getattr(image, "n_frames", 1)
        image.verify()
    return {"id": asset_id, "path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "width": width, "height": height, "format": image_format, "frames": frames,
            "conversion": None if image_format in {"PNG", "JPEG", "GIF"} else "PNG"}


def check_asset(asset: dict[str, Any]) -> None:
    stat = Path(asset["path"]).stat()
    if stat.st_size != asset["size"] or stat.st_mtime_ns != asset["mtime_ns"]:
        raise RuntimeError(f"image changed after preview; prepare a new plan: {asset['path']}")


def image_bytes(asset: dict[str, Any]) -> bytes:
    check_asset(asset)
    with Path(asset["path"]).open("rb") as stream:
        data = stream.read()
        after = os.fstat(stream.fileno())
    if after.st_size != asset["size"] or after.st_mtime_ns != asset["mtime_ns"]:
        raise RuntimeError(f"image changed while being read: {asset['path']}")
    if not asset["conversion"]:
        return data
    with Image.open(io.BytesIO(data)) as image:
        frames = []
        durations = []
        for frame in ImageSequence.Iterator(image):
            frames.append(frame.convert("RGBA"))
            durations.append(frame.info.get("duration", 100))
        output = io.BytesIO()
        options: dict[str, Any] = {}
        if len(frames) > 1:
            options.update(save_all=True, append_images=frames[1:], duration=durations, loop=image.info.get("loop", 0))
        frames[0].save(output, format="PNG", **options)
        return output.getvalue()


def materialize_images(definition: dict[str, Any], assets: list[dict[str, Any]],
                       upload: Callable[[bytes], str], checkpoint: Callable[[list[dict[str, Any]]], None],
                       ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Upload each local image once; preserve IDs immediately if a later step fails."""
    for asset in assets:
        check_asset(asset)
    uploaded: list[dict[str, Any]] = []
    uris: dict[str, str] = {}
    for asset in assets:
        uri = upload(image_bytes(asset))
        uploaded.append({"asset_id": asset["id"], "uri": uri, "path": asset["path"]})
        uris["mubu-cli-asset:" + asset["id"]] = uri
        checkpoint(copy.deepcopy(uploaded))
    result = copy.deepcopy(definition)

    def visit(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            for image in node.get("images", []):
                if image["uri"] in uris:
                    image["uri"] = uris[image["uri"]]
            visit(node.get("children", []))

    visit(result["nodes"])
    return result, uploaded
