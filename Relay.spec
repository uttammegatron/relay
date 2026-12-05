# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

block_cipher = None
ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "ui"), "ui"),
    (str(ROOT / "assets"), "assets"),
]
binaries = []
hiddenimports = [
    "core",
    "core.downloader",
    "core.system",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "anyio._backends._asyncio",
    "email.mime.multipart",
    "email.mime.text",
]

# Bundle ./bin/ffmpeg.exe (and ffprobe.exe if present)
bin_dir = ROOT / "bin"
for exe_name in ("ffmpeg.exe", "ffprobe.exe"):
    candidate = bin_dir / exe_name
    if candidate.is_file():
        binaries.append((str(candidate), "bin"))

# Collect full package data, binaries, and hidden imports
for pkg in (
    "webview",
    "pythonnet",
    "clr_loader",
    "yt_dlp",
    "certifi",
    "mutagen",
    "browser_cookie3",
    "rookiepy",
    "Cryptodome",
    "lz4",
    "shadowcopy",
):
    try:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden
    except Exception:
        pass

for sub_pkg in ("fastapi", "starlette", "pydantic", "uvicorn", "win32com"):
    try:
        hiddenimports += collect_submodules(sub_pkg)
    except Exception:
        pass

a = Analysis(
    ["app.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=list(dict.fromkeys(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Exclude imageio_ffmpeg since ./bin/ffmpeg.exe is bundled directly
    excludes=["imageio_ffmpeg", "tkinter", "matplotlib", "numpy", "scipy", "pandas"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Relay",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "relay.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Relay",
)
