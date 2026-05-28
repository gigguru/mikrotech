# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
hiddenimports = collect_submodules("encodings")

project_root = Path.cwd()

wanted_datas = [
    (project_root / "MikroTech" / "Config", "MikroTech/Config"),
    (project_root / "MikroTech" / "Reports", "MikroTech/Reports"),
    (project_root / "MikroTech" / "Tools", "MikroTech/Tools"),
    (project_root / "MikroTech" / "Runtime", "MikroTech/Runtime"),
    (project_root / "MikroTech" / "Temp", "MikroTech/Temp"),
    (project_root / "mikrotech_ui_tokens.json", "."),
]

datas = []
for src, dest in wanted_datas:
    if src.exists():
        datas.append((str(src), dest))

a = Analysis(
    ["MikroTech.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="MikroTech",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    icon="MikroTech.ico",
    version="mikrotech_version_info.txt",
)
