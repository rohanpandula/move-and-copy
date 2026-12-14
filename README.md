# Move & Copy

A macOS menu bar app for moving camera media to Unraid. Plug in a card, choose photos or videos, and see where each file will land. Copy a video first and return to the photos without scanning the card again.

[**Download the Mac DMG**](https://github.com/rohanpandula/move-and-copy/releases/latest) · [Setup](#setup) · [How verification works](#how-verification-works) · [Build from source](#build-from-source)

![Move & Copy selects Videos, copies a clip and two camera files, verifies all three on Unraid, and opens Review photos.](docs/move-and-copy.gif)

## Setup

Move & Copy works with an **existing FTPDropbox library and photo sorter**. It uses SSH for transfers. You can leave the network share unmounted. The sorter and Lightroom integrations are separate tools.

1. On a Mac running macOS 14 or newer, install [Homebrew](https://brew.sh/) and run `brew install python exiftool`. The app looks in the standard Apple silicon and Intel Homebrew locations.
2. Open the DMG, drag **Move & Copy** to **Applications**, and launch it. Look for the SD card in the menu bar.
3. In Settings, enter your SSH alias or `user@host` and the absolute path to the server folder ending in `/FTPDropbox`. The server needs Python 3.11 or newer at `/usr/bin/python3`, readable and writable `incoming` and `sorted` directories, and a filesystem supporting atomic no-replace renames.
4. Use an SSH key and verify the server's host key in Terminal first. Test the same account with `ssh -o BatchMode=yes camera-nas /usr/bin/python3 --version`, replacing `camera-nas` with your alias. Prefer a dedicated account with access only to your media library. For root SSH sessions, the helper uses `setpriv` to run as `nobody:users`.
5. Add the volume UUIDs of any external drives you want to exclude **before saving**. Find a UUID with `diskutil info "/Volumes/Drive Name"`. Internal drives, network mounts and disk images are excluded automatically.
6. Save, then choose **Check server** from the idle panel. To start at login, add the app under **System Settings → General → Login Items & Extensions**.

## First transfer

Use **Copy** with a test card first. Open **Show files** to review the selection. The app searches eligible folders across the device, including folders outside DCIM. It displays transfer speed, time remaining and a receipt with the verified paths.

| Media | Destination in FTPDropbox |
| --- | --- |
| Photos | `incoming/` → your sorter → `sorted/` |
| Videos | `sorted/YYYY-MM-DD/video/` by recording date |
| Recognized camera files | Beside the matching video, including Sony XML and thumbnails |

**Copy** leaves originals on the device. **Move** removes selected originals after verification, including verified duplicates already on the server. Keep a separate backup.

Choose **Review photos** after transferring videos, or reopen **Review** from the menu bar. Each device keeps its own list while connected. Refresh after changing files. A reconnect, restart or interrupted transfer may require another scan.

## How verification works

- The app compares SHA-256 hashes, checks for changed sources and refuses to overwrite conflicting files. Video matches also require a matching filename. Missing recognized companion files can be added to an existing clip.
- Photos must reach `sorted/` byte-for-byte within eight minutes. If the sorter changes metadata, quarantines a file or takes longer, the app stops before cleanup. The receipt records any copies already made.
- Before removing originals, the app verifies the whole batch and reads the sources again. Keep the card connected during cleanup. An interruption can leave a partial move or an `MC-Recovery-…` directory. Keep the card intact and use the receipt to locate those files.
- Check skipped files before formatting a card. Unsupported multi-file formats and shared camera databases can remain on the device.

Receipts are local JSON Lines files under `~/Library/Application Support/Move & Copy/Receipts/`. They contain filenames, paths and hashes. Review them before sharing.

## Build from source

With Xcode installed, run these commands from the repository root.

```sh
brew install python exiftool ffmpeg
zsh src/build.sh
python3 -B tests/run.py
python3 -B tests/gui.py
python3 -B tests/card.py
```

The build produces an ad hoc signed universal app for Apple silicon and Intel. FFmpeg generates test media. The GUI test uses a disposable library, and the card test mounts a temporary exFAT disk image. See [Release builds](release/README.md) for signing, notarization and DMG packaging.
