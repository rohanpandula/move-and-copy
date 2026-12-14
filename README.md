# Move & Copy

A macOS menu bar app for moving camera media to Unraid. Plug in a card, choose photos or videos, and see where each file will land. Copy a video first and return to the photos without scanning the card again.

[**Download the Mac DMG**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.3/Move-and-Copy-1.3.dmg) · [Release notes](https://github.com/rohanpandula/move-and-copy/releases/latest) · [Setup](#setup) · [Settings](#settings) · [How verification works](#how-verification-works) · [Build from source](#build-from-source)

**macOS 14+ · Apple silicon and Intel**

Python and ExifTool are included. You can install the app by dragging it to Applications.

![Move & Copy selects Videos, copies a clip and two camera files, verifies all three on Unraid, and opens Review photos.](docs/move-and-copy.gif)

## What is FTPDropbox?

[**FTP Camera Dropbox**](https://github.com/rohanpandula/FTP-Camera-Dropbox) is the companion Docker project that runs on your server. It accepts wireless camera uploads, validates photos, sorts them by capture date and file type, and puts files that fail validation in `quarantine/`.

**FTPDropbox** is the shared library folder on that server. Move & Copy gives you a second way to fill the same library from a USB camera or card reader. It uses SSH, so the Mac can transfer files without mounting a network drive.

| From your card | Default destination |
| --- | --- |
| Photos | Move & Copy uploads to `incoming/`. The sorter places each photo in `sorted/YYYY-MM-DD/raw/`, `jpg/` or `heif/`. |
| Videos | Move & Copy writes directly to `sorted/YYYY-MM-DD/video/` using the recording date. |
| Recognized camera files | Sony XML, thumbnails and other matched files travel with the clip. |

## Setup

### On your Mac

1. Open the [latest DMG](https://github.com/rohanpandula/move-and-copy/releases/latest), drag **Move & Copy** into **Applications**, and open the app. Look for the SD card in your menu bar.
2. In **Server**, enter your SSH alias or `user@host` and the absolute path of the library on the server. Leave the port empty to use your SSH configuration. Choose **Test connection** to check the unsaved settings without uploading files.
3. Open **Drives** and turn on **Ignore** for each connected drive you want to skip.
4. Choose **Save**. The app checks connected media and asks before copying or moving anything.

Allow **Local Network** for Move & Copy to reach your server and **Removable Volumes** to read your card when macOS asks. If either was declined, review **System Settings → Privacy & Security → Local Network** or **Files and Folders**. Then try **Check server** or **Refresh drives** in the menu bar panel.

### On your server

If your library and SSH access already work, keep your existing setup.

- For a new installation, follow the [FTP Camera Dropbox quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart). Before starting Docker, set `CAMERA_DATA_SOURCE=/mnt/user/FTPDropbox` in the server project’s `.env` file, or choose your own absolute library path. Use the same host path in the app. Changing this setting on an existing installation does not migrate the files.
- The server needs Python 3.11 or newer at `/usr/bin/python3`, read and write access to `incoming/` and `sorted/`, and a filesystem that supports atomic no-replace renames.
- Use an SSH key and verify the server’s host key in Terminal first. Test with `ssh -o BatchMode=yes camera-nas /usr/bin/python3 --version`, replacing `camera-nas` with your alias. Prefer a dedicated account with access only to the library. For root SSH sessions, the helper uses `setpriv` to run as `nobody:users`.

## Settings

Click the gear in the menu bar panel to open Settings when a scan or transfer is idle. **Save** applies changes across all pages. **Cancel** or closing the window discards them.

| Page | What you can change |
| --- | --- |
| **General** | Open at login, scan at launch or on connection, select photos, videos or both by default, limit scanning to top-level `DCIM` and `PRIVATE` folders, play a sound or reveal the receipt on completion. |
| **Server** | Set the SSH host, port and library path. Test the connection to both the inbox and sorted folder. |
| **Folders** | Preview the route and choose names for the photo inbox, sorted library and dated video subfolder. Keep `incoming`, `sorted` and `video` for a standard installation. |
| **Drives** | Ignore connected storage by name or add a volume or partition UUID. Exclusions survive renaming. Internal disks, disk images and network drives are always skipped. |
| **Transfers** | Enable Copy only, add an extra confirmation before Move, set the sorter wait from 1 to 120 minutes and choose speed units, graph and time remaining. |

Folder changes affect future transfers. They leave existing media and server configuration untouched. Match the photo inbox and sorted names to the sorter. Changing the video folder can cause existing clips in the old folder to be copied again. Changing the server, folders, scan scope or exclusions clears cached reviews.

If a separate FTPDropbox Lightroom Classic plug-in is installed, a Lightroom page shows its import mode and where to edit camera presets. The DMG includes no Lightroom plug-in.

## First transfer

Use **Copy** with a test card first. Open **Show files** to review the selection. By default, the app searches eligible folders across the device, including folders outside DCIM. It displays transfer speed, time remaining and a receipt with the verified paths.

**Copy** leaves originals on the device. **Move** removes selected originals after verification, including verified duplicates already on the server. Keep a separate backup.

Choose **Review photos** after transferring videos, or reopen **Review** from the menu bar. Each device keeps its own list while connected. Refresh after changing files. A reconnect, restart or interrupted transfer may require another scan.

## How verification works

- The app compares SHA-256 hashes, checks for changed sources and refuses to overwrite conflicting files. Video matches also require a matching filename. Missing recognized companion files can be added to an existing clip.
- Photos must reach a dated `raw`, `jpg` or `heif` folder byte-for-byte within the configured wait time (eight minutes by default). If the sorter changes metadata, quarantines a file or takes longer, the app stops before cleanup. The receipt records any copies already made.
- Before removing originals, the app verifies the whole batch and reads the sources again. Keep the card connected during cleanup. An interruption can leave a partial move or an `MC-Recovery-…` directory. Keep the card intact and use the receipt to locate those files.
- Check skipped files before formatting a card. Unsupported multi-file formats and shared camera databases can remain on the device.

Receipts are local JSON Lines files under `~/Library/Application Support/Move & Copy/Receipts/`. They contain filenames, paths and hashes. Review them before sharing.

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
