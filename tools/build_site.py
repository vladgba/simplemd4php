#!/usr/bin/env python3
"""Unified site builder: ZIP archives, Git bundles, and unpacked docs/ directories."""

import argparse
import ftplib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import zipfile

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


def git(repo, *args, check=True):
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=False
    )
    if check and result.returncode:
        raise RuntimeError(f"{repo.name}: git {args[0]} failed: "
                           + result.stderr.decode("utf-8", errors="replace").strip())
    return result


def main_commit(repo, fetch=False):
    ref = "refs/heads/main"
    if fetch:
        git(repo, "fetch", "--no-tags", "origin",
            "+refs/heads/main:refs/remotes/origin/main")
        ref = "refs/remotes/origin/main"
    result = git(repo, "rev-parse", "--verify", ref + "^{commit}", check=False)
    return result.stdout.decode().strip() if result.returncode == 0 else None


def build_archive(repo, commit, destination):
    """Stream Git blobs, preserving all committed files (even export-ignore ones)."""
    tree = git(repo, "ls-tree", "-rz", "--full-tree", commit).stdout
    entries = []
    for record in tree.split(b"\0"):
        if not record:
            continue
        metadata, raw_name = record.split(b"\t", 1)
        mode, kind, object_id = metadata.split()
        name = raw_name.decode("utf-8")
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name:
            raise RuntimeError(f"{repo.name}: unsupported archive path {name!r}")
        if kind != b"blob":
            raise RuntimeError(f"{repo.name}: submodule {name!r} needs a separate export")
        entries.append((mode, object_id, name))
    timestamp = int(git(repo, "show", "-s", "--format=%ct", commit).stdout.strip())
    date = time.gmtime(max(timestamp, 315532800))[:6]
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=destination.name + ".", dir=destination.parent)
    os.close(fd)
    try:
        with subprocess.Popen(
            ["git", "-C", str(repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            try:
                with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.comment = ("main commit " + commit).encode()
                    for mode, object_id, name in entries:
                        process.stdin.write(object_id + b"\n")
                        process.stdin.flush()
                        header = process.stdout.readline().split()
                        if len(header) != 3 or header[1] != b"blob":
                            raise RuntimeError(f"{repo.name}: unable to read Git blob")
                        remaining = int(header[2])
                        info = zipfile.ZipInfo(name, date)
                        info.create_system = 3
                        info.external_attr = int(mode, 8) << 16
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with archive.open(info, "w", force_zip64=True) as target:
                            while remaining:
                                chunk = process.stdout.read(min(remaining, 1024 * 1024))
                                if not chunk:
                                    raise RuntimeError(f"{repo.name}: truncated Git blob")
                                target.write(chunk)
                                remaining -= len(chunk)
                        if process.stdout.read(1) != b"\n":
                            raise RuntimeError(f"{repo.name}: invalid Git blob delimiter")
            except BaseException:
                process.kill()
                raise
            finally:
                process.stdin.close()
                process.wait()
            if process.returncode:
                raise RuntimeError(f"{repo.name}: Git blob export failed")
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return len(entries)


def build_bundle(repo, destination, fetch=False):
    """Create a Git bundle for the repository's main branch."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    ref = "refs/remotes/origin/main" if fetch else "refs/heads/main"
    head_ref = git(repo, "rev-parse", "--symbolic-full-name", "HEAD", check=False).stdout.decode().strip()
    refs = [ref]
    if head_ref == "refs/heads/main":
        refs.append("HEAD")
    git(repo, "bundle", "create", str(destination), *refs)


def find_project_doc_files(project_dir: Path, ignore_dirs=DEFAULT_IGNORE_DIRS):
    """Return a mapping of relative_path -> source_file for docs/ and *.md files."""
    files_to_copy = {}
    docs_dir = project_dir / "docs"

    if docs_dir.is_dir():
        for root, dirs, files in os.walk(docs_dir):
            dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".")]
            for f in files:
                file_path = Path(root, f)
                rel = file_path.relative_to(project_dir)
                files_to_copy[rel] = file_path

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


def get_remote_file_size(client, filename):
    """Return file size in bytes if file exists on FTP, or None."""
    try:
        return client.size(filename)
    except ftplib.all_errors:
        return None


def upload_files(paths, base_dir=None, plain_ftp=False, skip_existing=True):
    """Upload list of Path objects relative to base_dir to the FTP server."""
    if not paths:
        return
    if base_dir is None:
        base_dir = paths[0].parent
    base_dir = Path(base_dir).resolve()
    required = ["FTP_HOST", "FTP_USER", "FTP_PASSWORD", "FTP_DIR"]
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError("Set these environment variables: " + ", ".join(missing))

    remote_root = os.environ["FTP_DIR"].replace("\\", "/").rstrip("/")
    if not remote_root.startswith("/"):
        remote_root = "/" + remote_root

    client = ftplib.FTP(timeout=60) if plain_ftp else ftplib.FTP_TLS(
        timeout=60, context=ssl.create_default_context()
    )
    with client:
        client.connect(os.environ["FTP_HOST"], int(os.environ.get("FTP_PORT", "21")))
        client.login(os.environ["FTP_USER"], os.environ["FTP_PASSWORD"])
        if not plain_ftp:
            client.prot_p()

        for path in sorted(paths):
            rel = path.relative_to(base_dir)
            rel_dir = str(rel.parent).replace("\\", "/")
            dest_dir = f"{remote_root}/{rel_dir}" if rel_dir != "." else remote_root
            if dest_dir != remote_root:
                ensure_ftp_dir(client, dest_dir)
            else:
                client.cwd(remote_root)

            # Check if actual file already exists on server with identical size
            if skip_existing:
                local_size = path.stat().st_size
                remote_size = get_remote_file_size(client, path.name)
                if remote_size is not None and remote_size == local_size:
                    print(f"Skipped {rel} (up to date)")
                    continue

            temporary_name = path.name + ".uploading"
            with path.open("rb") as source:
                client.storbinary("STOR " + temporary_name, source)
            client.rename(temporary_name, path.name)
            print(f"Uploaded {rel}")


def build_site(
    workspace: Path,
    output: Path,
    fetch: bool = False,
    projects: list = None,
    include_zip: bool = True,
    include_bundle: bool = True,
    include_docs: bool = True,
    copy_root_index: bool = False,
    copy_htaccess: bool = False,
):
    workspace = workspace.resolve()
    output = output.resolve()
    if output == workspace or output in workspace.parents:
        raise RuntimeError("The output must be a separate folder, not the workspace or its parent")
    viewer = Path(__file__).resolve().parents[1]
    if output == viewer:
        raise RuntimeError("The output must not overwrite the viewer source directory")
    if output.exists() and any(output.iterdir()) and not (output / "snapshots.json").is_file():
        raise RuntimeError("Output is not empty and is not a previous site build; choose a separate folder")
    homepage = workspace / "README.md"
    if not homepage.is_file():
        raise RuntimeError("Workspace README.md is missing")

    if projects:
        for name in projects:
            if Path(name).name != name or name.startswith(".") or any(c in name for c in "/\\\r\n\0"):
                raise RuntimeError(f"Invalid project folder: {name!r}")
        folders = [workspace / name for name in projects]
    else:
        folders = sorted(
            p for p in workspace.iterdir()
            if p.is_dir() and not p.name.startswith(".") and p.name not in DEFAULT_IGNORE_DIRS and p.resolve() != output
        )

    snapshots = []
    for repo in folders:
        if not (repo / ".git").exists():
            if projects and (include_zip or include_bundle):
                raise RuntimeError(f"{repo.name}: not a Git repository")
            print(f"Skipped archive for {repo.name}: no Git repository")
            continue
        commit = main_commit(repo, fetch)
        if commit is None:
            if projects and (include_zip or include_bundle):
                raise RuntimeError(f"{repo.name}: no committed main branch")
            print(f"Skipped archive for {repo.name}: no committed main branch")
            continue
        snapshots.append((repo, commit))

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="site-build-", dir=output.parent) as staging:
        stage = Path(staging)
        manifest = {}
        all_relative_files = []

        # 1. Base files
        shutil.copyfile(homepage, stage / "README.md")
        all_relative_files.append(Path("README.md"))

        for extra_md in ("404.md", "403.md", "500.md"):
            src_extra = workspace / extra_md
            if not src_extra.is_file():
                src_extra = viewer / extra_md
            if src_extra.is_file():
                shutil.copyfile(src_extra, stage / extra_md)
                all_relative_files.append(Path(extra_md))

        if copy_htaccess and (viewer / ".htaccess").is_file():
            shutil.copyfile(viewer / ".htaccess", stage / ".htaccess")
            all_relative_files.append(Path(".htaccess"))

        if copy_root_index and (viewer / "index.php").is_file():
            shutil.copyfile(viewer / "index.php", stage / "index.php")
            all_relative_files.append(Path("index.php"))

        # 2. ZIP archives & Git bundles for repositories with committed main
        for repo, commit in snapshots:
            repo_info = {"commit": commit}

            if include_zip:
                zip_name = repo.name + ".zip"
                count = build_archive(repo, commit, stage / zip_name)
                digest = hashlib.sha256()
                with (stage / zip_name).open("rb") as archive:
                    for chunk in iter(lambda: archive.read(1024 * 1024), b""):
                        digest.update(chunk)
                repo_info["files"] = count
                repo_info["sha256"] = digest.hexdigest()
                all_relative_files.append(Path(zip_name))
                print(f"Built {zip_name}: {count} files from {commit[:12]}")

            if include_bundle:
                bundle_name = repo.name + ".bundle"
                build_bundle(repo, stage / bundle_name, fetch=fetch)
                all_relative_files.append(Path(bundle_name))
                print(f"Built {bundle_name} from {commit[:12]}")

            manifest[repo.name] = repo_info

        # 3. Unpacked docs/ directories and Markdown files across all projects
        if include_docs:
            doc_count = 0
            for proj in folders:
                doc_files = find_project_doc_files(proj)
                for rel_within_proj, src_file in doc_files.items():
                    rel_dest = Path(proj.name) / rel_within_proj
                    full_dest = stage / rel_dest
                    full_dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, full_dest)
                    all_relative_files.append(rel_dest)
                    doc_count += 1
            print(f"Copied {doc_count} unpacked documentation files across {len(folders)} projects")

        # 4. Copy MarkdownProjectHub (engine) as a full copied project with only .php and .md files
        engine_dest = stage / "MarkdownProjectHub"
        engine_dest.mkdir(parents=True, exist_ok=True)
        for root, dirs, files in os.walk(viewer):
            dirs[:] = [d for d in dirs if d not in DEFAULT_IGNORE_DIRS and not d.startswith(".")]
            for f in files:
                ext = Path(f).suffix.lower()
                if ext in (".php", ".md"):
                    file_path = Path(root, f)
                    rel = file_path.relative_to(viewer)
                    dest_file = engine_dest / rel
                    dest_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file_path, dest_file)
                    all_relative_files.append(Path("MarkdownProjectHub") / rel)
        print("Copied MarkdownProjectHub project folder (.php and .md files only)")

        # 5. Manifest
        (stage / "snapshots.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        all_relative_files.append(Path("snapshots.json"))

        output.mkdir(parents=True, exist_ok=True)
        for rel in all_relative_files:
            src = stage / rel
            dest = output / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.unlink()
            os.replace(src, dest)

    return [output / rel for rel in all_relative_files]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[2],
                        help="Workspace root (default: parent of simplemd4php)")
    parser.add_argument("--output", type=Path, help="Build folder (default: WORKSPACE/site-export)")
    parser.add_argument("--project", action="append", help="Limit to this folder; repeat for multiple projects")
    parser.add_argument("--fetch", action="store_true", help="Fetch origin/main and export it instead of local main")

    # Options for zip, bundle, docs, index, htaccess
    parser.add_argument("--no-zip", action="store_true", help="Skip creating project .zip archives")
    parser.add_argument("--no-bundle", action="store_true", help="Skip creating project .bundle Git archives")
    parser.add_argument("--no-docs", action="store_true", help="Skip copying unpacked docs/ and .md files")
    parser.add_argument("--copy-root-index", action="store_true", help="Copy engine index.php to the root (default: disabled)")
    parser.add_argument("--copy-htaccess", action="store_true", help="Copy engine .htaccess to the root (default: disabled)")

    # Upload options
    parser.add_argument("--upload", action="store_true", help="Upload built files using FTP_* environment variables (FTPS)")
    parser.add_argument("--plain-ftp", action="store_true", help="Use unencrypted FTP with --upload")
    parser.add_argument("--force-upload", action="store_true", help="Overwrite existing files even if remote file size matches")

    args = parser.parse_args()
    if args.plain_ftp and not args.upload:
        parser.error("--plain-ftp requires --upload")

    output_dir = args.output or (args.workspace / "site-export")

    try:
        paths = build_site(
            workspace=args.workspace,
            output=output_dir,
            fetch=args.fetch,
            projects=args.project,
            include_zip=not args.no_zip,
            include_bundle=not args.no_bundle,
            include_docs=not args.no_docs,
            copy_root_index=args.copy_root_index,
            copy_htaccess=args.copy_htaccess,
        )
        print(f"Build complete ({len(paths)} files): {output_dir}")
        if args.upload:
            upload_files(paths, output_dir, plain_ftp=args.plain_ftp, skip_existing=not args.force_upload)
    except (OSError, RuntimeError, ValueError, ftplib.Error, subprocess.SubprocessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
