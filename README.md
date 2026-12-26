# Move & Copy

A macOS menu bar app that imports photos and videos from camera cards and external drives to your server over SSH. It checks what is already on the server, copies only what is missing, and verifies every file with SHA-256 before marking it complete.

[**Download Move & Copy 1.8**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.8/Move-and-Copy-1.8.dmg) · [Release notes](https://github.com/rohanpandula/move-and-copy/releases/tag/v1.8) · [SHA-256](https://github.com/rohanpandula/move-and-copy/releases/download/v1.8/Move-and-Copy-1.8.dmg.sha256)

macOS 14+ · Apple silicon and Intel · Signed and notarized · Python and ExifTool bundled

![Walkthrough of Move & Copy 1.5 with a sample card: reviewing matches, testing the server, setting folders, ignoring an SSD, and watching copy speed, verification, and card ejection.](docs/move-and-copy.gif)

---

## What it does

- **Skips duplicates, even after Wi-Fi uploads.** Photos match by content anywhere in `sorted/`, even if renamed. Videos match by content and filename, and missing camera sidecars (like Sony XML or thumbnails) can be added without re-uploading the clip.
- **Groups multi-slot cameras and shows camera names.** Dual-slot USB cameras appear as one combined device labeled by camera model (such as Sony α7R VI or Nikon Zf) instead of raw volume names like `Untitled`, and ejecting unmounts all slots together.
- **Routes videos and photos separately.** Videos go straight into dated folders. Photos go into an inbox for a server-side sorter.
- **Protects originals.** Move is the default action (switchable to Copy under **Settings → Transfers**, or locked with **Copy only**). Move deletes selected originals only after the whole batch passes SHA-256 verification on the server.
- **Runs in the menu bar.** Live percentage progress, pause/error states, and a right-click quick menu keep transfers out of your way.

| Media | Server path | Notes |
| --- | --- | --- |
| Videos | `sorted/YYYY-MM-DD/video/` | Written directly by recording date with matched sidecars. No sorter needed. |
| Photos | `incoming/` → `sorted/YYYY-MM-DD/{raw,jpg,heif}/` | A sorter on the server must move files from `incoming/` without altering their bytes. |
| Both | Each follows its own route | Move waits until every selected photo and video passes verification. |

## Setup

### Requirements

On your Mac, you only need the app (Python 3.14.11 and ExifTool 13.68 are inside the bundle). On your Linux server or NAS, you need:

- SSH with key-based login and command execution (an SFTP-only account or mounted share is not enough).
- Python 3.11+ at `/usr/bin/python3`.
- Two writable folders on the same filesystem inside your library path: `incoming/` and `sorted/` by default. Both must exist even for video-only imports.

<details>
<summary>Filesystem and account details for server admins</summary>

The remote helper needs directory locking (`flock`), file and directory `fsync`, and atomic no-replace renames (`renameat2` on Linux, `renameatx_np` on macOS). It rejects symlinks and nested mounts inside destination paths.

Use a dedicated SSH account scoped to the library when possible. If you connect as `root`, the app drops privileges via `/usr/bin/setpriv` to `nobody:users`, so that user and group need read/write access to the library.

</details>

### 1. Prepare the library on your server

The examples below use `media-server` as the SSH alias and `/srv/media` as the library path. Swap in your own values.

```sh
mkdir -p /srv/media/incoming /srv/media/sorted
```

If you only import videos, skip to step 2.

If you import photos, point a sorter at `incoming/` so it moves files into `sorted/YYYY-MM-DD/` under `raw/`, `jpg/`, or `heif/` without modifying them. You can use your own script or [FTP Camera Dropbox](https://github.com/rohanpandula/FTP-Camera-Dropbox).

<details>
<summary>Setting up FTP Camera Dropbox (Docker)</summary>

FTP Camera Dropbox sorts both wireless camera uploads and files dropped in by Move & Copy.

For a new install, follow the [quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart) and set `CAMERA_DATA_SOURCE=/srv/media` in `.env` before starting Docker. For an existing install, enter its current host path in Move & Copy.

</details>

### 2. Configure the Mac app

1. Confirm passwordless SSH access and Python in Terminal (accepting the host key if prompted):

   ```sh
   ssh -o BatchMode=yes media-server /usr/bin/python3 --version
   ```

2. Open the DMG, drag **Move & Copy** to **Applications**, and launch it. An SD card icon appears in the menu bar.
3. Open **Settings → Server** and enter your SSH host and library path. Leave **Port** blank to use your SSH config.
4. Check **Settings → Folders** if your library uses custom folder names, then click **Server → Test connection**.
5. Under **Settings → Drives**, ignore any connected drives you never want scanned. Click **Save**.

Allow **Local Network** and **Removable Volumes** when macOS asks.

## Using Move & Copy

1. **Connect a card, camera, or external drive.** Put cameras in USB mass storage mode. Multi-slot USB cameras are grouped under the camera name. Move & Copy scans automatically by default and waits for you to confirm. Idle drives show used/total space and an inline eject button for eligible camera cards, and cleared or empty cards stay ready as **Scan** instead of caching an empty review.
2. **Review the selection.** **Both** (Photos + Videos) is selected by default; switch to **Photos** or **Videos** anytime. The panel shows server free space (and warns if space drops under 10 GB of headroom or if capture dates are in the future). Open **Review → Show files** to filter by **All**, **New**, or **On server**, check file sizes, or reveal source files in Finder. When everything already appears to match, the primary button reads **Verify & Clear** (Move) or **Verify** (Copy).
3. **Start the transfer.** Click **Move** (the default primary button) to verify on the server and clear selected originals, or open the arrow beside it to choose **Copy · Keep originals**. You can switch the default back to Copy or lock Copy-only mode under **Settings → Transfers**.
4. **Follow progress.** The menu bar icon shows live percentage, pause, and error states. Inside the panel, a stepper tracks **Copy → Sort → Verify → Clear** alongside consistent GB and `File X of Y` progress, remaining copy time, and a p90-scaled speed graph with **Avg** and **Peak** above it. Use **Stop** and **Hide** directly in the footer, or **Show Details** for throughput bottleneck (`Card-limited` or `Network-limited`), backup, and Lightroom status.
5. **Disconnect safely.** When complete, the panel reports total bytes copied, elapsed time, and an **Open Folder** shortcut when the server share is mounted locally. Single-card and multi-slot USB camera cards (including companion volumes like `PMHOME`) eject automatically after a full import with no skipped files; partial imports stay mounted.

To grab videos first, choose **Videos → Move** (or **Copy**), then **Review photos**. The remaining photos stay ready without rescanning while the card remains mounted.

> [!WARNING]
> **Move deletes every selected original, including files that were already on the server.** Verification must pass for the entire batch first, but Move & Copy does not create or wait for a separate backup. Use **Copy** to keep originals until your backup finishes, or disable Move under **Settings → Transfers → Copy only**.

### Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| `Return` | Start the default action (Move or Copy) on the review screen |
| `Space` | Pause or resume after the current file |
| `⌘R` | Rescan the connected card |
| `Esc` | Hide the panel |
| `⌘,` | Open Settings (or read-only history during a transfer) |
| `⌘W` | Close the Settings window |

Right-click the menu bar icon for quick access to connected drives, **Recent Imports**, **Library Health**, **Prepare for Laptop**, and **Settings**.

## How it stays fast and safe

Scans and transfers are designed to keep your Mac and server busy without cutting corners on integrity.

- Hardware-accelerated SHA-256 runs directly through Apple CommonCrypto inside `MediaWorker` (5.7x faster single-thread hashing than Python's software `_sha2` fallback), keeping 10GbE and CFexpress transfers I/O-bound instead of CPU-bound.
- Scans read TIFF, ARW, NEF, DNG, CR2, JPEG, and RAF headers directly in Python across 4 threads and fall back to a parallel pool of persistent ExifTool workers (`-fast`, safe for CR3/HEIC/HEIF/HIF) for everything else. Server discovery runs over a single SSH session with `os.scandir` indexing.
- Same-size collisions go through a 192 KB partial-hash pre-filter (start, middle, and end) simultaneously on your Mac (4 threads) and server (8 threads), using O(N) indexed lookups instead of per-file sorting. Remaining candidates are verified with full SHA-256 and cached on the server in a per-library WAL-mode SQLite cache (private `0700` dir, 30-day TTL, lock-safe recovery, 64-hex validation). Tiered cold-index deduplication (`cold-index.json`) also lets archived files match without scanning cold storage.
- Uploads stream in double-buffered 4 MB chunks with `F_NOCACHE` on large files over SSH (`Compression=no`, hardware AES-GCM preferred). Byte-aware scheduling assigns largest files first across 2 to 4 parallel SSH channels on fast links. The server hashes bytes on arrival, `fsync`s the temp file, and publishes atomically without overwriting existing files.
- Photo sorting uses exponential backoff polling (0.25 s up to 3 s) on changed folders in `sorted/`, snapshots pre-existing `quarantine/` entries before uploading to avoid false alarms, and verifies newly sorted files once with authoritative `sync=True` disk reads and `fsync` on Linux.
- Before Move removes any original, Move & Copy verifies the full batch on the server (with `fsync` on Linux) while simultaneously re-reading originals from the card with `F_NOCACHE` and a 3-buffer read-ahead queue. To avoid redundant full card re-reads on repeat visits, Move can reuse local receipts and optional portable per-card manifests (`.move-copy-manifest.json`, written on Copy and pruned or deleted on Move) after checking them against live server hashes and live 192 KB quick hashes. An optional **Fast Move for already-uploaded videos (FTP)** toggle verifies camera-FTP'd clips with live 192 KB quick hashes against the server copy, and another toggle lets you skip the second post-upload re-read on Move while keeping full upload and server SHA-256 verification. Each removal claims the file inside an exFAT-safe staging folder and rechecks the server copy before unlinking.

Every transfer writes a JSON Lines receipt to `~/Library/Application Support/Move & Copy/Receipts/` containing filenames, paths, hashes, copied bytes, and elapsed time. Review receipts before sharing them.

## Prepare for Laptop

Package a single Lightroom Classic shoot into a verified local ZIP with its edits, cached previews, and optional Smart Previews. Original photos stay untouched, and this works without the FTPDropbox plug-in.

1. In Lightroom Classic, select the photos and choose **File → Export as Catalog**. Check **Include available previews** and uncheck **Export negative files**. Check **Build / Include Smart Previews** for offline editing.
2. In Move & Copy, choose **More → Prepare for Laptop → Choose Exported Catalog** and pick the `.lrcat` file. Review the photo count, size, and preview coverage, then click **Create ZIP**.
3. Click **Show in Finder**, copy the ZIP to your laptop, unzip it on local storage, and open the exported `.lrcat` beside its previews. Keep it separate until you are ready to bring edits back.

For repeat exports, turn on **Settings → Laptop → Automatically package Lightroom exports** and export each shoot into its own folder inside `~/Pictures/Move & Copy/Exports/`. Move & Copy checks every 30 seconds for stable exports and writes verified ZIPs to `~/Pictures/Move & Copy/Packages/`. Nothing is sent to another computer.

Tested with Lightroom Classic 16.0.1 on macOS. Preview caching on a second machine can cause Lightroom to rebuild previews; if any are missing, build Standard previews in Lightroom before exporting again. Treat the ZIP as private, since it contains previews, edits, and catalog metadata.

## Settings

Click the gear icon or press `⌘,`. **Save** applies changes across all pages; **Cancel** or closing discards them. While a scan or transfer is running, you can still open **Recent Imports**, **Library Health**, and **Laptop** while configuration pages stay read-only.

<img src="docs/folders.png" width="740" alt="Folders settings showing editable inbox, sorted library, and video folder names with a path preview.">

| Page | Controls |
| --- | --- |
| Laptop | Inspect and package a Lightroom export, or watch the local Exports folder (off by default). |
| General | Open at login, scan at launch or on connect, default media selection, full drive vs `DCIM` and `PRIVATE`, auto-eject for eligible cards, completion sound, and revealing receipts. |
| Server | SSH host, optional port, library path, and connection test. |
| Folders | Photo inbox, sorted library, and video folder names with live path previews. |
| Drives | Ignore connected drives by name or add a volume/partition UUID. Exclusions survive renames. Internal disks, disk images, and network shares are always skipped. |
| Transfers | **Copy only**, **Default action is Move**, Move confirmation prompt, optional second-pass re-read on Move, **Fast Move for already-uploaded videos (FTP)**, **Write portable import manifest on cards**, sorter wait (1 to 120 minutes), MB/s or MiB/s, speed graph, ETA, and receipts folder. |

<details>
<summary>Transfer settings screenshot</summary>

<img src="docs/transfers.png" width="740" alt="Transfers settings showing Copy only, Move confirmation, sorter wait, speed units, graph, time remaining, and receipts.">

</details>

Changing the server, folders, scan scope, or drive exclusions clears saved reviews. Changing folder names does not move existing files or reconfigure your server sorter; changing the video folder can cause clips in the old folder to be copied again.

**Recent Imports** shows the last 50 receipts on this Mac with file count, bytes copied, and duration. **Library Health** displays catalog and backup status when paired with a compatible integration.

<details>
<summary>Optional Lightroom Classic and backup integration</summary>

The public release includes the Mac controls only. The FTPDropbox Lightroom Classic plug-in and backup adapter are separate projects and are not included; installing a photo sorter alone will not enable these panels.

With the plug-in installed and matched to the same server and folder settings, **Settings → Lightroom** lets you pick a preset per camera, set preview size, toggle ready notifications, and configure library health checks (preview repair, TIFF retry, background SHA-256 replacement checks, and Telegram alerts). Presets apply only to new RAW files without saved edits, and turning off preparation for a transfer skips newly copied photos.

**Ready to edit** means Lightroom has imported the photos and confirmed JPEG previews via the SDK (separate from Adobe's **Build Standard-Sized Previews** command). Manage automatic imports under **Library → Plug-in Extras → FTPDropbox Settings** and XMP writes under **Catalog Settings → Metadata**.

</details>

## Troubleshooting

| Issue | What to check |
| --- | --- |
| Drive does not appear | Check **Settings → Drives**, the camera's USB mode, and **System Settings → Privacy & Security → Files and Folders**. Try **More → Refresh drives**. |
| Server test fails | Check **System Settings → Privacy & Security → Local Network**, run the SSH command from Setup, confirm the library path and folder names, then click **Test connection**. |
| Photo sorting failed or timed out | If the sorter moved a file to `quarantine/`, Move & Copy stops immediately and names it. Otherwise inspect the receipt, `incoming/`, and sorter logs for slow sorting or byte changes. Originals remain on the card. |
| Files left behind after Move | Check skipped files before formatting. Unselected media, unsupported formats, and shared camera databases stay on the card. |
| Cleanup was interrupted | Keep the card mounted and inspect the receipt plus any `MC-Recovery-…` folder before retrying. |

## Build from source

Use a clean checkout with Xcode. The build downloads and verifies the [pinned runtime packages](src/THIRD_PARTY.md) and bundles them inside the app without running the Python installer.

```sh
zsh src/build.sh
zsh tests/runtime.sh
```

The remaining suites require Python 3.11+ and FFmpeg. The GUI test uses a temporary library and the card test mounts a disposable exFAT disk image.

```sh
python3 -B tests/run.py
python3 -B tests/portable.py
python3 -B tests/gui.py
python3 -B tests/card.py
```

For Developer ID signing, notarization, and DMG packaging, see [release/README.md](release/README.md).
