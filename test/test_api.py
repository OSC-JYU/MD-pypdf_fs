import io
import json
import os
import sys
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from typing import Optional

from fastapi import HTTPException
from PIL import Image
from pypdf import PdfReader, PdfWriter
from starlette.datastructures import UploadFile


class PdfSplitterApiTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.repo_root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(cls.repo_root))

        os.environ["MD_PATH"] = cls.tempdir.name
        # disk mode needs MD_PATH/data, otherwise the service falls back to HTTP mode
        (Path(cls.tempdir.name) / "data").mkdir()
        os.environ["CONTAINER"] = "false"

        if "api" in sys.modules:
            del sys.modules["api"]
        cls.api = importlib.import_module("api")

    @classmethod
    def tearDownClass(cls):
        cls.tempdir.cleanup()

    def _create_pdf_in_md_path(self, rel_pdf_path: str, page_count: int = 2) -> Path:
        abs_pdf_path = Path(self.tempdir.name) / rel_pdf_path
        abs_pdf_path.parent.mkdir(parents=True, exist_ok=True)

        writer = PdfWriter()
        for _ in range(page_count):
            writer.add_blank_page(width=595, height=842)

        with open(abs_pdf_path, "wb") as handle:
            writer.write(handle)

        return abs_pdf_path

    def _create_broken_pdf_with_prefix(self, rel_pdf_path: str, page_count: int = 2) -> Path:
        valid = self._create_pdf_in_md_path(rel_pdf_path, page_count=page_count)
        original = valid.read_bytes()
        valid.write_bytes(b"-----BROKEN-PREFIX-----\n" + original)
        return valid

    def _build_message(self, rel_pdf_path: str, task_id: str = "split", label: Optional[str] = None, params: Optional[dict] = None) -> dict:
        file_label = label if label is not None else os.path.basename(rel_pdf_path)
        return {
            "service": {"id": "md-pdf-splitter_fs"},
            "task": {"id": task_id, "params": params or {}},
            "file": {
                "@rid": "#79:18",
                "project_rid": "#1:4",
                "path": rel_pdf_path,
                "label": file_label,
                "type": "original-pdf",
            },
            "process": {"@rid": "#106:13"},
            "userId": "#49:0",
        }

    async def _call_process(self, payload: dict):
        content = json.dumps(payload).encode("utf-8")
        upload = UploadFile(filename="request.json", file=io.BytesIO(content))
        return await self.api.process_files(upload, None)

    def _png(self, width):
        image = io.BytesIO()
        Image.new("RGB", (width, 12), "blue").save(image, format="PNG", dpi=(144, 144))
        return image.getvalue()

    def _image_set(self, names, pages=""):
        return {
            "task": {"id": "images-to-pdf", "params": {"pages": pages}},
            "file": {"@rid": "#79:18", "label": "Rendered pages"},
            "files": [
                {"label": name, "extension": "png", "path": f"data/dir_test/images/{name}"}
                for name in names
            ],
        }

    def _image_widths(self, output):
        reader = PdfReader(output)
        return [page.images[0].image.width for page in reader.pages]

    async def test_config_exposes_image_assembly_as_a_separate_set_task(self):
        config = await self.api.config()
        task = config["tasks"]["images-to-pdf"]
        self.assertEqual(task["behaviour"], "whole-set")
        self.assertEqual(task["output"], "file")
        self.assertEqual(task["supported_formats"], ["png"])
        self.assertEqual(task["params_help"]["pages"]["format"], "page_range")
        self.assertEqual(config["tasks"]["join-pdf"]["grouping_mode"], "pdf_source")
        self.assertNotIn("split", config["tasks"])
        with patch.object(self.api.md_storage, "DISK_MODE", False):
            http_config = await self.api.config()
        self.assertNotIn("images-to-pdf", http_config["tasks"])
        self.assertNotIn("join-pdf", http_config["tasks"])
        self.assertNotIn("split", http_config["tasks"])

    async def test_join_pdf_uses_numeric_page_order_and_rejects_mixed_sources(self):
        files = []
        for page in (10, 2):
            relative = f"data/dir_test/join/{page}.pdf"
            pdf = Path(self.tempdir.name) / relative
            pdf.parent.mkdir(parents=True, exist_ok=True)
            writer = PdfWriter()
            writer.add_blank_page(width=page * 10, height=120)
            with pdf.open("wb") as stream:
                writer.write(stream)
            files.append({"type": "pdf", "page_number": page, "origin_rid": "#1:1", "path": relative})
        message = self._build_message(files[0]["path"], task_id="join-pdf")
        message.update(files=files, root_source_rid="#1:1")
        result = (await self._call_process(message))["response"]
        (joined,) = result["files"]
        self.assertEqual([float(page.mediabox.width) for page in PdfReader(self._tmp_dir() / joined["path"]).pages], [20, 100])
        self.assertTrue(all((Path(self.tempdir.name) / entry["path"]).exists() for entry in files))
        files[0]["origin_rid"] = "#1:2"
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(message)
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_build_pdf_in_numeric_order_with_page_range_in_disk_mode(self):
        message = self._image_set(["010.png", "001.png", "005.png", "page_006.png"], "10-,-1")
        paths = []
        for entry, width in zip(message["files"], [40, 10, 30, 20]):
            path = Path(self.tempdir.name) / entry["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self._png(width))
            paths.append(path)
        # Metadata overrides the filename, even if the filename itself has a number.
        message["files"][3]["page_number"] = 11
        result = (await self._call_process(message))["response"]
        self.assertEqual(result["type"], "disk")
        self.assertEqual(result["selected_pages"], 3)
        self.assertEqual(len(result["files"]), 1)
        (output,) = result["files"]
        self.assertEqual(output["label"], "images.pdf")
        pdf = self._tmp_dir() / output["path"]
        self.assertEqual(self._image_widths(pdf), [10, 40, 20])
        self.assertAlmostEqual(float(PdfReader(pdf).pages[0].mediabox.width), 5, places=2)
        self.assertTrue(all(path.is_file() for path in paths))

    async def test_streams_each_page_before_opening_next_and_flattens_alpha(self):
        path = Path(self.tempdir.name) / "transparent.png"
        with Image.new("RGBA", (16, 16), (0, 0, 0, 0)) as rgba:
            rgba.putpixel((0, 0), (0, 0, 255, 255))
            rgba.save(path)
        output = io.BytesIO()

        def paths():
            yield path
            self.assertIn(b"endstream", output.getvalue())
            yield path

        self.api.write_image_pdf(output, paths())
        reader = PdfReader(output)
        self.assertEqual(len(reader.pages), 2)
        embedded = reader.pages[0].images[0].image
        self.assertEqual(embedded.getpixel((0, 0)), (0, 0, 255))
        self.assertEqual(embedded.getpixel((1, 0)), (255, 255, 255))

    async def test_preserves_16_bit_grayscale_and_flattens_its_transparent_sample(self):
        path = Path(self.tempdir.name) / "grayscale.png"
        with Image.frombytes("I;16", (3, 1), b"\x00\x00\x00\x40\x00\x80") as gray:
            gray.save(path, transparency=0x4000)
        output = io.BytesIO()
        self.api.write_image_pdf(output, [path])
        embedded = PdfReader(output).pages[0].images[0].image
        self.assertEqual(list(embedded.getdata()), [(0, 0, 0), (255, 255, 255), (128, 128, 128)])

    async def test_bad_image_ranges_and_corrupt_input_leave_no_output(self):
        message = self._image_set(["004.png"], "3-1")
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(message)
        self.assertEqual(ctx.exception.status_code, 400)
        message["task"]["params"]["pages"] = "1-3"
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(message)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("matches none", ctx.exception.detail)

        message = self._image_set(["101.png", "unsigned.png"])
        for entry, content in zip(message["files"], [self._png(10), b"Not a PNG"]):
            path = Path(self.tempdir.name) / entry["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        # Give the corrupt input a higher page number so an earlier page was already written.
        message["files"][1]["page_number"] = 102
        before = set(self._tmp_dir().iterdir()) if self._tmp_dir().exists() else set()
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(message)
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("unsigned.png", ctx.exception.detail)
        self.assertEqual(set(self._tmp_dir().iterdir()), before)

    def _tmp_dir(self) -> Path:
        return Path(self.tempdir.name) / "data/dir_test/tmp"

    def _assert_outputs_in_tmp(self, result: dict, names):
        files = result["response"]["files"]
        self.assertEqual([f["label"] for f in files], names)
        for f in files:
            self.assertTrue((self._tmp_dir() / f["path"]).exists(), f["path"])

    def _assert_no_leftovers(self, source_pdf: Path):
        self.assertFalse((source_pdf.parent / "pages").exists())
        self.assertEqual([p.name for p in self._tmp_dir().iterdir() if p.name.startswith(".pypdf_")], [])

    async def test_split_success_creates_page_files(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/source.pdf"
        source = self._create_pdf_in_md_path(rel_pdf_path, page_count=3)

        result = await self._call_process(self._build_message(rel_pdf_path))

        self.assertEqual(result["response"]["page_count"], 3)
        self.assertEqual(result["response"]["failed_pages"], [])
        self.assertEqual(result["response"]["type"], "disk")
        self._assert_outputs_in_tmp(result, ["page_001.pdf", "page_002.pdf", "page_003.pdf"])
        self.assertEqual({f["type"] for f in result["response"]["files"]}, {"pdf"})
        self.assertEqual([f["page_number"] for f in result["response"]["files"]], [1, 2, 3])
        self._assert_no_leftovers(source)

    async def test_page_range_splits_only_the_selected_pages(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/ranged.pdf"
        source = self._create_pdf_in_md_path(rel_pdf_path, page_count=12)

        result = await self._call_process(self._build_message(rel_pdf_path, params={"pages": "2-3, 5,11-"}))

        # the file names and page numbers are those of the pages in the PDF
        names = ["page_002.pdf", "page_003.pdf", "page_005.pdf", "page_011.pdf", "page_012.pdf"]
        self._assert_outputs_in_tmp(result, names)
        self.assertEqual([f["page_number"] for f in result["response"]["files"]], [2, 3, 5, 11, 12])
        self.assertEqual(result["response"]["page_count"], 12)
        self.assertEqual(result["response"]["selected_pages"], 5)
        self._assert_no_leftovers(source)

    async def test_empty_page_range_splits_all_pages(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/allpages.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=2)
        result = await self._call_process(self._build_message(rel_pdf_path, params={"pages": " "}))
        self.assertEqual(len(result["response"]["files"]), 2)

    async def test_invalid_page_range_is_rejected(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/badrange.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=2)
        for bad in ("0", "3-1", "x", "1-2-3", "1,,2"):
            with self.assertRaises(HTTPException, msg=bad) as ctx:
                await self._call_process(self._build_message(rel_pdf_path, params={"pages": bad}))
            self.assertEqual(ctx.exception.status_code, 400, bad)

    async def test_page_range_outside_the_document_fails(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/outside.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=2)
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(self._build_message(rel_pdf_path, params={"pages": "5-9"}))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("matches none", ctx.exception.detail)

    async def test_set_run_pdf_shorter_than_the_range_gives_no_pages(self):
        # one short PDF in a set must not fail the job (it was retried and counted as failed)
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/short_in_set.pdf"
        source = self._create_pdf_in_md_path(rel_pdf_path, page_count=2)
        message = self._build_message(rel_pdf_path, params={"pages": "5-"})
        message["set_process"] = "#55:21"

        result = await self._call_process(message)

        self.assertEqual(result["response"]["files"], [])
        self.assertEqual(result["response"]["page_count"], 2)
        self.assertEqual(result["response"]["selected_pages"], 0)
        self._assert_no_leftovers(source)

    async def test_broken_pdf_prefix_is_fixed_and_split(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/broken.pdf"
        source = self._create_broken_pdf_with_prefix(rel_pdf_path, page_count=2)

        result = await self._call_process(self._build_message(rel_pdf_path))

        self.assertEqual(result["response"]["page_count"], 2)
        self.assertEqual(len(result["response"]["files"]), 2)
        self._assert_no_leftovers(source)

    async def test_missing_file_returns_404(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/does_not_exist.pdf"

        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(self._build_message(rel_pdf_path))

        self.assertEqual(ctx.exception.status_code, 404)

    async def test_http_mode_serves_outputs_from_files(self):
        writer = PdfWriter()
        for _ in range(2):
            writer.add_blank_page(width=595, height=842)
        pdf = io.BytesIO()
        writer.write(pdf)
        pdf.seek(0)
        message = self._build_message("upload.pdf")
        del message["file"]["path"]
        upload = UploadFile(filename="request.json", file=io.BytesIO(json.dumps(message).encode("utf-8")))

        with tempfile.TemporaryDirectory() as out, patch.object(self.api, "OUTPUT_FOLDER", Path(out).resolve()):
            result = await self.api.process_files(upload, UploadFile(filename="upload.pdf", file=pdf))
            uris = result["response"]["uri"]
            self.assertEqual(result["response"]["type"], "stored")
            self.assertEqual([u["uri"].rsplit("/", 1)[1] for u in uris], ["page_001.pdf", "page_002.pdf"])
            self.assertEqual([u["page_number"] for u in uris], [1, 2])
            output_id = uris[0]["uri"].split("/")[2]
            self.assertEqual(sorted(p.name for p in (Path(out) / output_id).iterdir()), ["page_001.pdf", "page_002.pdf"])

    async def test_rejects_path_traversal(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(self._build_message("../../etc/passwd"))

        self.assertEqual(ctx.exception.status_code, 400)

    async def test_rejects_absolute_path(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._call_process(self._build_message("/tmp/evil.pdf"))

        self.assertEqual(ctx.exception.status_code, 400)

    async def test_a_page_that_cannot_be_written_is_reported(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/partly.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=3)
        real_write = self.api.PdfWriter.write
        calls = {"n": 0}

        def flaky_write(writer, stream):
            calls["n"] += 1
            if calls["n"] == 2:
                raise ValueError("broken content stream")
            return real_write(writer, stream)

        with patch.object(self.api.PdfWriter, "write", flaky_write):
            result = await self._call_process(self._build_message(rel_pdf_path))

        self.assertEqual(result["response"]["page_count"], 3)
        self.assertEqual(result["response"]["failed_pages"], [{"page": 2, "error": "broken content stream"}])
        self._assert_outputs_in_tmp(result, ["page_001.pdf", "page_003.pdf"])

    async def test_no_page_written_is_an_error_for_the_user(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/hopeless.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=2)

        def failing_write(writer, stream):
            raise ValueError("broken content stream")

        with patch.object(self.api.PdfWriter, "write", failing_write), self.assertRaises(HTTPException) as ctx:
            await self._call_process(self._build_message(rel_pdf_path))

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertIn("None of the 2 pages could be split", ctx.exception.detail)

    async def test_pages_keep_the_document_metadata(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/meta.pdf"
        abs_pdf_path = Path(self.tempdir.name) / rel_pdf_path
        abs_pdf_path.parent.mkdir(parents=True, exist_ok=True)
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        writer.add_metadata({"/Title": "Annual report 1921", "/Author": "Board"})
        with open(abs_pdf_path, "wb") as handle:
            writer.write(handle)

        result = await self._call_process(self._build_message(rel_pdf_path))

        page = self._tmp_dir() / result["response"]["files"][0]["path"]
        metadata = self.api.PdfReader(str(page)).metadata
        self.assertEqual(metadata.title, "Annual report 1921")
        self.assertEqual(metadata.author, "Board")

    async def test_only_split_is_a_task(self):
        rel_pdf_path = "data/dir_test/projects/1_4/files/a/b/c/source/task.pdf"
        self._create_pdf_in_md_path(rel_pdf_path, page_count=1)
        for task_id in ("extract_text", "extract_images"):
            with self.assertRaises(HTTPException) as ctx:
                await self._call_process(self._build_message(rel_pdf_path, task_id=task_id))
            self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
