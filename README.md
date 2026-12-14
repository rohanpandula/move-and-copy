# Move & Copy

A macOS menu bar app for moving camera media to Unraid. Plug in a card, choose photos or videos, and see where each file will land. Copy a video first and return to the photos without scanning the card again.

[**Download the Mac DMG**](https://github.com/rohanpandula/move-and-copy/releases/download/v1.2/Move-and-Copy-1.2.dmg) · [Release notes](https://github.com/rohanpandula/move-and-copy/releases/latest) · [Setup](#setup) · [How verification works](#how-verification-works) · [Build from source](#build-from-source)

**macOS 14+ · Apple silicon and Intel**

Python and ExifTool are included. You can install the app by dragging it to Applications.

![Move & Copy selects Videos, copies a clip and two camera files, verifies all three on Unraid, and opens Review photos.](docs/move-and-copy.gif)

## What is FTPDropbox?

[**FTP Camera Dropbox**](https://github.com/rohanpandula/FTP-Camera-Dropbox) is the companion Docker project that runs on your server. It accepts wireless camera uploads, validates photos, sorts them by capture date and file type, and puts files that fail validation in `quarantine/`.

**FTPDropbox** is the shared library folder on that server. Move & Copy gives you a second way to fill the same library from a USB camera or card reader. It uses SSH, so the Mac can transfer files without mounting a network drive.

| From your card | Where the files go |
| --- | --- |
| Photos | Move & Copy uploads to `incoming/`. The sorter places each photo in `sorted/YYYY-MM-DD/raw/`, `jpg/` or `heif/`. |
| Videos | Move & Copy writes directly to `sorted/YYYY-MM-DD/video/` using the recording date. |
| Recognized camera files | Sony XML, thumbnails and other matched files travel with the clip. |

## Setup

### On your Mac

1. Open the [latest DMG](https://github.com/rohanpandula/move-and-copy/releases/latest), drag **Move & Copy** into **Applications**, and open the app. Look for the SD card in your menu bar.
2. Enter the SSH alias or `user@host` and the absolute path to your server’s `FTPDropbox` folder. If you need to set up the server first, follow the steps below.
3. Before saving, add the volume UUIDs of external drives to ignore. Find a UUID with `diskutil info "/Volumes/Drive Name"`. The app skips internal drives, network mounts and disk images automatically.
4. Save and choose **Check server** from the idle panel. To start at login, add the app under **System Settings → General → Login Items & Extensions**.

### On your server

If your library and SSH access already work, keep your existing setup.

- For a new installation, follow the [FTP Camera Dropbox quickstart](https://github.com/rohanpandula/FTP-Camera-Dropbox#quickstart). Before starting Docker, set `CAMERA_DATA_SOURCE=/mnt/user/FTPDropbox` in the server project’s `.env` file, or choose your own absolute path ending in `/FTPDropbox`. Use the same host path in the app. Changing this setting on an existing installation does not migrate the files.
- The server needs Python 3.11 or newer at `/usr/bin/python3`, read and write access to `incoming/` and `sorted/`, and a filesystem that supports atomic no-replace renames.
- Use an SSH key and verify the server’s host key in Terminal first. Test with `ssh -o BatchMode=yes camera-nas /usr/bin/python3 --version`, replacing `camera-nas` with your alias. Prefer a dedicated account with access only to the library. For root SSH sessions, the helper uses `setpriv` to run as `nobody:users`.

## First transfer

Use **Copy** with a test card first. Open **Show files** to review the selection. The app searches eligible folders across the device, including folders outside DCIM. It displays transfer speed, time remaining and a receipt with the verified paths.

**Copy** leaves originals on the device. **Move** removes selected originals after verification, including verified duplicates already on the server. Keep a separate backup.

Choose **Review photos** after transferring videos, or reopen **Review** from the menu bar. Each device keeps its own list while connected. Refresh after changing files. A reconnect, restart or interrupted transfer may require another scan.

## How verification works

- The app compares SHA-256 hashes, checks for changed sources and refuses to overwrite conflicting files. Video matches also require a matching filename. Missing recognized companion files can be added to an existing clip.
- Photos must reach `sorted/` byte-for-byte within eight minutes. If the sorter changes metadata, quarantines a file or takes longer, the app stops before cleanup. The receipt records any copies already made.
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
