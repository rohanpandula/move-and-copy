# Move & Copy

Import photos and videos from a camera, card or external drive to your own server from the macOS menu bar. Move & Copy shows what’s already there, copies only what’s missing and verifies the files on the server.

[**Download Move & Copy 1.6 for Mac**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.6/Move-and-Copy-1.6.dmg) · [Release notes](https://github.com/rohanpandula/move-and-copy/releases/tag/v1.6) · [SHA-256 checksum](https://github.com/rohanpandula/move-and-copy/releases/download/v1.6/Move-and-Copy-1.6.dmg.sha256)

**macOS 14+ · Apple silicon and Intel · Signed and notarized**

The Mac app includes Python and ExifTool. You’ll need a server with SSH and Python 3.11+. For photos, you’ll also need a sorter on the server. Videos go straight to dated folders.

[Server requirements](#server-requirements) · [Setup](#setup) · [First transfer](#first-transfer) · [Prepare for Laptop](#prepare-for-laptop) · [Settings](#settings) · [Troubleshooting](#troubleshooting) · [Build from source](#build-from-source)

![Move & Copy 1.5 walkthrough with a sample card. Review 16 matches and 10 new items, test the server, set destinations, ignore an SSD, then watch the copy speed, verification and card ejection.](docs/move-and-copy.gif)

## Where your files go

| What you’re importing | How it works |
| --- | --- |
| **Videos** | Clips go directly to `sorted/YYYY-MM-DD/video/` by recording date. Matched files such as Sony XML and thumbnails travel with the clip. No photo sorter is needed. |
| **Photos** | New photos go to `incoming/`. A sorter on your server must move them into `sorted/YYYY-MM-DD/` under `raw/`, `jpg/` or `heif/` without changing their contents. |
| **Both** | Each file follows its own route. Move waits for the entire batch to pass verification before removing any originals. |

Already uploaded some shots over Wi-Fi? The app recognizes matching photos in the sorted library even if they’ve been renamed. For video, the filename must also match. Missing camera files can be added without uploading the clip again.

## Server requirements

You can use a Linux server or a compatible NAS. Move & Copy runs a small helper over SSH, so it needs more access than a mounted share or an SFTP-only account provides.

- **SSH** with key-based login, permission to run commands and read/write access to the library.
- **Python 3.11+** at `/usr/bin/python3` on the server. The Mac app includes its own Python and ExifTool.
- **Two folders** inside the library, named `incoming/` and `sorted/` by default. Both must exist on the same filesystem as the library root, even for video-only transfers.

<details>
<summary>Filesystem and account details for server administrators</summary>

The helper needs directory locking, file and directory syncing, and an atomic rename that refuses to replace an existing file. It uses `renameat2` on Linux and `renameatx_np` on macOS. The helper rejects symlinks and nested mounts along destination folder paths.

Prefer a dedicated account with access limited to the library. For a root SSH login, the app invokes `/usr/bin/setpriv` to run the helper as `nobody:users`. That account needs access to the library.

</details>

## Setup

### 1. Choose a library on the server

The examples use `media-server` as the SSH alias and `/srv/media` as the library. Substitute your own values. Use the path as it appears on the server.

For a new library, run this on the server with an account that can write there.

```sh
mkdir -p /srv/media/incoming /srv/media/sorted
```

**Videos only?** [Connect your Mac](#2-connect-your-mac) and choose **Videos** when you import.

**Importing photos?** Configure your sorter to watch the inbox. For example, it could move `incoming/DSC01234.ARW` to `sorted/2026-12-06/raw/DSC01234.ARW`. Use your own automation or [FTP Camera Dropbox](https://github.com/rohanpandula/FTP-Camera-Dropbox).

<details>
<summary>Need a photo sorter? Set up FTP Camera Dropbox</summary>

FTP Camera Dropbox is a Docker project that sorts both wireless uploads and photos from Move & Copy.

For a new installation, follow the [quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart). Set `CAMERA_DATA_SOURCE=/srv/media` in the project’s `.env` before starting Docker. For an existing installation, use the current host path in Move & Copy.

</details>

### 2. Connect your Mac

1. Set up your SSH key and verify the host key in Terminal. This command should print the Python version without prompting for a password. Replace `media-server` with your alias or `user@host`.

   ```sh
   ssh -o BatchMode=yes media-server /usr/bin/python3 --version
   ```

2. Open the DMG, drag **Move & Copy** to **Applications** and launch it. Look for the SD card icon in the menu bar.
3. In **Settings → Server**, enter your SSH host and library path. Leave **Port** blank to use your SSH configuration. If you enter `alex@media-server` and port `2222`, the app shows `media-server:2222` when you review and transfer files.
4. In **Folders**, check the destination preview. If your library uses different folder names, enter them here. **Server → Test connection** checks that the app can open both folders without uploading files.
5. In **Drives**, turn on **Ignore** for any connected drives you want to skip. Click **Save**.

When macOS asks, allow **Local Network** to reach your server and **Removable Volumes** to read your card.

## First transfer

1. **Connect your camera or card.** Use USB mass storage mode for a camera. By default, Move & Copy scans automatically and waits for your approval. Connected drives in the panel show used/total space and an inline eject button for eligible camera cards. Right-click the menu bar icon for quick access to connected drives, history, health, and settings.
2. **Choose Photos, Videos or Both.** The filmstrip helps you identify the card. Check how many items are new, how many already match your library, and how much free space remains on the server (Move & Copy warns when free space is tight or when capture dates look ahead of your Mac’s clock). Open **Review** to check destinations and **Show files** to filter by **All**, **New**, or **On server**, see per-file sizes, or reveal source files in Finder. When everything already matches, Move & Copy notes that the selection is verified and safe to format in camera.
3. **Choose Copy** (or press `Return`) to keep your originals. If everything already matches, the button reads **Verify** and rechecks the server copies. To remove originals after verification, open the arrow next to the button and choose **Move**. Press `⌘R` to rescan or `Esc` to hide the panel.
4. **Watch the transfer.** The menu bar icon shows live percentage progress and pause/error state even when the panel is hidden. Inside the panel, a pipeline bar tracks **Copy → Sort → Verify → Cleanup** alongside file counts, sorter progress, remaining time, and a speed graph with peak speed and a **Card-limited** / **Network-limited** indicator. Press `Space` (or click pause) to pause after the current file. Open **Show Details** to see the current filename or stop before cleanup begins.
5. **Wait for Safe to disconnect** or eject the device in Finder. On completion, the summary shows total volume copied, elapsed time, and an **Open Folder** shortcut when your server share is mounted locally. Automatic ejection applies to single-volume removable camera cards with a `DCIM` folder after a full import with no skipped files. Partial imports stay mounted.

> [!WARNING]
> **Move removes every selected original, including files that were already on the server.** The entire batch must pass verification first. Move & Copy doesn’t create a separate backup or wait for one. To keep originals until your backup finishes, use **Copy**. You can hide Move in **Settings → Transfers → Copy only**.

**Want the videos first?** Choose **Videos → Copy**, then **Review photos**. You can return to the remaining photos without rescanning while the card stays connected. Choose **Scan again** if the files change.

## Prepare for Laptop

Take one Lightroom Classic shoot with you. Move & Copy 1.6 checks an exported catalog and puts it in a local ZIP with its edits, cached previews and any Smart Previews you included. The original photos stay where they are. This feature works without the FTPDropbox plug-in.

1. In Lightroom Classic, select the photos and choose **File → Export as Catalog**. Check **Include available previews** and uncheck **Export negative files**. For offline editing, also check **Build / Include Smart Previews**.
2. In Move & Copy, choose **More → Prepare for Laptop → Choose Exported Catalog**. Pick the exported `.lrcat` file. Review the photo count, size and preview coverage, then click **Create ZIP**.
3. When the ZIP is verified, click **Show in Finder**. Copy the ZIP to the laptop and unzip it on local storage. Open the exported `.lrcat` with its previews beside it. Keep this catalog separate until you decide how to bring edits back.

**For repeat exports**, turn on **Settings → Laptop → Automatically package Lightroom exports** and click **Save**. In Lightroom, export each shoot under a unique name inside `~/Pictures/Move & Copy/Exports/`. Leave Move & Copy running. It checks for stable exports every 30 seconds and writes verified ZIPs to `~/Pictures/Move & Copy/Packages/`. It never sends them to another computer.

The feature was tested with Lightroom Classic 16.0.1 on macOS. Verification checks the archive against the exported files. Lightroom may rebuild previews on another computer. If any are missing, build Standard previews in Lightroom and export the shoot again. The ZIP contains photos in preview form, edits and catalog metadata. Treat it as private.

## Settings

Click the gear in the menu bar panel (or press `⌘,`) to open Settings. **Save** applies changes across all pages; **Cancel** or closing the window discards them. While a scan or transfer is running, you can still open **Recent Imports**, **Library Health**, and **Laptop** while configuration pages stay read-only.

<img src="docs/folders.png" width="740" alt="Folders settings with editable inbox, sorted library and video folder names, and a preview of the two destination paths.">

| Page | What you can change |
| --- | --- |
| **Laptop** | Inspect and package a Lightroom export, or watch the local Exports folder. Automatic packaging is off by default. |
| **General** | Open at login, scan at launch or on connection, choose the default media selection, scan the entire drive or only `DCIM` and `PRIVATE`, eject eligible cards after a full import, play a sound and show the receipt in Finder. |
| **Server** | Edit the SSH host, port and library path. Test the connection before saving. |
| **Folders** | Set the photo inbox, sorted library and video folder names. Preview both routes or restore the defaults. |
| **Drives** | Ignore connected drives by name or add a volume or partition UUID. Exclusions survive renaming. Internal disks, disk images and network shares are always skipped. |
| **Transfers** | Hide Move with **Copy only**, ask for an extra confirmation before Move, adjust the sorter wait from 1 to 120 minutes, choose MB/s or MiB/s, and toggle the speed graph and time remaining. |

<details>
<summary>See the transfer controls</summary>

<img src="docs/transfers.png" width="740" alt="Transfers settings showing Copy only, Ask again before Move, the default eight-minute sorter wait, speed units, graph, time remaining and receipts.">

</details>

Changing the server, folder names, scan scope or drive exclusions clears saved reviews. Folder changes leave existing files and the server’s sorter untouched. If you change the video folder, clips in the old folder may be copied again.

**Recent Imports** shows up to 50 receipts from this Mac, including file count, bytes copied, and transfer duration. **Library Health** can show catalog and backup status when a separate integration is configured.

<details>
<summary>Optional Lightroom Classic and backup integrations</summary>

The public download and source tree include the Mac controls. The FTPDropbox Lightroom Classic plug-in and backup adapter are separate and aren’t included. Installing a photo sorter alone won’t enable these features.

With the plug-in installed, **Settings → Lightroom** shows the import mode. When its server and folders match your library, you can choose a preset for each camera, set a preview size and turn on notifications. Presets apply to new RAW files without saved edits. Turning off preparation for a transfer skips newly copied photos. Wireless uploads follow their own settings.

**Ready to edit** means Lightroom has added the photos to the catalog and confirmed their previews. The plug-in requests JPEG previews through the Lightroom SDK. Adobe’s **Build Standard-Sized Previews** command is a separate operation.

In Lightroom Classic, manage automatic imports under **Library → Plug-in Extras → FTPDropbox Settings** and XMP writes under **Catalog Settings → Metadata**.

</details>

## How verification works

Move & Copy compares SHA-256 checksums and refuses to overwrite conflicting files.

- **Fast duplicate detection without shortcuts on safety:** Scans share a single SSH session, extract capture dates with a parallel pool of persistent ExifTool workers (`-fast`), and index the library with `os.scandir`. When files share a byte size (common with RAW files), Move & Copy runs a 192 KB partial-hash pre-filter (start, middle, and end) concurrently on your Mac and server to reject non-matches immediately, then verifies every actual match with full SHA-256 across parallel server threads.
- **High-throughput transfers:** Files stream in double-buffered 4 MB chunks over SSH (`Compression=no`, hardware AES-GCM preferred), with two concurrent SSH channels for batches of four or more files. The server hashes bytes as they arrive, `fsync`s the staged file, and publishes atomically with `renameat2`/`renameatx_np` (`RENAME_NOREPLACE`/`RENAME_EXCL`).
- **Sorting and final verification:** For photos, Move & Copy polls changed folders in `sorted/` for a byte-for-byte match (default wait: eight minutes) and fails immediately if the sorter moves a file into `quarantine/`. Before Move removes anything, Move & Copy verifies the entire batch on the server (with `fsync` on Linux) while simultaneously re-reading originals on the card with `F_NOCACHE` to bypass macOS RAM cache, then verifies server copies again before unlinking via an exFAT-safe staging folder. Keep the device connected until cleanup finishes.

Choose **Receipt** after a transfer or **Settings → Transfers → Show receipts in Finder** for past transfers. Receipts are JSON Lines files in `~/Library/Application Support/Move & Copy/Receipts/`. They contain filenames, paths, hashes, copied bytes, and duration. Review them before sharing.

## Troubleshooting

| What happened | What to check |
| --- | --- |
| The drive doesn’t appear | Check **Settings → Drives** and the camera’s USB mode. In **System Settings → Privacy & Security → Files and Folders**, check removable volume access. Choose **More → Refresh drives** in the menu bar panel. |
| The server check fails | Check **System Settings → Privacy & Security → Local Network**, then retry the SSH command above. Confirm the host path and folder names and select **Test connection**. |
| Photo sorting timed out | Check the receipt, inbox and sorter logs. A rejected file moved to `quarantine/` fails immediately with the filename; a slow sorter or metadata change can still trigger a timeout. Originals stay on the device when sorting fails or times out. |
| Some files remain after Move | Review skipped files before formatting the card. Unselected media, unsupported formats and shared camera databases can remain. |
| Cleanup was interrupted | Keep the card intact. Some originals may already have been removed. Check the receipt and any `MC-Recovery-…` directory before retrying. |

## Build from source

For contributors, use a clean checkout and Xcode. The build downloads and verifies the [pinned runtime packages](src/THIRD_PARTY.md) and embeds them in the app. It does not run the Python installer.

```sh
zsh src/build.sh
zsh tests/runtime.sh
```

The remaining tests use a development Python 3.11+ and FFmpeg to generate disposable media. The GUI test uses a temporary library, and the card test mounts a temporary exFAT disk image.

```sh
python3 -B tests/run.py
python3 -B tests/portable.py
python3 -B tests/gui.py
python3 -B tests/card.py
```

See [Release builds](release/README.md) for Developer ID signing, notarization and DMG packaging.
