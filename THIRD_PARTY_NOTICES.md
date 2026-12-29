# Forever Flip Sync

Copyright (c) 2026 Forever Flip contributors

The original code, build scripts, tests and documentation of this version are distributed
under the **GNU General Public License version 3 only** (SPDX `GPL-3.0-only`).
Read [LICENSE](LICENSE) for the full terms, including the warranty disclaimer.
Copies of covered binaries must be distributed with corresponding source, or with
equivalent access to the matching source as specified by GNU GPL section 6.
The source repository is [Forever Flip Sync](https://github.com/ErorNya/ForeverFlipSync).
Use the source revision matching the binary, including its build and packaging scripts.

## Windows and Linux packages

Run `ForeverFlipSync.exe --export-licenses <new-directory>`, or `ForeverFlipSync-linux-x86_64` with
the same option, to extract the notices for the installed build. See `RUNTIME.txt` in that directory for its dependency versions.
Bundled components retain their own copyright and license terms, including the Python
runtime and incorporated software, Tcl/Tk, Pillow and its bundled libraries, six (Windows),
and the PyInstaller bootloader with its distribution exception.

The Linux tray icon uses jeepney, Copyright (c) 2017 Thomas Kluyver, under the MIT License
(`jeepney.txt`). The Linux package also carries unmodified libraries of the distribution it was
built on, such as libX11, Xft, fontconfig, FreeType and OpenSSL. Their terms are in the
`system-*.txt` files and their package versions in `RUNTIME.txt`; the sources are the packages
of that distribution under those versions (Ubuntu 22.04 for the releases).

The Windows tray backend uses pystray, Copyright (C) 2016–2022 Moses Palmér, under the
GNU Lesser General Public License version 3 or later. See `pystray-LGPL.txt` and
`pystray-GPL.txt`. You may modify that library, replace it and reverse engineer the
combination to debug such modifications. To rebuild with a modified library, install
the build dependencies listed in `requirements-helper.txt`, install the modified
[pystray source](https://github.com/moses-palmer/pystray/tree/1907f8681d6d421517c63d94f425f9cdd74d0034) in that environment,
then run `python tools/build_sync_helper.py` from the matching Sync source tree.
Retain upstream notices and supply the corresponding library source when redistributing.

HTTPS uses certifi, Mozilla's list of root certificates, unmodified, under the Mozilla Public
License 2.0 (`certifi.txt`; source at [python-certifi](https://github.com/certifi/python-certifi)),
and truststore, Copyright (c) 2022 Seth Michael Larson, under the MIT License (`truststore.txt`).

## Other rights

The license covers original project assets to the extent the contributors can license them.
See `assets/LICENSE-NOTES.md` for artwork provenance. Trademarks, third-party designs,
community scans, official game data and user files have separate rights. No rights in
accounts, private journals, credentials or other people's data are granted.
No trademark rights are granted. Do not present an unofficial build as an official release.
Descriptive references and uses permitted by law remain unaffected.
World of Warcraft belongs to Blizzard Entertainment. This project is independent.

## Earlier MIT material

Sync descends from the MIT-licensed `sync/` directory of the original addon repository,
including tag `v3.4.0` and commit `45f5182`. Rights already granted under MIT continue for the material
covered by those grants. The copyright line below applies to those versions.

    MIT License

    Copyright (c) 2026 ForeverFlip contributors

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
