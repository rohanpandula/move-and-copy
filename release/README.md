# Release builds

Start from a clean checkout on macOS with Xcode, a Developer ID Application identity and a working notarytool Keychain profile. Keep the certificate, private key and profile on the release Mac. Set the release version and increment the build number in `src/build.sh` and update the versioned README download link before tagging.

```sh
python3 -m venv /tmp/movecopy-release-env
source /tmp/movecopy-release-env/bin/activate
python -m pip install --no-user dmgbuild==2.0.0
export DEVELOPER_ID='Developer ID Application: Your Name (TEAMID)'
export NOTARY_PROFILE='your-notary-profile'
zsh release/build.sh
```

The builder verifies pinned downloads, packages Python and ExifTool, and signs each native component for both architectures. The release script checks the runtime, submits the app to Apple and staples the ticket. It then packages a drag-to-Applications DMG and repeats signing and notarization for the disk image. A successful run verifies Gatekeeper acceptance and writes a SHA-256 checksum in `dist/`.

Mount the finished image and run `zsh tests/runtime.sh "/Volumes/Move & Copy/Move & Copy.app"` before publishing. This checks signing, CPU architectures and library paths, then tests the embedded interpreter and JPEG reader with an empty home directory and a system-only PATH. From a checkout of the pushed release tag, use the GitHub CLI to attach both files to the release.

```sh
version=$(plutil -extract CFBundleShortVersionString raw 'Move & Copy.app/Contents/Info.plist')
gh release create "v$version" --verify-tag --title "Move & Copy $version" --generate-notes \
  "dist/Move-and-Copy-$version.dmg" "dist/Move-and-Copy-$version.dmg.sha256"
```
