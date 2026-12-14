# Third-party software

- [CPython 3.14.11](https://www.python.org/downloads/release/python-31411/) from the Python Software Foundation supplies the embedded interpreter. Move & Copy repackages the universal library with a relative install name, a subset of its standard library and a dedicated launcher. The Python license and notices are in Python.txt.
- [ExifTool 13.68](https://metacpan.org/release/EXIFTOOL/Image-ExifTool-13.68), copyright 2003–2026 Phil Harvey. The unmodified Perl script and library are distributed under the Perl Artistic License. See ExifTool.txt and Artistic.txt. The app invokes the bundled script with the system Perl interpreter.

These notices are included in the app under Contents/Resources/Licenses. The build script pins the original downloads and their SHA-256 digests.
