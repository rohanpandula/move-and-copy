#!/bin/zsh
set -eu
cd "$(dirname "$0")"
APP="../Move & Copy.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp engine.py library.py Preview.icns "$APP/Contents/Resources/"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>com.rohanpandula.MoveCopy</string>
<key>CFBundleIconFile</key><string>Preview.icns</string>
<key>CFBundleExecutable</key><string>MoveCopy</string>
<key>CFBundleName</key><string>Move &amp; Copy</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.1</string>
<key>CFBundleVersion</key><string>2</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>LSUIElement</key><true/>
<key>LSMultipleInstancesProhibited</key><true/>
<key>NSRemovableVolumesUsageDescription</key><string>Read connected photos and videos. Move removes selected originals only after verification on Unraid.</string>
<key>NSLocalNetworkUsageDescription</key><string>Copy and verify media in FTPDropbox on Unraid.</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for arch in arm64 x86_64; do
    xcrun swiftc -target "$arch-apple-macosx14.0" -O -parse-as-library App.swift Interface.swift Model.swift Style.swift -o "$tmp/$arch"
done
xcrun lipo -create "$tmp/arm64" "$tmp/x86_64" -output "$APP/Contents/MacOS/MoveCopy"
if [[ -n "${DEVELOPER_ID:-}" ]]; then
    codesign --force --options runtime --timestamp --sign "$DEVELOPER_ID" "$APP"
else
    codesign --force --sign - "$APP"
fi
codesign --verify --strict "$APP"
