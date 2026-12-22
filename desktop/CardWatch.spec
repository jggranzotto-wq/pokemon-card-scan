# -*- mode: python ; coding: utf-8 -*-
"""Windows onefile build. Run from desktop/: pyinstaller --noconfirm CardWatch.spec"""

import os

from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hidden = []

for package in ("PySide6", "cv2", "numpy", "mss", "pytesseract", "PIL", "onnxruntime"):
    try:
        package_datas, package_binaries, package_hidden = collect_all(package)
    except Exception:
        continue
    datas += package_datas
    binaries += package_binaries
    hidden += package_hidden

datas.append(("tests/fixtures/ninetales_base_stream.png", "fixtures"))
datas.append(("tests/fixtures/tauros_office_region.png", "fixtures"))
datas.append(("tests/fixtures/mewtwo_gx_stream.png", "fixtures"))
datas.append(("tests/fixtures/office_last_capture.png", "fixtures"))

tess = os.environ.get("TESSERACT_DIR", r"C:\Program Files\Tesseract-OCR")
if os.path.isdir(tess):
    for name in os.listdir(tess):
        path = os.path.join(tess, name)
        if os.path.isfile(path) and name.lower().endswith((".exe", ".dll")):
            binaries.append((path, "tesseract"))
    tessdata = os.path.join(tess, "tessdata")
    if os.path.isdir(tessdata):
        datas.append((tessdata, "tessdata"))

a = Analysis(
    ["launch.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden
    + [
        "cardwatch",
        "cardwatch.cli",
        "cardwatch.app",
        "cardwatch.capture",
        "cardwatch.cards",
        "cardwatch.catalog",
        "cardwatch.collection_client",
        "cardwatch.collection_store",
        "cardwatch.collection_view",
        "cardwatch.slab",
        "cardwatch.config",
        "cardwatch.coords",
        "cardwatch.dpi",
        "cardwatch.detect",
        "cardwatch.embed",
        "cardwatch.features",
        "cardwatch.hotkeys",
        "cardwatch.http_util",
        "cardwatch.identify",
        "cardwatch.manual_lock",
        "cardwatch.ocr",
        "cardwatch.thumbs",
        "cardwatch.panel",
        "cardwatch.pricing",
        "cardwatch.selfcheck",
        "cardwatch.simulate",
        "mss",
        "pytesseract",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtQml",
        "PySide6.QtQuick",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CardWatch",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    manifest="CardWatch.manifest",
)
