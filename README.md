# Move & Copy

Move & Copy is a macOS menu bar app for importing photos and videos from a camera, memory card or external drive to your own server over SSH. Preview the destination and choose whether to keep the originals on the card. The app skips verified duplicates and checks every transfer.

[**Download Move & Copy 1.3 for Mac**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.3/Move-and-Copy-1.3.dmg) · [Release notes and checksum](https://github.com/rohanpandula/move-and-copy/releases/tag/v1.3)

**macOS 14+ · Apple silicon and Intel · Signed and notarized**

Use it to send footage to a studio server, add photos to a home library or finish importing a card after a wireless upload. You don’t need to mount a network share on your Mac.

[Server requirements](#server-requirements) · [Setup](#setup) · [First transfer](#first-transfer) · [Settings](#settings) · [Troubleshooting](#troubleshooting) · [Build from source](#build-from-source)

![Move & Copy walkthrough with sample files. Test the server, preview destinations, ignore an SSD, enable Copy only and copy a video with its camera files. After verification, return to the photos without rescanning.](docs/move-and-copy.gif)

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

In v1.3, “Unraid” in a status message refers to the host you chose in **Settings → Server**. The app works with other servers that meet these requirements.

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

FTP Camera Dropbox is a Docker project that sorts both wireless uploads and photos from Move & Copy. The app’s default library name, `FTPDropbox`, is just an example.

For a new installation, follow the [quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart). Set `CAMERA_DATA_SOURCE=/srv/media` in the project’s `.env` before starting Docker. For an existing installation, use the current host path in Move & Copy.

</details>

### 2. Connect your Mac

1. Set up your SSH key and verify the host key in Terminal. This command should print the Python version without prompting for a password. Replace `media-server` with your alias or `user@host`.

   ```sh
   ssh -o BatchMode=yes media-server /usr/bin/python3 --version
   ```

2. Open the DMG, drag **Move & Copy** to **Applications** and launch it. Look for the SD card icon in the menu bar.
3. In **Settings → Server**, enter your SSH host and library path. Leave **Port** blank to use your SSH configuration.
4. In **Folders**, check the destination preview. If your library uses different folder names, enter them here. **Server → Test connection** checks that the app can open both folders without uploading files.
5. In **Drives**, turn on **Ignore** for any connected drives you want to skip. Click **Save**.

When macOS asks, allow **Local Network** to reach your server and **Removable Volumes** to read your card.

## First transfer

Plug in a card or a camera in USB mass storage mode. By default, the app scans automatically and waits for approval. Select **Photos**, **Videos** or **Both**, then open **Show files**. Try **Copy** first to test writing and verification.

| Action | What happens to the originals |
| --- | --- |
| **Copy** | All originals stay on the device. |
| **Move** | After verification, the app removes every selected original, **including verified duplicates** already in the library. |

To hide Move, enable **Settings → Transfers → Copy only**. Keep a separate backup of your library.

**Want the videos first?** Choose **Videos → Copy**, then **Review photos**. You can reopen **Review** while the card stays connected. Use **Scan again** if the files change.

## Settings

Click the gear in the menu bar panel when no scan or transfer is running. **Save** applies changes across all pages. **Cancel** or closing the window discards them.

<img src="docs/folders.png" width="740" alt="Folders settings with editable inbox, sorted library and video folder names, and a preview of the two destination paths.">

| Page | What you can change |
| --- | --- |
| **General** | Open at login, scan at launch or on connection, choose the default media selection, scan the entire drive or only `DCIM` and `PRIVATE`, play a sound and show the receipt in Finder. |
| **Server** | Edit the SSH host, port and library path. Test the connection before saving. |
| **Folders** | Set the photo inbox, sorted library and video folder names. Preview both routes or restore the defaults. |
| **Drives** | Ignore connected drives by name or add a volume or partition UUID. Exclusions survive renaming. Internal disks, disk images and network shares are always skipped. |
| **Transfers** | Hide Move with **Copy only**, ask for an extra confirmation before Move, adjust the sorter wait from 1 to 120 minutes, choose MB/s or MiB/s, and toggle the speed graph and time remaining. |

<details>
<summary>See the transfer controls</summary>

<img src="docs/transfers.png" width="740" alt="Transfers settings showing Copy only, Ask again before Move, the default eight-minute sorter wait, speed units, graph, time remaining and receipts.">

</details>

Changing the server, folder names, scan scope or drive exclusions clears saved reviews. Folder changes leave existing files and the server’s sorter untouched. If you change the video folder, clips in the old folder may be copied again.

<details>
<summary>Optional Lightroom Classic integration</summary>

The **Lightroom** page appears when the separate FTPDropbox plug-in is installed. It shows the current import mode. The DMG doesn’t include the plug-in. Change imports, background previews and camera presets in **Library → Plug-in Extras → FTPDropbox Settings** in Lightroom Classic. Manage XMP writes under **Catalog Settings → Metadata**.

</details>

## How verification works

Move & Copy compares SHA-256 checksums and refuses to overwrite conflicting files.

For photos, the app waits for a byte-for-byte match in the sorted library. The default wait is eight minutes. Before Move removes anything, the app verifies the whole batch on the server and reads the originals again. Keep the device connected until cleanup finishes.

Choose **Receipt** after a transfer or **Settings → Transfers → Show receipts in Finder** for past transfers. Receipts are JSON Lines files in `~/Library/Application Support/Move & Copy/Receipts/`. They contain filenames, paths and hashes. Review them before sharing.

## Troubleshooting

| What happened | What to check |
| --- | --- |
| The drive doesn’t appear | Check **Settings → Drives** and the camera’s USB mode. In **System Settings → Privacy & Security → Files and Folders**, check removable volume access. Choose **Refresh drives** in the menu bar panel. |
| The server check fails | Check **System Settings → Privacy & Security → Local Network**, then retry the SSH command above. Confirm the host path and folder names and select **Test connection**. |
| Photo sorting timed out | Check the receipt, inbox and sorter logs. A rejected file, a slow sorter or a metadata change can prevent verification. The originals stay on the device when sorting times out. |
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
python3 -B tests/gui.py
python3 -B tests/card.py
```

See [Release builds](release/README.md) for Developer ID signing, notarization and DMG packaging.
