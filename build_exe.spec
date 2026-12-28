# -*- mode: python ; coding: utf-8 -*-
"""Configuración PyInstaller (--onedir) para E.D.E.N. / EVA en Windows.

Empaqueta internamente (resuelto vía `BUNDLE_DIR` en `backend/core/config.py`):
- `frontend/`
- `backend/db/encarta_botanica.json`

Deja externas junto al ejecutable `EDEN.exe` (resuelto vía `APP_ROOT`):
- `models/` (`llm/`, `stt/`, `tts/`)
- `data/` (`eden.db`, `exports/`, `charts/`)
"""

from pathlib import Path

block_cipher = None

PROJECT_ROOT = Path(SPECPATH).resolve()
ICON_PATH = PROJECT_ROOT / "frontend" / "assets" / "eden_icon.ico"
EXE_ICON = str(ICON_PATH) if ICON_PATH.is_file() else None

datas = [
    (str(PROJECT_ROOT / "frontend"), "frontend"),
    (str(PROJECT_ROOT / "backend" / "db" / "encarta_botanica.json"), "backend/db"),
]

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "websockets",
    "fastapi",
    "starlette",
    "pydantic",
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    "psutil",
    "matplotlib.backends.backend_agg",
    "webview",
    "backend",
    "backend.main",
    "backend.core.config",
    "backend.core.protocol",
    "backend.core.scheduler",
    "backend.db.database",
    "backend.db.exporters",
    "backend.serial_comm.serial_worker",
    "backend.ai.assistant",
    "backend.profiler.profiler_worker",
    "backend.profiler.charts",
]

a = Analysis(
    [str(PROJECT_ROOT / "run_desktop.py")],
    pathex=[str(PROJECT_ROOT)],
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
    [],
    exclude_binaries=True,
    name="EDEN",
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
    icon=EXE_ICON,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="EDEN",
)
