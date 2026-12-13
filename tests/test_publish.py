"""Offline integration tests for committed exports and ZIP-backed routing."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_site", ROOT / "tools" / "build_site.py")
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        (self.workspace / "README.md").write_text("# My projects\n", encoding="utf-8")
        self.repo = self.workspace / "demo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.repo / "README.md").write_text("# Committed main\n", encoding="utf-8")
        (self.repo / "data.bin").write_bytes(b"\0\xff\r\n")
        (self.repo / "ignored.txt").write_text("Still committed", encoding="utf-8")
        (self.repo / ".gitattributes").write_text("ignored.txt export-ignore\n", encoding="utf-8")
        (self.repo / "nested").mkdir()
        (self.repo / "nested" / "space ü.txt").write_text("Unicode path", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True).stdout

    def test_exports_main_not_working_tree_or_current_branch(self):
        commit = publisher.main_commit(self.repo)
        self.git("checkout", "-b", "feature")
        (self.repo / "README.md").write_text("# Feature\n", encoding="utf-8")
        self.git("commit", "-am", "feature")
        (self.repo / "README.md").write_text("Uncommitted", encoding="utf-8")
        (self.repo / "untracked.txt").write_text("Never publish", encoding="utf-8")
        target = self.workspace / "demo.zip"
        publisher.build_archive(self.repo, publisher.main_commit(self.repo), target)
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(archive.read("README.md"), b"# Committed main\n")
            self.assertEqual(archive.read("data.bin"), b"\0\xff\r\n")
            self.assertEqual(archive.read("ignored.txt"), b"Still committed")
            self.assertEqual(archive.read("nested/space ü.txt"), b"Unicode path")
            self.assertNotIn("untracked.txt", archive.namelist())
            self.assertIn(commit.encode(), archive.comment)

    def test_site_build_includes_homepage_viewer_and_manifest(self):
        (self.workspace / "not-a-repo").mkdir()
        output = self.workspace / "site-export"
        paths = publisher.build_site(
            self.workspace,
            output,
            include_bundle=False,
            include_docs=False,
            copy_root_index=True,
            copy_htaccess=True,
        )
        expected = {"README.md", "index.php", ".htaccess", "snapshots.json", "demo.zip", "404.md", "403.md", "500.md"}
        self.assertEqual({p.name for p in paths}, expected)
        self.assertEqual((output / "README.md").read_text(), "# My projects\n")
        manifest = json.loads((output / "snapshots.json").read_text())
        self.assertEqual(manifest["demo"]["commit"], publisher.main_commit(self.repo))
        self.assertEqual(len(manifest["demo"]["sha256"]), 64)
        publisher.build_site(self.workspace, output, include_bundle=False, include_docs=False)  # Existing builds can be refreshed.

    def test_bundle_creation_and_clone(self):
        output = self.workspace / "site-export"
        paths = publisher.build_site(self.workspace, output, include_bundle=True, include_docs=False)
        self.assertIn("demo.bundle", {p.name for p in paths})
        bundle_file = output / "demo.bundle"
        self.assertTrue(bundle_file.is_file())
        dest = self.workspace / "cloned_bundle"
        subprocess.run(["git", "clone", str(bundle_file), str(dest)], check=True, capture_output=True)
        self.assertEqual((dest / "README.md").read_text(encoding="utf-8"), "# Committed main\n")

    def test_unified_build_includes_zip_bundle_and_docs(self):
        (self.repo / "docs").mkdir(exist_ok=True)
        (self.repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        output = self.workspace / "site-export-unified"
        paths = publisher.build_site(self.workspace, output, include_zip=True, include_bundle=True, include_docs=True)
        path_names = {p.relative_to(output).as_posix() for p in paths}
        self.assertIn("demo.zip", path_names)
        self.assertIn("demo.bundle", path_names)
        self.assertIn("demo/README.md", path_names)
        self.assertIn("demo/docs/guide.md", path_names)
        self.assertIn("MarkdownProjectHub/index.php", path_names)
        self.assertIn("MarkdownProjectHub/README.md", path_names)

    def test_refuses_nonempty_output_and_explicit_missing_main(self):
        with self.assertRaisesRegex(RuntimeError, "not empty"):
            publisher.build_site(self.workspace, self.repo)
        self.git("branch", "-m", "feature")
        with self.assertRaisesRegex(RuntimeError, "no committed main"):
            publisher.build_site(self.workspace, self.workspace / "site-export", projects=["demo"])

    def test_fetch_uses_origin_main_without_switching_branch(self):
        self.git("remote", "add", "origin", str(self.repo))
        self.git("checkout", "-b", "feature")
        (self.repo / "README.md").write_text("Feature", encoding="utf-8")
        self.git("commit", "-am", "feature")
        self.assertEqual(publisher.main_commit(self.repo, fetch=True), self.git("rev-parse", "main").decode().strip())
        self.assertEqual(self.git("branch", "--show-current").decode().strip(), "feature")

    def test_ftps_upload_protects_data_and_renames_completed_files(self):
        source = self.workspace / "demo.zip"
        source.write_bytes(b"archive")
        environment = {"FTP_HOST": "ftp.example.invalid", "FTP_USER": "test", "FTP_PASSWORD": "test", "FTP_DIR": "/public_html/projects"}
        with patch.dict(os.environ, environment), patch.object(publisher.ftplib, "FTP_TLS") as factory:
            # The context manager returns the same connected client in ftplib.
            ftp = factory.return_value.__enter__.return_value = factory.return_value
            ftp.size.return_value = None  # Remote file does not exist yet
            publisher.upload_files([source])
            ftp.prot_p.assert_called_once()
            ftp.cwd.assert_called_once_with("/public_html/projects")
            ftp.storbinary.assert_called_once()
            self.assertEqual(ftp.storbinary.call_args.args[0], "STOR demo.zip.uploading")
            ftp.rename.assert_called_once_with("demo.zip.uploading", "demo.zip")
            ftp.delete.assert_not_called()

    def test_ftps_upload_skips_existing_files_with_matching_size(self):
        source = self.workspace / "demo.zip"
        source.write_bytes(b"archive")
        environment = {"FTP_HOST": "ftp.example.invalid", "FTP_USER": "test", "FTP_PASSWORD": "test", "FTP_DIR": "/public_html/projects"}
        with patch.dict(os.environ, environment), patch.object(publisher.ftplib, "FTP_TLS") as factory:
            ftp = factory.return_value.__enter__.return_value = factory.return_value
            ftp.size.return_value = len(b"archive")  # Same size as local file
            publisher.upload_files([source], skip_existing=True)
            ftp.storbinary.assert_not_called()
            ftp.rename.assert_not_called()


PHP = os.environ.get("PHP_BIN") or shutil.which("php")


@unittest.skipUnless(PHP, "Set PHP_BIN to run the PHP ZIP viewer integration tests")
class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.site = Path(self.temporary.name)
        shutil.copyfile(ROOT / "index.php", self.site / "index.php")
        (self.site / "README.md").write_text("# Website home", encoding="utf-8")
        with zipfile.ZipFile(self.site / "demo.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.md", "# Demo\n\n[Guide](docs/)\n\n![Icon](icon.png)\n")
            archive.writestr("docs/index.md", "# Guide\n\n[Home](../)\n")
            archive.writestr("docs/space ü.txt", "Unicode source")
            archive.writestr("run.php", "<?php echo 'EXECUTED'; ?>\n<script>alert(1)</script>")
            archive.writestr("icon.png", b"\x89PNG\r\n\x1a\n\0")
            archive.writestr("binary.bin", b"\0\xff")
            archive.writestr("large.txt", "x" * (1048576 + 1))
            archive.writestr("../escape.txt", "Escape")
            archive.writestr(".github/workflows/build.yml", "name: Build")

    def request(self, path, query="", base=""):
        code = """
$_SERVER['SCRIPT_NAME'] = getenv('TEST_BASE') . '/index.php';
$_SERVER['REQUEST_URI'] = getenv('TEST_PATH');
$_SERVER['QUERY_STRING'] = getenv('TEST_QUERY');
parse_str(getenv('TEST_QUERY'), $_GET);
register_shutdown_function(function () { fwrite(STDERR, 'STATUS=' . (http_response_code() ?: 200)); });
require getenv('TEST_SITE') . '/index.php';
"""
        environment = dict(os.environ, TEST_BASE=base, TEST_PATH=path, TEST_QUERY=query, TEST_SITE=str(self.site))
        command = [PHP, "-n"]
        if os.environ.get("PHP_EXT_DIR"):
            command += ["-d", "extension_dir=" + os.environ["PHP_EXT_DIR"]]
        command += ["-d", "extension=zip", "-r", code]
        result = subprocess.run(command, env=environment, capture_output=True, check=True)
        self.assertNotIn(b"Warning", result.stdout)
        self.assertNotIn(b"Deprecated", result.stdout)
        return int(result.stderr.decode().split("STATUS=")[-1]), result.stdout

    def test_home_and_project_readme_work_under_site_subfolder(self):
        status, home = self.request("/site/", base="/site")
        self.assertEqual(status, 200)
        self.assertIn(b"Website home", home)
        status, page = self.request("/site/demo/", base="/site")
        self.assertEqual(status, 200)
        self.assertIn(b">Demo</h1>", page)
        self.assertIn(b'href="/site/demo.zip"', page)
        self.assertIn(b'href="/site/demo/?files=1"', page)
        self.assertIn(b'class="breadcrumbs"', page)
        self.assertIn(b'<a href="/site/">Home</a>', page)
        self.assertIn(b'<span class="current" aria-current="page">demo</span>', page)

    def test_folder_listing_and_nested_markdown(self):
        status, listing = self.request("/demo/", "files=1")
        self.assertEqual(status, 200)
        self.assertIn(b"run.php", listing)
        self.assertNotIn(b"escape.txt", listing)
        self.assertLess(listing.index(b">docs/</a>"), listing.index(b">binary.bin</a>"))
        status, guide = self.request("/demo/docs/")
        self.assertEqual(status, 200)
        self.assertIn(b">Guide</h1>", guide)
        self.assertIn(b'class="breadcrumbs"', guide)
        self.assertIn(b'<a href="/demo/">demo</a>', guide)
        self.assertEqual(self.request("/demo/docs")[0], 301)
        status, source = self.request("/demo/docs/space%20%C3%BC.txt")
        self.assertEqual(status, 200)
        self.assertIn(b"Unicode source", source)
        self.assertIn("space ü.txt".encode("utf-8"), source)

    def test_source_is_escaped_and_never_executed(self):
        status, source = self.request("/demo/run.php")
        self.assertEqual(status, 200)
        self.assertIn(b"&lt;?php", source)
        self.assertIn(b"&lt;script&gt;", source)
        self.assertNotIn(b"<script>", source)

    def test_binary_images_limits_and_download(self):
        self.assertIn(b"Binary file", self.request("/demo/binary.bin")[1])
        self.assertIn(b"too large to preview", self.request("/demo/large.txt")[1])
        self.assertEqual(self.request("/demo/icon.png")[1], b"\x89PNG\r\n\x1a\n\0")
        self.assertEqual(self.request("/demo/binary.bin", "download=1")[1], b"\0\xff")

    def test_invalid_and_missing_paths(self):
        for path in ("/demo/../README.md", "/demo/%2e%2e/README.md", "/demo/docs%5C..%5CREADME.md", "/demo/a%00b"):
            self.assertEqual(self.request(path)[0], 400, path)
        self.assertEqual(self.request("/demo/missing")[0], 404)
        self.assertEqual(self.request("/demo/missing/")[0], 404)
        self.assertIn(b"name: Build", self.request("/demo/.github/workflows/build.yml")[1])


if __name__ == "__main__":
    unittest.main()
