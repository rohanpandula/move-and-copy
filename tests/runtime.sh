#!/bin/zsh
# Takes an optional path to a mounted release app. No source card or SSH required.
set -eu
app=${1:-"${0:a:h:h}/Move & Copy.app"}
contents="${app:a}/Contents"
codesign --verify --deep --strict "$app"
for binary in "$contents"/MacOS/* "$contents"/Frameworks/*; do
    slices=$(xcrun lipo -archs "$binary")
    [[ "$slices" == *arm64* && "$slices" == *x86_64* ]] || exit 1
    if otool -L "$binary" | grep -E '^[[:space:]]+(/opt/|/usr/local/|/Library/|/Users/)'; then
        echo "External library dependency in $binary"
        exit 1
    fi
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
clean() {
    env -i HOME="$tmp" PATH=/usr/bin:/bin:/usr/sbin:/sbin "$@"
}
clean "$contents/MacOS/MediaWorker" self-test
clean /usr/bin/sips -s format jpeg "$contents/Resources/Preview.icns" --out sample.jpg >/dev/null
# Exercise the separate catalog entry point in the isolated runtime.
if clean "$contents/MacOS/MediaWorker" catalog "$tmp/no-catalog" > result.json; then exit 1; fi
grep -q 'Choose the .lrcat file' result.json
kind=$(clean /usr/bin/perl "$contents/Resources/ExifTool/exiftool" -config '' -s3 -FileType sample.jpg)
[[ "$kind" == JPEG ]]
echo "Universal bundle, isolated interpreter and JPEG metadata checks passed."
