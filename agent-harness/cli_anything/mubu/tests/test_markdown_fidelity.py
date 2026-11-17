from __future__ import annotations

import base64
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bs4 import BeautifulSoup
from click.testing import CliRunner
from PIL import Image

from cli_anything.mubu.markdown_assets import image_bytes, image_path, materialize_images
from cli_anything.mubu.markdown_import import compile_markdown, markdown_definition, outline_signature
from cli_anything.mubu.markdown_links import resolve_reference, safe_link
from cli_anything.mubu.mubu_cli import cli
from cli_anything.mubu.workspace_plan import apply_plan, prepare_plan
from test_workspace_operations import FakeAPI, spec


def png_bytes(color="red", size=(32, 16)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


class MarkdownLinkTests(unittest.TestCase):
    def test_web_relative_link_uses_explicit_base(self):
        self.assertEqual(resolve_reference("../guide?q=1#section", base_url="https://example.com/notes/topic/"),
                         "https://example.com/notes/guide?q=1#section")

    def test_local_note_link_uses_known_mubu_mapping(self):
        self.assertEqual(resolve_reference("./已有笔记.md", link_map={"已有笔记.md": "https://mubu.com/docEXAMPLE"}),
                         "https://mubu.com/docEXAMPLE")

    def test_encoded_unicode_relative_link_accepts_dot_prefixed_mapping(self):
        self.assertEqual(resolve_reference("./%E7%AC%94%E8%AE%B0.md#section", link_map={"./笔记.md": "https://mubu.com/docEXAMPLE"}),
                         "https://mubu.com/docEXAMPLE#section")

    def test_windows_file_image_uri_resolves_to_wsl_mount(self):
        self.assertEqual(str(image_path("file:///C:/Users/Test/My%20Image.png", None)), "/mnt/c/Users/Test/My Image.png")

    def test_unknown_relative_target_is_not_guessed_as_a_mubu_url(self):
        self.assertIsNone(resolve_reference("./another-note.md"))

    def test_scheme_relative_image_url_gets_https(self):
        self.assertEqual(resolve_reference("//example.com/image.png"), "https://example.com/image.png")

    def test_executable_and_credential_bearing_links_are_not_active(self):
        for target in ("javascript:alert(1)", "data:text/html,test", "https://user:secret@example.com", "https://example.com\n/path", "http://["):
            with self.subTest(target=target):
                self.assertFalse(safe_link(target))

    def test_unsafe_mapping_cannot_bypass_url_rules(self):
        with self.assertRaises(ValueError):
            resolve_reference("./note.md", link_map={"note.md": "javascript:alert(1)"})

    def test_invalid_web_base_is_reported_as_configuration_error(self):
        with self.assertRaises(ValueError):
            resolve_reference("./note.md", base_url="file:///private/")


class MarkdownStructureTests(unittest.TestCase):
    def test_blockquote_keeps_quote_group_and_nested_structure(self):
        nodes = markdown_definition("> Quoted text\n>\n> - Item\n>   - Child\n")["nodes"]
        signature = outline_signature(nodes)[0]
        self.assertEqual(signature["text"], "引用")
        self.assertEqual(signature["children"][0]["text"], "Quoted text")
        self.assertEqual(signature["children"][1]["children"][0]["text"], "Child")

    def test_markdown_table_is_a_native_table_not_flattened_nodes(self):
        nodes = markdown_definition("| **Name** | Source |\n|:---|---:|\n| A & B | [ref](https://example.com) |\n")["nodes"]
        self.assertEqual(len(nodes), 1)
        self.assertIn('class="table-container"', nodes[0]["text"])
        self.assertIn('class="auto-table"', nodes[0]["text"])
        signature = outline_signature(nodes)[0]
        self.assertEqual(signature["tables"], [[["Name", "Source"], ["A & B", "ref"]]])
        self.assertEqual(signature["links"], ["https://example.com"])
        self.assertIn("<b>Name</b>", nodes[0]["text"])

    def test_html_blocks_lists_and_table_keep_content(self):
        source = '<div><h2>标题</h2><p>A &amp; <b>B</b></p><ul><li>First</li><li>Second</li></ul><table><tr><th>X</th><th>Y</th></tr><tr><td>1</td><td>2</td></tr></table></div>'
        signature = outline_signature(markdown_definition(source)["nodes"])[0]
        self.assertEqual(signature["text"], "标题")
        self.assertEqual(signature["children"][0]["text"], "A & B")
        self.assertEqual(signature["children"][-1]["tables"], [[["X", "Y"], ["1", "2"]]])

    def test_html_table_caption_remains_visible_with_units(self):
        nodes = markdown_definition('<table><caption>Revenue (USD)</caption><tr><th>Amount</th></tr><tr><td>42</td></tr></table>')["nodes"]
        signature = outline_signature(nodes)[0]
        self.assertIn("Revenue (USD)", signature.get("note", {}).get("text", ""))
        self.assertEqual(signature["tables"], [[["Amount"], ["42"]]])

    def test_html_cell_paragraphs_keep_separators(self):
        nodes = markdown_definition('<table><tr><td><p>First</p><p>Second</p></td></tr></table>')["nodes"]
        self.assertEqual(outline_signature(nodes)[0]["tables"][0][1][0], "First\nSecond")

    def test_html_details_retains_summary_and_paragraph_structure(self):
        nodes = markdown_definition('<details><summary>Title</summary><p>First</p><p>Second</p></details>')["nodes"]
        signature = outline_signature(nodes)[0]
        self.assertEqual(signature["text"], "Title")
        self.assertEqual([node["text"] for node in signature["children"]], ["First", "Second"])

    def test_inline_whitespace_between_formatted_words_is_not_lost(self):
        nodes = markdown_definition('A<span> <b>B</b> </span>C')["nodes"]
        self.assertEqual(outline_signature(nodes)[0]["text"], "A B C")

    def test_inline_html_has_safe_formatting_and_link_target(self):
        nodes = markdown_definition('Text <b>bold</b> and <a href="https://example.com" onclick="bad()">link</a>.')["nodes"]
        self.assertEqual(outline_signature(nodes)[0]["links"], ["https://example.com"])
        self.assertIn("<b>bold</b>", nodes[0]["text"])
        self.assertNotIn("onclick", nodes[0]["text"])

    def test_executable_html_is_retained_as_inert_code(self):
        compiled = compile_markdown('<script>alert("x")</script>\n\n<p>Keep me</p>')
        source = "".join(node["text"] for node in compiled["definition"]["nodes"])
        self.assertIsNone(BeautifulSoup(source, "html.parser").find("script"))
        self.assertIn("alert", outline_signature(compiled["definition"]["nodes"])[0]["text"])
        self.assertTrue(any(warning["code"] == "active-html" for warning in compiled["warnings"]))

    def test_unsafe_inline_html_href_is_not_activated(self):
        compiled = compile_markdown('Before <a href="javascript:alert(1)">label</a> after')
        signature = outline_signature(compiled["definition"]["nodes"])[0]
        self.assertEqual(signature["links"], [])
        self.assertIn("label", signature["text"])
        self.assertIn("javascript:alert", signature["text"])
        self.assertTrue(compiled["warnings"])

    def test_relative_links_are_resolved_in_the_actual_compiler(self):
        nodes = markdown_definition('[web](../guide) [note](./笔记.md)', base_url="https://example.com/notes/",
                                    link_map={"笔记.md": "https://mubu.com/docEXAMPLE"})["nodes"]
        self.assertEqual(outline_signature(nodes)[0]["links"], ["https://example.com/guide", "https://mubu.com/docEXAMPLE"])

    def test_tasks_strikethrough_and_ordered_numbers_are_retained(self):
        nodes = markdown_definition('- [x] ~~Done~~\n- [ ] Next\n\n3. Three\n4. Four\n')["nodes"]
        self.assertEqual(nodes[0]["taskStatus"], 2)
        self.assertEqual(nodes[1]["taskStatus"], 1)
        self.assertIn("<s>Done</s>", nodes[0]["text"])
        self.assertEqual(outline_signature(nodes)[2]["text"], "3. Three")

    def test_external_images_are_native_references_without_preview_fetches(self):
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            compiled = compile_markdown('![Caption](https://example.com/image.png "Figure title")')
        node = compiled["definition"]["nodes"][0]
        self.assertEqual(compiled["assets"], [])
        self.assertEqual(node["images"][0]["uri"], "https://example.com/image.png")
        self.assertEqual(outline_signature([node])[0]["text"], "Caption")
        self.assertIn("Figure title", outline_signature([node])[0]["note"]["text"])

    def test_embedded_bitmap_is_preserved_as_a_native_image(self):
        data_uri = "data:image/png;base64," + base64.b64encode(png_bytes()).decode("ascii")
        compiled = compile_markdown(f"![Inline]({data_uri})")
        image = compiled["definition"]["nodes"][0]["images"][0]
        self.assertEqual(image["uri"], data_uri)
        self.assertEqual((image["ow"], image["oh"]), (32, 16))
        self.assertEqual(compiled["assets"], [])

    def test_unavailable_image_preserves_original_reference_and_warning(self):
        compiled = compile_markdown("![Missing](./not-here.png)")
        self.assertIn("./not-here.png", outline_signature(compiled["definition"]["nodes"])[0]["text"])
        self.assertEqual(compiled["assets"], [])
        self.assertTrue(compiled["warnings"])

    def test_table_image_keeps_native_resource_and_cell_label(self):
        compiled = compile_markdown('| Image |\n|---|\n| ![Diagram](https://example.com/a.png) |')
        node = compiled["definition"]["nodes"][0]
        self.assertEqual(outline_signature([node])[0]["tables"], [[["Image"], ["Diagram"]]])
        self.assertEqual(node["images"][0]["uri"], "https://example.com/a.png")
        self.assertTrue(any(item["code"] == "table-images" for item in compiled["warnings"]))

    def test_readback_signature_detects_lost_tables_images_and_notes(self):
        definition = markdown_definition('| A | B |\n|---|---|\n| 1 | 2 |\n\n![alt](https://example.com/a.png "Title")')
        expected = outline_signature(definition["nodes"])
        changed = copy.deepcopy(definition)
        changed["nodes"][0]["text"] = '<span>AB12</span>'
        self.assertNotEqual(expected, outline_signature(changed["nodes"]))
        for field in ("images", "note"):
            changed = copy.deepcopy(definition)
            del changed["nodes"][1][field]
            self.assertNotEqual(expected, outline_signature(changed["nodes"]))


class ImageAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        self.uploaded_bytes = []

    def request(self, endpoint, data):
        if endpoint == "/v3/api/document/upload_img_base64":
            self.writes.append((endpoint, copy.deepcopy(data)))
            self.uploaded_bytes.append(base64.b64decode(data["data"]))
            return {"fileId": "document_image/test-" + str(len(self.uploaded_bytes)) + ".png"}
        return super().request(endpoint, data)


class LocalImageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / "图.png"
        self.image.write_bytes(png_bytes())
        self.api = ImageAPI()
        self.receipt = self.root / "receipt.json"

    def prepare(self, markdown):
        return prepare_plan(self.api, spec("document-create", title="New", markdown=markdown,
                                           source_dir=str(self.root), folder_id="b"))

    def test_relative_local_image_is_planned_not_uploaded(self):
        plan = self.prepare("![说明](./图.png)")
        step = plan["steps"][0]
        self.assertEqual(len(step["assets"]), 1)
        self.assertEqual(step["assets"][0]["path"], str(self.image))
        self.assertEqual(step["definition"]["nodes"][0]["images"][0]["ow"], 32)
        self.assertEqual(self.api.writes, [])

    def test_local_image_takes_precedence_over_web_base_for_ordinary_links(self):
        compiled = compile_markdown("![Local](./图.png) [help](124)", source_dir=self.root, base_url="https://mubu.com/help/")
        self.assertEqual(len(compiled["assets"]), 1)
        node = compiled["definition"]["nodes"][0]
        self.assertTrue(node["images"][0]["uri"].startswith("mubu-cli-asset:"))
        self.assertEqual(outline_signature([node])[0]["links"], ["https://mubu.com/help/124"])

    def test_execute_uploads_then_imports_and_verifies_materialized_image(self):
        plan = self.prepare("![说明](./图.png)")
        original = copy.deepcopy(plan)
        result = apply_plan(self.api, plan, self.receipt)
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(plan, original)
        self.assertEqual(self.api.uploaded_bytes, [self.image.read_bytes()])
        endpoints = [entry[0] for entry in self.api.writes]
        self.assertEqual(endpoints, ["/v3/api/document/upload_img_base64", "/v3/api/list/import_doc", "/v3/api/list/custom/drag"])
        self.assertEqual(result["steps"]["one"]["result"]["uploaded_images"][0]["uri"], "document_image/test-1.png")

    def test_repeated_image_reference_uploads_once(self):
        result = apply_plan(self.api, self.prepare("![One](./图.png)\n\n![Two](./图.png)"), self.receipt)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(self.api.uploaded_bytes), 1)

    def test_changed_image_stops_before_any_cloud_write(self):
        plan = self.prepare("![说明](./图.png)")
        self.image.write_bytes(png_bytes(color="blue", size=(33, 16)))
        result = apply_plan(self.api, plan, self.receipt)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertIn("image changed", result["error"])
        self.assertEqual(self.api.writes, [])

    def test_all_source_files_are_checked_before_first_upload(self):
        second = self.root / "second.png"
        second.write_bytes(png_bytes())
        plan = self.prepare("![One](./图.png)\n\n![Two](./second.png)")
        second.unlink()
        result = apply_plan(self.api, plan, self.receipt)
        self.assertEqual(result["status"], "needs_reconciliation")
        self.assertEqual(self.api.writes, [])

    def test_partial_upload_progress_keeps_known_uri(self):
        second = self.root / "second.png"
        second.write_bytes(png_bytes(color="blue"))
        compiled = compile_markdown("![One](./图.png)\n\n![Two](./second.png)", source_dir=self.root)
        checkpoints = []
        upload = mock.Mock(side_effect=["document_image/known.png", RuntimeError("second failed")])
        with self.assertRaises(RuntimeError):
            materialize_images(compiled["definition"], compiled["assets"], upload, checkpoints.append)
        self.assertEqual(checkpoints[0][0]["uri"], "document_image/known.png")

    def test_readback_failure_and_retry_do_not_duplicate_upload(self):
        plan = self.prepare("![说明](./图.png)")
        self.api.fail_readback = True
        first = apply_plan(self.api, plan, self.receipt)
        self.assertEqual(first["status"], "needs_reconciliation")
        self.assertIn("uploaded_images", first["steps"]["one"]["result"])
        count = len(self.api.writes)
        second = apply_plan(self.api, plan, self.receipt)
        self.assertEqual(second["status"], "needs_reconciliation")
        self.assertEqual(len(self.api.writes), count)

    def test_non_image_local_file_is_not_uploaded(self):
        (self.root / "not-image.png").write_text("not image data")
        plan = self.prepare("![Label](./not-image.png)")
        self.assertEqual(plan["steps"][0]["assets"], [])
        self.assertTrue(plan["steps"][0]["warnings"])
        self.assertEqual(self.api.writes, [])

    def test_static_webp_is_converted_without_resizing(self):
        path = self.root / "picture.webp"
        Image.new("RGB", (48, 24), "blue").save(path, format="WEBP")
        compiled = compile_markdown("![WebP](./picture.webp)", source_dir=self.root)
        asset = compiled["assets"][0]
        self.assertEqual(asset["conversion"], "PNG")
        with Image.open(io.BytesIO(image_bytes(asset))) as result:
            self.assertEqual(result.format, "PNG")
            self.assertEqual(result.size, (48, 24))

    def test_animated_webp_keeps_frames_and_durations_when_converted(self):
        path = self.root / "animated.webp"
        frames = [Image.new("RGB", (24, 12), color) for color in ("red", "blue")]
        frames[0].save(path, format="WEBP", save_all=True, append_images=frames[1:], duration=[80, 120], loop=0, lossless=True)
        compiled = compile_markdown("![Animation](./animated.webp)", source_dir=self.root)
        self.assertEqual(compiled["assets"][0]["frames"], 2)
        with Image.open(io.BytesIO(image_bytes(compiled["assets"][0]))) as result:
            self.assertEqual(result.n_frames, 2)
            durations = []
            for index in range(result.n_frames):
                result.seek(index)
                result.load()
                durations.append(result.info["duration"])
            self.assertEqual(durations, [80, 120])

    def test_cli_uses_markdown_file_directory_outside_current_directory(self):
        source = self.root / "input.md"
        source.write_text("![说明](./图.png)")
        with mock.patch("cli_anything.mubu.workspace_commands.WorkspaceAPI", return_value=self.api):
            result = CliRunner().invoke(cli, ["workspace", "create-document", "--title", "New", "--markdown-file", str(source), "--folder-id", "b"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["steps"][0]["assets"][0]["path"], str(self.image))
        self.assertEqual(self.api.writes, [])


if __name__ == "__main__":
    unittest.main()
