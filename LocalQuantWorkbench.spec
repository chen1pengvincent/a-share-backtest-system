# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata, collect_data_files, collect_dynamic_libs
root = Path(SPECPATH)
a = Analysis(
    [str(root / 'scripts/app_entry.py')],
    pathex=[str(root)],
    binaries=collect_dynamic_libs('py_mini_racer'),
    datas=[(str(root / 'web/dist'), 'web'), (str(root / 'build/build-manifest.json'), '.')]
          + collect_data_files('lqw', includes=['tushare_catalog_data.json.gz'])
          + copy_metadata('arch') + copy_metadata('statsmodels') + copy_metadata('akshare')
          + copy_metadata('mini-racer') + collect_data_files('akshare', include_py_files=True) + collect_data_files('py_mini_racer'),
    hiddenimports=['uvicorn.logging', 'uvicorn.loops.auto', 'uvicorn.protocols.http.h11_impl', 'uvicorn.lifespan.on', 'polars', 'pyarrow', 'numpy', 'scipy', 'arch', 'statsmodels', 'httpx', 'fastapi', 'pydantic', 'ssl', 'sqlite3', 'lqw.worker', 'lqw.macro_overlay'],
    hookspath=[],
    excludes=['tkinter', 'IPython', 'matplotlib', 'pytest', 'numba', 'llvmlite'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='LocalQuantWorkbench', debug=False, bootloader_ignore_signals=False, strip=False, upx=False, console=False, target_arch='arm64', codesign_identity=None, entitlements_file=None)
collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LocalQuantWorkbench')
app = BUNDLE(collection, name='Local Quant Workbench.app', icon=None, bundle_identifier='local.quant.workbench', version=(root / 'VERSION').read_text().strip().lstrip('Vv'), info_plist={'CFBundleDisplayName':'A 股回测系统','LSMinimumSystemVersion':'13.0','NSHighResolutionCapable':True,'NSPrincipalClass':'NSApplication'})
