"""Independent desktop-session API, isolated from MCP and local snapshots."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any

import mubu_probe as probe
from cli_anything.mubu.markdown_import import outline_signature


def observed_at() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def item_summary(item: dict[str, Any], kind: str) -> dict[str, Any]:
    return {"id": str(item["id"]), "name": item.get("name", ""),
            "folder_id": str(item.get("folderId") or "0"), "kind": kind,
            "updated_at": item.get("updateTime"), "encrypted": bool(item.get("encrypted")),
            "version": item.get("metaVersion", item.get("version"))}


class WorkspaceAPI:
    def __init__(self, user: dict[str, Any] | None = None, api_host: str | None = None) -> None:
        resolved_user = user if user is not None else probe.get_active_user(probe.DEFAULT_STORAGE_ROOT)
        if not resolved_user:
            raise RuntimeError("No desktop-session auth found; run mubu-cli doctor --json")
        self.user: dict[str, Any] = resolved_user
        self.api_host = api_host or probe.DEFAULT_API_HOST
        if not self.api_host.startswith("https://"):
            raise ValueError("Mubu API requires HTTPS; auth is never sent over plain HTTP")

    def request(self, endpoint: str, data: dict[str, Any]) -> Any:
        result = probe.post_json(self.api_host + endpoint, data, probe.build_api_headers(self.user))
        if result.get("code") != 0:
            # Do not include arbitrary responses: they may contain private data.
            raise RuntimeError(f"Mubu {endpoint} failed (code={result.get('code')})")
        return result.get("data")

    def list_folder(self, folder_id: str = "0") -> dict[str, Any]:
        data = self.request("/v3/api/list/get", {"folderId": folder_id})
        if not isinstance(data, dict):
            raise RuntimeError("Folder listing returned no object")
        return {"folder_id": folder_id, "source": "cloud", "observed_at": observed_at(),
                "documents": [item_summary(x, "document") for x in data.get("documents", []) if not x.get("deleted")],
                "folders": [item_summary(x, "folder") for x in data.get("folders", []) if not x.get("deleted")],
                "ancestors": data.get("dir", [])}

    def account(self) -> dict[str, Any]:
        data = self.request("/v3/api/user/info", {"enhance": True})
        if not isinstance(data, dict):
            raise RuntimeError("Account read returned no object")
        user = data.get("user", data)
        return {"source": "cloud", "observed_at": observed_at(), "user": {
            key: user.get(key) for key in ("id", "name", "level", "vipEndDate", "proVipEndDate", "maxVipEndDate") if key in user}}

    def read_document(self, doc_id: str) -> dict[str, Any]:
        data = self.request("/v3/api/document/get", {"docId": doc_id})
        if not isinstance(data, dict):
            raise RuntimeError("Document read returned no object")
        definition = data.get("definition")
        if isinstance(definition, str):
            definition = json.loads(definition)
        if not isinstance(definition, dict) or not isinstance(definition.get("nodes"), list):
            raise RuntimeError("Document definition is unavailable (possibly encrypted)")
        directory = data.get("directory")
        ancestors = None
        if isinstance(directory, list) and all(
            isinstance(folder, dict) and isinstance(folder.get("id"), str) and isinstance(folder.get("name"), str)
            for folder in directory
        ):
            ancestors = [{"id": folder["id"], "name": folder["name"]} for folder in directory if folder["id"] != "0"]
        folder_id = (ancestors[-1]["id"] if ancestors else "0") if ancestors is not None else None
        return {"id": doc_id, "source": "cloud", "observed_at": observed_at(),
                "version": data.get("baseVersion"), "definition": definition,
                "document": {"id": doc_id, "name": data["name"] if isinstance(data.get("name"), str) else None,
                             "folder_id": folder_id},
                "ancestors": ancestors, "role": data["role"] if type(data.get("role")) is int else None}

    def search(self, keywords: str, folder_id: str = "0", *, doc_id: str | None = None,
               sort: str = "time") -> dict[str, Any]:
        if not keywords.strip():
            raise ValueError("search keywords must not be empty")
        if sort not in {"time", "name"}:
            raise ValueError("search sort must be time or name")
        if doc_id is not None:
            data = self.request("/v3/api/list/search", {"keywords": keywords, "docId": doc_id})
            if not isinstance(data, dict):
                raise RuntimeError("Context search returned no object")
            documents = []
            for item in data.get("documents", []):
                if str(item["id"]) != doc_id or item.get("deleted"):
                    continue
                paths = item.get("paths") or []
                summary = item_summary(item, "document")
                if paths:
                    summary["folder_id"] = str(paths[-1]["id"])
                summary["match_count"] = item.get("total")
                # Return IDs, not the server's HTML snippets in search output.
                summary["matched_node_ids"] = [node["id"] for node in item.get("nodes") or [] if node.get("id")]
                documents.append(summary)
            return {"source": "cloud", "observed_at": observed_at(), "sort": sort,
                    "context_doc_id": doc_id, "documents": documents, "folders": []}
        data = self.request("/v3/api/list/get", {"keywords": keywords, "folderId": folder_id})
        if not isinstance(data, dict):
            raise RuntimeError("Search returned no object")

        def matches(key: str, kind: str) -> list[dict[str, Any]]:
            items = [item_summary(item, kind) for item in data.get(key, []) if not item.get("deleted")]
            if sort == "name":
                items.sort(key=lambda item: (str(item["name"]).casefold(), item["id"]))
            else:
                items.sort(key=lambda item: -(item["updated_at"] if isinstance(item["updated_at"], (int, float)) else -1))
            return items

        return {"source": "cloud", "observed_at": observed_at(), "sort": sort,
                "context_folder_id": folder_id, "context_doc_id": doc_id,
                "documents": matches("documents", "document"), "folders": matches("folders", "folder")}

    def find_item(self, folder_id: str, kind: str, item_id: str) -> dict[str, Any]:
        key = "documents" if kind == "document" else "folders"
        found = [x for x in self.list_folder(folder_id)[key] if x["id"] == item_id]
        if len(found) != 1:
            raise RuntimeError(f"{kind} {item_id} is not uniquely present in folder {folder_id}")
        if found[0]["encrypted"]:
            raise RuntimeError("Encrypted targets are not supported")
        return found[0]

    def rename_item(self, kind: str, item_id: str, name: str) -> None:
        if kind == "document":
            request = probe.build_rename_doc_request(item_id, name)
            self.request(request["pathname"], request["data"])
        else:
            # The folder endpoint wants its own ID in both fields, not the parent's ID.
            self.request("/v3/api/list/rename_folder", {"id": item_id, "folderId": item_id, "name": name})

    def upload_image(self, data: bytes) -> str:
        response = self.request("/v3/api/document/upload_img_base64", {"data": base64.b64encode(data).decode("ascii")})
        if not isinstance(response, dict) or not isinstance(response.get("fileId"), str) or not response["fileId"]:
            raise RuntimeError("image upload returned no fileId; reconcile before retrying")
        return response["fileId"]

    def verify_document(self, doc_id: str, definition: dict[str, Any]) -> None:
        actual = self.read_document(doc_id)["definition"]
        if outline_signature(actual["nodes"]) != outline_signature(definition["nodes"]):
            raise RuntimeError(f"Created document {doc_id} failed outline/link verification; do not recreate it blindly")
