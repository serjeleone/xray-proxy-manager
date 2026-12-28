# Included components

Application: Xray Proxy Manager, copyright (c) 2026 serjeleone, MIT license (`LICENSE`).
This archive contains local macOS adaptations of upstream commit `53d40e2b4c92d2cfda4ff3add0422417be7fe6f4`.

Downloaded at installation:

- Xray-core v26.12.22: https://github.com/XTLS/Xray-core/tree/v26.12.22 (MPL 2.0).
- sing-box v1.12.25: https://github.com/SagerNet/sing-box/tree/v1.12.25 (GPL 3.0 or later); source release: https://github.com/SagerNet/sing-box/archive/refs/tags/v1.12.25.tar.gz.
- CPython 3.12.14, Python Build Standalone release 20260929: https://github.com/astral-sh/python-build-standalone/releases/tag/20260929. CPython and vendored dependency license files are retained in its distribution.
- Mozilla CA bundle from https://curl.se/ca/cacert.pem; its copyright/license notice is preserved in the file.

Full downloaded filenames, upstream URLs and SHA-256 digests are in `dependencies.json`.
The macOS distributions were not recompiled or patched. Installer selects the native architecture.
Source files for the application are in `app/` and `scripts/`; all local macOS changes are included.
