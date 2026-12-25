#!/bin/zsh
set -eu
cd "$(dirname "$0")"
APP="$PWD/../Move & Copy.app"
if [[ -e "$APP" ]]; then
    echo "Move the existing app build aside before rebuilding."
    exit 1
fi
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp engine.py library.py catalog.py Preview.icns "$APP/Contents/Resources/"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>com.rohanpandula.MoveCopy</string>
<key>CFBundleIconFile</key><string>Preview.icns</string>
<key>CFBundleExecutable</key><string>MoveCopy</string>
<key>CFBundleName</key><string>Move &amp; Copy</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.10</string>
<key>CFBundleVersion</key><string>12</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>LSUIElement</key><true/>
<key>LSMultipleInstancesProhibited</key><true/>
<key>NSRemovableVolumesUsageDescription</key><string>Read connected photos and videos. Move removes selected originals only after verification on your server.</string>
<key>NSLocalNetworkUsageDescription</key><string>Copy photos and videos to your configured server and verify the files there.</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
zsh runtime.sh "$APP/Contents" "$tmp"
for arch in arm64 x86_64; do
    xcrun swiftc -target "$arch-apple-macosx14.0" -O -parse-as-library App.swift Interface.swift Model.swift Style.swift Settings.swift Preferences.swift Workflow.swift Laptop.swift -o "$tmp/$arch"
done
xcrun lipo -create "$tmp/arm64" "$tmp/x86_64" -output "$APP/Contents/MacOS/MoveCopy"
sign=(-f -s -)
if [[ -n "${DEVELOPER_ID:-}" ]]; then
    sign=(-f --options runtime --timestamp -s "$DEVELOPER_ID")
fi
for code in "$APP"/Contents/Frameworks/* "$APP/Contents/MacOS/MediaWorker"; do
    archs=$(xcrun lipo -archs "$code")
    [[ "$archs" == *arm64* && "$archs" == *x86_64* ]] || exit 1
    codesign "${sign[@]}" "$code"
done
codesign "${sign[@]}" "$APP"
codesign --verify --deep --strict "$APP"
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin "$APP/Contents/MacOS/MediaWorker" self-test
