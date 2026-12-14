# Move & Copy

Move & Copy is a macOS menu bar app for importing photos and videos to Unraid. Plug in a camera, SD card or external drive, review the files and their destinations, then choose **Copy** or **Move**.

[**Download Move & Copy 1.3 for Mac**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.3/Move-and-Copy-1.3.dmg) · [Release notes and checksum](https://github.com/rohanpandula/move-and-copy/releases/tag/v1.3)

**macOS 14+ · Apple silicon and Intel · Signed and notarized · Python and ExifTool included**

You’ll need SSH access to your server and a running [FTP Camera Dropbox](https://github.com/rohanpandula/FTP-Camera-Dropbox) sorter for photos.

[Setup](#setup) · [First transfer](#first-transfer) · [Settings](#settings) · [Verification](#how-verification-works) · [Troubleshooting](#troubleshooting) · [Build from source](#build-from-source)

![Move & Copy demo with sample media. Test the server, preview folders, ignore an SSD and enable Copy only. Watch the transfer speed as a clip and its camera files copy to Unraid, then review photos without rescanning.](docs/move-and-copy.gif)

## What is FTPDropbox?

**FTPDropbox** is the library folder on your server. [FTP Camera Dropbox](https://github.com/rohanpandula/FTP-Camera-Dropbox) is the Docker project that sorts wireless camera uploads into that library. Move & Copy uses SSH to put files from a connected card into the same library. You can leave the network share unmounted.

| Media | Where it goes by default |
| --- | --- |
| Photos | Move & Copy uploads new photos to `incoming/`. The sorter organizes them by date and type under `sorted/YYYY-MM-DD/{raw,jpg,heif}/`. |
| Videos | Clips go straight to `sorted/YYYY-MM-DD/video/` by recording date, bypassing the photo inbox. |
| Camera files | Recognized companions such as Sony XML files and thumbnails go beside their clip. Embedded metadata stays in the video. |

## Setup

### 1. Prepare the server

Already running the sorter with SSH access? [Connect your Mac](#2-connect-your-mac).

The server needs Python 3.11+ at `/usr/bin/python3` and a filesystem that supports atomic renames without overwriting existing files.

1. Follow the [FTP Camera Dropbox quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart). For a new installation, set `CAMERA_DATA_SOURCE=/mnt/user/FTPDropbox` in the server’s `.env` before starting Docker, or choose your own absolute host path. Changing this setting on an existing installation won’t migrate your files.
2. Give the transfer account read and write access to `incoming/` and `sorted/`. Use a dedicated account if possible. For root SSH sessions, the helper uses `setpriv` to run as `nobody:users`.
3. Set up SSH key access from your Mac. Verify the host key in Terminal on your first connection. Then run the following command with your SSH alias or `user@host` in place of `camera-nas`. It should print the server’s Python version without asking for a password.

   ```sh
   ssh -o BatchMode=yes camera-nas /usr/bin/python3 --version
   ```

### 2. Connect your Mac

1. Open the DMG, drag **Move & Copy** into **Applications** and launch it. Look for the SD card icon in the menu bar.
2. In **Settings → Server**, enter your SSH host and the library’s full path **on the server**, such as `/mnt/user/FTPDropbox`. Leave **Port** blank to use your SSH configuration.
3. Check the destination preview in **Folders**. Choose **Server → Test connection** to check both folders before saving. This test reads the folders without uploading files.
4. In **Drives**, turn on **Ignore** for any connected SSD or other storage you want to skip. Click **Save**.

When macOS asks, allow **Local Network** to reach the server and **Removable Volumes** to read the card.

## First transfer

Connect a card or a camera in USB mass storage mode. The app scans automatically by default and waits for your approval before transferring files. Choose **Photos**, **Videos** or **Both**. Open **Show files** to check the selection, destination folders and matched camera files. Start with **Copy** to try the workflow while keeping your originals.

| Action | New files | Verified duplicates | Originals on the device |
| --- | --- | --- | --- |
| **Copy** | Upload and verify | Skip the upload | Keep all |
| **Move** | Upload and verify | Skip the upload | Remove all selected originals after the entire batch passes verification, including duplicates |

Keep a separate backup of your library. To hide the Move button, turn on **Settings → Transfers → Copy only**.

**Want to copy videos first?** Choose **Videos → Copy**, then **Review photos** when the transfer finishes. You can also reopen **Review** from the menu bar while the device stays connected. If you add or change files on the card, choose **Scan again**.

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

**Changing folders** affects future transfers. Match the inbox and sorted names to the server configuration. The app leaves existing files and the sorter untouched. Changing the video folder can cause clips in the old folder to be copied again. Changing the server, folders, scan scope or drive exclusions clears saved reviews. Changing the speed display keeps them.

The **Lightroom** sidebar item requires the FTPDropbox plug-in for Lightroom Classic, which the DMG doesn’t include. Open it to see the current import mode. Change imports, background previews and camera presets in **Library → Plug-in Extras → FTPDropbox Settings** in Lightroom Classic. Manage XMP writes under **Catalog Settings → Metadata**.

## How verification works

Move & Copy compares SHA-256 hashes and refuses to overwrite conflicting files. A video match also requires a matching filename. If an existing clip is missing a recognized companion file, the app can add it without uploading the clip again.

For photos, the app waits for a byte-for-byte match in the sorted library. The default wait is eight minutes. Before Move removes anything, the app verifies the whole batch on the server and reads the originals again. Keep the device connected until cleanup finishes.

Choose **Receipt** after a transfer or **Settings → Transfers → Show receipts in Finder** for past transfers. Receipts are JSON Lines files in `~/Library/Application Support/Move & Copy/Receipts/`. They contain filenames, paths and hashes. Review them before sharing.

## Troubleshooting

| What happened | What to check |
| --- | --- |
| The drive doesn’t appear | Check **Settings → Drives** and the camera’s USB mode. In **System Settings → Privacy & Security → Files and Folders**, check removable volume access. Choose **Refresh drives** in the menu bar panel. |
| The server check fails | Check **System Settings → Privacy & Security → Local Network**, then retry the SSH command above. Confirm the host path and folder names and select **Test connection**. |
| Photo sorting timed out | Check the receipt, `incoming/` and `quarantine/`. A slow sorter, a rejected file or a metadata change can prevent verification. The originals stay on the device when sorting times out. |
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
