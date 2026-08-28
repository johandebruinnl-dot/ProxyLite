# PyInstaller build description for the standalone Windows configurator.
from pathlib import Path

project = Path(SPECPATH)

analysis = Analysis(
    [str(project / "configurator" / "server.py")],
    pathex=[str(project)],
    binaries=[],
    datas=[(str(project / "configurator" / "static"), "configurator/static")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc"],
    noarchive=False,
)
pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="ProxyApplianceConfigurator",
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
