"""Offline unit tests for copying unpacked docs/ folders and markdown files."""

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("copy_docs", ROOT / "tools" / "copy_docs.py")
copier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(copier)


class CopyDocsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workspace = Path(self.temp_dir.name) / "workspace"
        self.workspace.mkdir()

        # Workspace root files
        (self.workspace / "README.md").write_text("# Workspace Root\n", encoding="utf-8")
        (self.workspace / "index.php").write_text("<?php echo 'SHOULD NOT BE COPIED';\n", encoding="utf-8")

        # Project 1: has docs/ and markdown
        proj1 = self.workspace / "proj1"
        (proj1 / "docs").mkdir(parents=True)
        (proj1 / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        (proj1 / "docs" / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (proj1 / "README.md").write_text("# Proj 1\n", encoding="utf-8")
        (proj1 / "source.py").write_text("print(1)\n", encoding="utf-8")

        # Project 2: has only markdown (no docs/)
        proj2 = self.workspace / "proj2"
        proj2.mkdir()
        (proj2 / "README.md").write_text("# Proj 2\n", encoding="utf-8")
        (proj2 / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
        (proj2 / "index.php").write_text("<?php // ignore\n", encoding="utf-8")

        # Output folder
        self.output = Path(self.temp_dir.name) / "output"

    def test_copies_docs_folder_and_all_md_files(self):
        results = copier.copy_project_docs(self.workspace, self.output)

        # Proj 1 files copied
        self.assertTrue((self.output / "proj1" / "docs" / "guide.md").is_file())
        self.assertTrue((self.output / "proj1" / "docs" / "diagram.png").is_file())
        self.assertTrue((self.output / "proj1" / "README.md").is_file())
        self.assertFalse((self.output / "proj1" / "source.py").exists())

        # Proj 2 files copied
        self.assertTrue((self.output / "proj2" / "README.md").is_file())
        self.assertTrue((self.output / "proj2" / "CHANGELOG.md").is_file())
        self.assertFalse((self.output / "proj2" / "index.php").exists())

        # Root README copied
        self.assertTrue((self.output / "README.md").is_file())

        # GUARANTEE: index.php is NEVER copied to root
        self.assertFalse((self.output / "index.php").exists())
        self.assertNotIn(Path("index.php"), results)

    def test_dry_run_creates_no_files(self):
        results = copier.copy_project_docs(self.workspace, self.output, dry_run=True)
        self.assertGreater(len(results), 0)
        self.assertFalse(self.output.exists())

    def test_project_filter(self):
        copier.copy_project_docs(self.workspace, self.output, projects=["proj1"])
        self.assertTrue((self.output / "proj1" / "README.md").is_file())
        self.assertFalse((self.output / "proj2").exists())

    def test_ftp_tree_upload_creates_nested_directories(self):
        env = {
            "FTP_HOST": "ftp.test.invalid",
            "FTP_USER": "user",
            "FTP_PASSWORD": "password",
            "FTP_DIR": "/public_html",
        }
        mock_client = MagicMock()
        mock_client.pwd.return_value = "/public_html"

        files_map = {
            Path("proj1/docs/guide.md"): self.workspace / "proj1" / "docs" / "guide.md",
            Path("proj1/README.md"): self.workspace / "proj1" / "README.md",
            Path("README.md"): self.workspace / "README.md",
        }

        with patch.dict(os.environ, env), patch.object(copier.ftplib, "FTP_TLS") as mock_ftp:
            mock_ftp.return_value = mock_client
            mock_client.__enter__.return_value = mock_client
            copier.upload_tree(files_map, plain_ftp=False)

            self.assertTrue(mock_client.cwd.called)
            self.assertTrue(mock_client.storbinary.called)
            self.assertTrue(mock_client.rename.called)


if __name__ == "__main__":
    unittest.main()
