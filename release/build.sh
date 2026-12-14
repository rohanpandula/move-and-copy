#!/bin/zsh
# Run from a release checkout with a Developer ID Application identity and
# an existing notarytool keychain profile. Never commit credentials.
set -eu
cd "$(dirname "$0")/.."
: "${DEVELOPER_ID:?Set DEVELOPER_ID to a Developer ID Application identity}"
: "${NOTARY_PROFILE:?Set NOTARY_PROFILE to a notarytool keychain profile name}"
command -v dmgbuild >/dev/null
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
app="Move & Copy.app"
if [[ -e "$app" ]]; then
    echo "Use a clean checkout without a previous app build."
    exit 1
fi
zsh src/build.sh
version=$(plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")
dmg="dist/Move-and-Copy-$version.dmg"
mkdir -p dist
ditto -c -k --keepParent "$app" "$tmp/app.zip"
submit() {
    xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait --output-format plist >"$tmp/result.plist"
    plutil -p "$tmp/result.plist"
    [[ "$(plutil -extract status raw "$tmp/result.plist")" == Accepted ]]
}
submit "$tmp/app.zip"
xcrun stapler staple "$app"
xcrun stapler validate "$app"
spctl --assess --type execute -vv "$app"
dmgbuild -s release/dmg.py "Move & Copy" "$dmg"
codesign --sign "$DEVELOPER_ID" --timestamp --identifier com.rohanpandula.MoveCopy.dmg "$dmg"
submit "$dmg"
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
codesign --verify --strict --verbose=2 "$dmg"
spctl --assess --type open --context context:primary-signature -vv "$dmg"
hdiutil verify "$dmg"
(cd dist && shasum -a 256 "${dmg:t}" > "${dmg:t}.sha256")
