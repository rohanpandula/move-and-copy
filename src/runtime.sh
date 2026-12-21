#!/bin/zsh
# Called by build.sh. Extract the upstream payloads without installing them.
set -eu
contents=$1
tmp=$2
cache="$PWD/../build/downloads"
resources="$contents/Resources"
libs="$contents/Frameworks"
mkdir -p "$cache" "$libs" "$resources/ExifTool" "$resources/Licenses"

fetch() {
    local url=$1 expected=$2 dest="$cache/${1:t}"
    if [[ ! -f "$dest" ]]; then
        curl --fail --location --silent --show-error --proto '=https' --retry 3 "$url" -o "$tmp/${url:t}"
        mv "$tmp/${url:t}" "$dest"
    fi
    echo "$expected  $dest" | shasum -a 256 -c -
}

fetch https://www.python.org/ftp/python/3.14.11/python-3.14.11-macos11.pkg \
    ce89b7aaf6567e80fb08ff2e99626c5779ebf40cba81bcae477060a4b7eefbf9
fetch https://cpan.metacpan.org/authors/id/E/EX/EXIFTOOL/Image-ExifTool-13.68.tar.gz \
    5924f8d1c12f1ac2327eaa0fc59516506d3ae14fdaf5e691b025a0946c2453ef
fetch https://raw.githubusercontent.com/Perl/perl5/v5.34.1/Artistic \
    dd90d4f42e4dcadf5a7c09eea0189d93c7b37ae560c91f0f6d5233ed3b9292a2

pkgutil --expand-full "$cache/python-3.14.11-macos11.pkg" "$tmp/pkg"
py="$tmp/pkg/Python_Framework.pkg/Payload/Versions/3.14"
stdlib="$py/lib/python3.14"
cp "$stdlib/LICENSE.txt" "$resources/Licenses/Python.txt"
cp "$py/Python" "$libs/libpython3.14.dylib"
chmod u+w "$libs/libpython3.14.dylib"
install_name_tool -id '@executable_path/../Frameworks/libpython3.14.dylib' "$libs/libpython3.14.dylib"
# Keep the pure Python library read-only and avoid pip, tests and development tools.
(
    cd "$stdlib"
    /usr/bin/zip -0 -q -X "$resources/python.zip" **/*.py \
        -x 'test/*' '*/test/*' '*/tests/*' 'tkinter/*' 'idlelib/*' 'turtledemo/*' \
        'ensurepip/*' 'site-packages/*' 'venv/*' 'config-*/*'
)
# Use Python's built-in SHA implementations so openssl is not a runtime dependency.
for mod in _bisect _blake2 _elementtree _hmac _json _md5 _posixsubprocess _random \
           _sqlite3 _sha1 _sha2 _sha3 _struct _uuid array binascii fcntl math pyexpat select unicodedata zlib; do
    cp "$stdlib/lib-dynload/$mod.cpython-314-darwin.so" "$libs/"
done
xcrun clang -arch arm64 -arch x86_64 -mmacosx-version-min=14.0 -Os \
    -I"$py/include/python3.14" worker.c "$libs/libpython3.14.dylib" \
    -o "$contents/MacOS/MediaWorker"

tar -xzf "$cache/Image-ExifTool-13.68.tar.gz" -C "$tmp"
exif="$tmp/Image-ExifTool-13.68"
cp -R "$exif/lib" "$exif/exiftool" "$resources/ExifTool/"
chmod -x "$resources/ExifTool/exiftool"
cp "$exif/README" "$resources/Licenses/ExifTool.txt"
cp "$cache/Artistic" "$resources/Licenses/Artistic.txt"
cp THIRD_PARTY.md "$resources/Licenses/"
