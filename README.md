# SimpleMd4PHP

A Markdown site engine for PHP in one file. Put `.md` files next to `index.php` and they are served as HTML pages.

It supports:

- **Traditional Markdown**: headings, emphasis, lists, blockquotes, code, links, images, reference links, inline HTML and HTML blocks.
- **GitHub Flavored Markdown**: fenced code blocks, tables, ~~strikethrough~~ (`~one~` or `~~two~~` tildes), bare URL and email autolinks, task lists, alerts (`> [!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]`, `[!CAUTION]`) and color previews for inline code like `` `#0969da` ``, `` `rgb(9, 105, 218)` `` or `` `hsl(212, 92%, 45%)` ``. You can also turn on newline-as-`<br>`.
- **Markdown Extra**: definition lists, footnotes, abbreviations, `{#id .class}` attributes, and fenced code with attributes.
- **Heading anchors**: every heading gets a GitHub-style id (`## Getting Started` → `#getting-started`, repeated headings get `-1`, `-2` added), so links like `[Install](#install)` or `[API](docs/#auth)` work. Hovering a heading shows a `#` permalink. A `{#custom-id}` on the heading replaces the generated id.
- **Breadcrumbs**: subpages and pages in subfolders automatically get accessible breadcrumbs at the top with links back to parent folders and the main page.
- **ZIP-backed projects**: place `project.zip` beside `index.php`; `/project/` renders its README or index, with folder browsing, source previews, and a ZIP download link. Source files stay inside the ZIP and are never executed or extracted.

## Install

1. Copy `index.php` and `.htaccess` to your web root (or to a subfolder). It needs Apache with `mod_rewrite` and PHP 7.4 or newer.
2. Add your pages:

| URL         | File                                  |
|-------------|---------------------------------------|
| `/`         | `index.md` (or `README.md`)           |
| `/about`    | `about.md`                            |
| `/docs/`    | `docs/index.md` (or `docs/README.md`) |
| `/LICENSE`  | `LICENSE` (plain text, see below)     |
| `/app/privacy` | redirects to `/app/docs/privacy` if only `app/docs/privacy.md` exists |
| not found   | `404.md` (optional)                   |

Images and other static files are served directly. Write relative links like `[About](about)` or `![photo](img/photo.jpg)`.

License files are shown as pages too, in any folder: `LICENSE`, `LICENCE`, `COPYING`, `UNLICENSE` and `NOTICE`, also with a suffix or `.txt` (`LICENSE-MIT`, `LICENSE.txt`). Their text is not parsed as Markdown; it is shown exactly as written. If `LICENSE.md` exists it is used instead. Link to them like `[License](LICENSE)`.

If a page or license file is not in the requested folder, the engine looks in that folder's `docs/` subfolder and redirects there: `/app/privacy` goes to `/app/docs/privacy`, `/app/LICENSE` to `/app/docs/LICENSE`, and `/app/` to `/app/docs/` when the folder has no `index.md` or `README.md`. It is a redirect, so relative links and images inside `docs/` keep working.

## Speed

- Each page is parsed once. The HTML goes into `.cache/` and is rebuilt only when the `.md` file (or `index.php`) changes.
- Responses send an `ETag` and `Last-Modified`, so browsers get a `304 Not Modified` for pages they already have.
- There are no dependencies, no external CSS or JS, and only one file to load. OPcache keeps it compiled.

## Settings

The settings are at the top of `index.php`:

```php
const SITE_NAME = 'SimpleMd4PHP';       // appended to page titles
const SITE_LANG = 'en';
const CACHE_DIR = __DIR__ . '/.cache';  // '' disables the HTML cache
const SITE_BREADCRUMBS = true;          // breadcrumbs to return to parent / main page
const MD_BREAKS = false;                // true: every newline is a <br>
const MD_ANCHORS = true;                // heading ids + "#" permalinks
```

To change the look, edit the `<style>` block in `render_page()`. The page `<title>` comes from the first `# Heading`.

## Project archives and publishing

ZIP browsing needs PHP's **zip extension** (`ZipArchive`). Ordinary Markdown pages keep working without it. Place each ZIP at the site root with its files directly inside it, without an extra enclosing project folder:

| URL | Result |
| --- | --- |
| `/pSMS/` | Render `index.md` or `README.md` from `pSMS.zip`, or list files if neither exists |
| `/pSMS/?files=1` | Browse the archive's root folder |
| `/pSMS/app/` | Browse a folder inside the archive |
| `/pSMS/app/build.gradle.kts` | Preview escaped source text |
| `/pSMS/app/build.gradle.kts?download=1` | Download an individual file |
| `/pSMS.zip` | Download the complete archive |

Relative Markdown links and raster images work inside archives. Text previews are limited to 1 MiB by `ZIP_PREVIEW_LIMIT`; larger and binary files have download links. `ZIP_ENTRY_LIMIT` limits browsing to 100,000 entries. Markdown keeps the engine's existing inline HTML support, so publish archives from trusted projects.

The included Python 3.10+ script is a **single unified builder** that handles:
- **ZIP archives** (`project.zip`) from committed `main`
- **Git bundles** (`project.bundle`) with full commit history for offline clones
- **Unpacked documentation** (`project/docs/` and project `*.md` files)

```powershell
# Build everything (ZIPs, Git bundles, and unpacked docs/) into site-export/:
.\build-site.cmd

# Upload everything to FTP:
.\build-site.cmd --upload --plain-ftp

# Optional flags:
.\build-site.cmd --no-zip        # skip ZIP archives
.\build-site.cmd --no-bundle     # skip Git bundles
.\build-site.cmd --no-docs       # skip unpacked documentation
.\build-site.cmd --no-root-index # do not copy index.php to root
```

It creates `site-export/` containing the workspace's current `README.md` homepage, the current viewer's `index.php` and `.htaccess`, a `snapshots.json` manifest, and one ZIP per repository's **local committed `main`**. The current branch, uncommitted edits, and untracked files do not enter project ZIPs. All Git blobs are included, including files marked `export-ignore`. Symlinks remain archived links; they are never followed by the viewer. Submodules require separate exports and cause the build to fail instead of silently omitting their contents.

Folders without Git or a committed `main` are reported and skipped; their homepage links need separate published pages. Existing files in the output and on the server are not deleted. Use an empty output folder for a clean release, or repeat the same project selection when refreshing one. Do not deploy extracted source code: upload the ZIP-backed build instead.

```powershell
# Refresh origin/main first, without checking out or changing your working branch:
.\build-site.cmd --fetch

# Build selected projects, or choose a separate output directory:
.\build-site.cmd --project pSMS --project pFiles --output D:/website-build
```

`--fetch` requires an `origin` remote with a `main` branch for every selected repository; fetch failures stop the build. Without it, there are no network requests. A build stages all snapshots before replacing output files; `snapshots.json` records the source commit and ZIP SHA-256 for each project.

To upload the build, set `FTP_HOST`, `FTP_USER`, `FTP_PASSWORD`, and `FTP_DIR` in your environment (`FTP_PORT` defaults to `21`), then run:

```powershell
.\build-site.cmd --upload
# For servers that support only plain FTP:
.\build-site.cmd --upload --plain-ftp
```

### Copying unpacked documentation and Markdown files

To copy unpacked `docs/` folders and all `.md` files without bundling them into ZIPs (and without copying `index.php` to root):

```powershell
# Preview what will be copied:
.\copy-docs.cmd --dry-run

# Copy to docs-export/ (or specify --output <dir>):
.\copy-docs.cmd

# Copy and upload directly to FTP:
.\copy-docs.cmd --upload --plain-ftp
```

Uploads use explicit FTPS with certificate verification and encrypted data by default. `FTP_DIR` must already exist. Each completed upload is renamed from a temporary `.uploading` name; the server must support renaming over an existing file. Upload only the generated build files to the website directory. The script never deletes remote files or changes credentials.

Run the offline export and viewer integration tests with Python and PHP on PATH:

```sh
python -m unittest discover -s tests -v
```

Set `PHP_BIN` if PHP is elsewhere, and optionally `PHP_EXT_DIR` for its extension directory. Viewer tests require the zip extension; export tests use only Python's standard library and Git.

## License

MIT
