"""Configuración centralizada y rutas seguras para E.D.E.N. / EVA.

Compatible con ejecución directa en Python y empaquetado con PyInstaller:
- Los recursos empaquetados (backend/frontend) se resuelven desde `BUNDLE_DIR`.
- Los modelos (`/models`) y evidencias (`/data`) se resuelven desde `APP_ROOT`,
  manteniéndose fuera del ejecutable `.exe` tal como exige AGENTS.md.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Tuple

# Detección de ejecución empaquetada (PyInstaller)
IS_FROZEN: Final[bool] = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    BUNDLE_DIR: Final[Path] = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
    APP_ROOT: Final[Path] = Path(sys.executable).resolve().parent
else:
    _PROJECT_ROOT = Path(__file__).resolve().parents[2]
    BUNDLE_DIR: Final[Path] = _PROJECT_ROOT
    APP_ROOT: Final[Path] = _PROJECT_ROOT

# Rutas absolutas internas (empaquetadas)
BACKEND_DIR: Final[Path] = (BUNDLE_DIR / "backend").resolve()
FRONTEND_DIR: Final[Path] = (BUNDLE_DIR / "frontend").resolve()

# Rutas absolutas externas (fuera del .exe en PyInstaller)
MODELS_DIR: Final[Path] = (APP_ROOT / "models").resolve()
LLM_MODELS_DIR: Final[Path] = (MODELS_DIR / "llm").resolve()
STT_MODELS_DIR: Final[Path] = (MODELS_DIR / "stt").resolve()
TTS_MODELS_DIR: Final[Path] = (MODELS_DIR / "tts").resolve()

DATA_DIR: Final[Path] = (APP_ROOT / "data").resolve()
EXPORTS_DIR: Final[Path] = (DATA_DIR / "exports").resolve()
CHARTS_DIR: Final[Path] = (EXPORTS_DIR / "charts").resolve()
SQLITE_DB_PATH: Final[Path] = (DATA_DIR / "eden.db").resolve()

# Restricciones obligatorias de operación (NO modificar a True)
SIMULATION_MODE: Final[bool] = False

# Comunicación serial (Arduino Mega / NDJSON)
SERIAL_BAUDRATE: Final[int] = 115200
SERIAL_RECONNECT_INTERVAL_S: Final[float] = 3.0
SERIAL_READ_TIMEOUT_S: Final[float] = 1.0
TELEMETRY_HZ: Final[int] = 1

# Cinemática cartesiana (recorrido útil 400 x 400 x 250 mm + parking)
AXIS_X_MIN_MM: Final[float] = 0.0
AXIS_X_MAX_MM: Final[float] = 400.0
AXIS_Y_MIN_MM: Final[float] = 0.0
AXIS_Y_MAX_MM: Final[float] = 400.0
AXIS_Z_MIN_MM: Final[float] = 0.0
AXIS_Z_MAX_MM: Final[float] = 250.0
PARKING_POS_MM: Final[Tuple[float, float, float]] = (0.0, 0.0, 0.0)

# Matriz 2x2 (4 macetas)
POT_IDS: Final[Tuple[int, ...]] = (1, 2, 3, 4)

# Límites y seguridad por defecto
DEFAULT_MAX_WATER_VOLUME_ML: Final[float] = 150.0
DEFAULT_INACTIVITY_TIMEOUT_MIN: Final[int] = 15

# Servidor local FastAPI
DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 8000


@dataclass(frozen=True)
class AppConfig:
    """Instantánea inmutable de la configuración de la aplicación."""

    is_frozen: bool = IS_FROZEN
    bundle_dir: Path = BUNDLE_DIR
    app_root: Path = APP_ROOT
    backend_dir: Path = BACKEND_DIR
    frontend_dir: Path = FRONTEND_DIR
    models_dir: Path = MODELS_DIR
    llm_models_dir: Path = LLM_MODELS_DIR
    stt_models_dir: Path = STT_MODELS_DIR
    tts_models_dir: Path = TTS_MODELS_DIR
    data_dir: Path = DATA_DIR
    exports_dir: Path = EXPORTS_DIR
    charts_dir: Path = CHARTS_DIR
    sqlite_db_path: Path = SQLITE_DB_PATH
    simulation_mode: bool = SIMULATION_MODE
    serial_baudrate: int = SERIAL_BAUDRATE
    serial_reconnect_interval_s: float = SERIAL_RECONNECT_INTERVAL_S
    serial_read_timeout_s: float = SERIAL_READ_TIMEOUT_S
    telemetry_hz: int = TELEMETRY_HZ
    axis_x_min_mm: float = AXIS_X_MIN_MM
    axis_x_max_mm: float = AXIS_X_MAX_MM
    axis_y_min_mm: float = AXIS_Y_MIN_MM
    axis_y_max_mm: float = AXIS_Y_MAX_MM
    axis_z_min_mm: float = AXIS_Z_MIN_MM
    axis_z_max_mm: float = AXIS_Z_MAX_MM
    parking_pos_mm: Tuple[float, float, float] = PARKING_POS_MM
    pot_ids: Tuple[int, ...] = POT_IDS
    default_max_water_volume_ml: float = DEFAULT_MAX_WATER_VOLUME_ML
    default_inactivity_timeout_min: int = DEFAULT_INACTIVITY_TIMEOUT_MIN
    default_host: str = DEFAULT_HOST
    default_port: int = DEFAULT_PORT


settings = AppConfig()


def ensure_runtime_dirs() -> None:
    """Crea los directorios de datos y exportaciones si aún no existen."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
