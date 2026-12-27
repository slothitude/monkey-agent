# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('C:/Users/aaron/Desktop/minion/docintel/docintel_gui.html', '.'), ('C:/Users/aaron/Desktop/minion/docintel/manifest.webmanifest', '.'), ('C:/Users/aaron/Desktop/minion/docintel/sw.js', '.'), ('C:/Users/aaron/Desktop/minion/docintel/icon.svg', '.')]
binaries = []
hiddenimports = ['scanner', 'verify', 'intelligence']
tmp_ret = collect_all('liteparse')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['C:/Users/aaron/Desktop/minion/docintel/docintel_service.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='docintel',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='docintel',
)
