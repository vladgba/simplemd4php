#!/usr/bin/env python3
"""Copy unpacked docs/ folders and all Markdown files from workspace projects."""

import argparse
import ftplib
import os
from pathlib import Path, PurePosixPath
import shutil
import ssl
import sys

DEFAULT_IGNORE_DIRS = {
    ".git",
    ".agentsroom",
    ".autoagents",
    ".claude",
    ".agents",
    ".cache",
    ".gradle",
    "build",
    "dist",
    "node_modules",
    "__pycache__",
    "site-export",
    "docs-export",
}


def find_project_doc_files(project_dir: Path, ignore_dirs=DEFAULT_IGNORE_DIRS):
    """Return a mapping of relative_path -> source_file for docs/ and *.md files."""
    files_to_copy = {}
    docs_dir = project_dir / "docs"

    # 1. Collect all files in docs/ (markdown, images, assets, etc.)
    if docs_dir.is_dir():
        for root, dirs, files in os.walk(docs_dir):
            dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".")]
            for f in files:
                file_path = Path(root, f)
                rel = file_path.relative_to(project_dir)
                files_to_copy[rel] = file_path

    # 2. Collect all *.md files across the project
    for root, dirs, files in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".")]
        for f in files:
            if f.lower().endswith(".md"):
                file_path = Path(root, f)
                rel = file_path.relative_to(project_dir)
                if rel not in files_to_copy:
                    files_to_copy[rel] = file_path

    return files_to_copy


def ensure_ftp_dir(client, remote_path: str):
    """Ensure all parent directories exist on the FTP server."""
    parts = [p for p in remote_path.replace("\\", "/").strip("/").split("/") if p]
    current = ""
    for part in parts:
        current = f"{current}/{part}" if current else f"/{part}"
        try:
            client.cwd(current)
        except ftplib.error_perm:
            try:
                client.mkd(current)
                client.cwd(current)
            except ftplib.error_perm:
                pass


def upload_tree(files_dict, plain_ftp=False):
    """Upload a mapping of relative_path -> source_path to FTP server."""
    required = ["FTP_HOST", "FTP_USER", "FTP_PASSWORD", "FTP_DIR"]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise RuntimeError("Set these environment variables: " + ", ".join(missing))

    base_remote = os.environ["FTP_DIR"].replace("\\", "/").rstrip("/")
    if not base_remote.startswith("/"):
        base_remote = "/" + base_remote

    client = ftplib.FTP(timeout=60) if plain_ftp else ftplib.FTP_TLS(
        timeout=60, context=ssl.create_default_context()
    )
    with client:
        client.connect(os.environ["FTP_HOST"], int(os.environ.get("FTP_PORT", "21")))
        client.login(os.environ["FTP_USER"], os.environ["FTP_PASSWORD"])
        if not plain_ftp:
            client.prot_p()

        for rel_posix, src_path in sorted(files_dict.items()):
            rel_dir = str(rel_posix.parent).replace("\\", "/")
            dest_dir = f"{base_remote}/{rel_dir}" if rel_dir != "." else base_remote
            ensure_ftp_dir(client, dest_dir)
            client.cwd(dest_dir)

            temp_name = src_path.name + ".uploading"
            with src_path.open("rb") as f:
                client.storbinary("STOR " + temp_name, f)
            client.rename(temp_name, src_path.name)
            print(f"Uploaded {rel_posix}")


def copy_project_docs(workspace: Path, output: Path, projects=None, dry_run=False, copy_root_readme=True):
    workspace = workspace.resolve()
    output = output.resolve()

    if output == workspace:
        raise RuntimeError("Output directory cannot be the workspace root")

    folders = []
    if projects:
        for name in projects:
            p = workspace / name
            if not p.is_dir():
                raise RuntimeError(f"Project folder not found: {name}")
            folders.append(p)
    else:
        for p in sorted(workspace.iterdir()):
            if p.is_dir() and not p.name.startswith(".") and p.name not in DEFAULT_IGNORE_DIRS:
                folders.append(p)

    copied_files = {}

    for proj in folders:
        doc_files = find_project_doc_files(proj)
        if not doc_files:
            continue

        for rel_within_proj, src_file in doc_files.items():
            dest_rel = Path(proj.name) / rel_within_proj
            dest_full = output / dest_rel
            copied_files[dest_rel] = (src_file, dest_full)

    # Copy workspace README.md if present
    root_readme = workspace / "README.md"
    if copy_root_readme and root_readme.is_file():
        copied_files[Path("README.md")] = (root_readme, output / "README.md")

    # IMPORTANT: DO NOT COPY index.php TO ROOT
    # We explicitly verify index.php is not placed in output root.
    if Path("index.php") in copied_files:
        del copied_files[Path("index.php")]

    if not dry_run:
        for dest_rel, (src_file, dest_full) in copied_files.items():
            dest_full.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest_full)

    return copied_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[2],
                        help="Workspace root directory")
    parser.add_argument("--output", type=Path, help="Output folder (default: WORKSPACE/docs-export)")
    parser.add_argument("--project", action="append", help="Limit to this project folder; repeat for multiple")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be copied without writing")
    parser.add_argument("--upload", action="store_true", help="Upload copied files using FTP_* environment variables")
    parser.add_argument("--plain-ftp", action="store_true", help="Use unencrypted FTP with --upload")

    args = parser.parse_args()
    if args.plain_ftp and not args.upload:
        parser.error("--plain-ftp requires --upload")

    output_dir = args.output or (args.workspace / "docs-export")

    try:
        results = copy_project_docs(
            workspace=args.workspace,
            output=output_dir,
            projects=args.project,
            dry_run=args.dry_run,
        )

        project_counts = {}
        for rel in results:
            proj = rel.parts[0] if len(rel.parts) > 1 else "(root)"
            project_counts[proj] = project_counts.get(proj, 0) + 1

        action = "Would copy" if args.dry_run else "Copied"
        print(f"{action} {len(results)} documentation files across {len(project_counts)} projects to {output_dir}:")
        for proj, count in sorted(project_counts.items()):
            print(f"  - {proj}: {count} file(s)")

        # Verify index.php is NOT at output root
        if (output_dir / "index.php").is_file() and not args.dry_run:
            print("Note: root index.php was NOT copied by this script.", file=sys.stderr)

        if args.upload and not args.dry_run:
            upload_map = {rel: full for rel, (_, full) in results.items()}
            upload_tree(upload_map, plain_ftp=args.plain_ftp)

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
