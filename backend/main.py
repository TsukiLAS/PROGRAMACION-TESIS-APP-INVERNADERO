"""Backend FastAPI + WebSockets (1 Hz) para E.D.E.N. / EVA.

Integra:
- SerialWorker en hilo independiente (`SIMULATION_MODE = False`).
- Base de datos SQLite en modo WAL (`Database`) con respaldo automático diario al cierre.
- Exportadores CSV de evidencias de tesis (`ThesisCSVExporter`).
- Planificador asíncrono (`GreenhouseScheduler`) para rutinas horarias y ventilador D9.
- Autenticación RBAC (Admin y equipos Macetas 1–4 por PIN) y Encarta Botánica offline.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.ai.assistant import EdenAssistant
from backend.core.config import (
    AXIS_X_MAX_MM,
    AXIS_X_MIN_MM,
    AXIS_Y_MAX_MM,
    AXIS_Y_MIN_MM,
    AXIS_Z_MAX_MM,
    AXIS_Z_MIN_MM,
    EXPORTS_DIR,
    FRONTEND_DIR,
    POT_IDS,
    SIMULATION_MODE,
    ensure_runtime_dirs,
)
from backend.core.protocol import (
    FanCommand,
    HomeCommand,
    MoveCommand,
    ParkCommand,
    PurgeCommand,
    StopCommand,
    TelemetryPacket,
    WaterCommand,
)
from backend.core.scheduler import GreenhouseScheduler
from backend.db.database import (
    Database,
    compute_dosificacion_metrics,
    enrich_dosificacion_trial,
    load_encarta_botanica,
)
from backend.db.exporters import ThesisCSVExporter
from backend.profiler.charts import generate_thesis_charts
from backend.profiler.profiler_worker import ProfilerWorker
from backend.serial_comm.serial_worker import SerialWorker, list_serial_ports

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Modelos Pydantic de entrada/salida REST
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class PinLoginRequest(BaseModel):
    pot_id: int = Field(..., ge=1, le=4)
    pin: str = Field(..., pattern=r"^\d{4}$")


class PotUpdateRequest(BaseModel):
    name: Optional[str] = None
    species_id: Optional[str] = None
    planted_date: Optional[str] = None
    streak_days: Optional[int] = Field(default=None, ge=0)
    cap_dry_raw: Optional[int] = None
    cap_wet_raw: Optional[int] = None
    flow_pulses_per_ml: Optional[float] = Field(default=None, gt=0.0)
    center_x: Optional[float] = Field(default=None, ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    center_y: Optional[float] = Field(default=None, ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)
    center_z: Optional[float] = Field(default=None, ge=AXIS_Z_MIN_MM, le=AXIS_Z_MAX_MM)
    quadrant_x_min: Optional[float] = Field(default=None, ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    quadrant_x_max: Optional[float] = Field(default=None, ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    quadrant_y_min: Optional[float] = Field(default=None, ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)
    quadrant_y_max: Optional[float] = Field(default=None, ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)


class ResetPlantRequest(BaseModel):
    species_id: str = Field(..., min_length=1)
    planted_date: Optional[str] = None
    notes: str = ""


class WaterRequest(BaseModel):
    pot_id: int = Field(..., ge=1, le=4)
    volume_ml: Optional[float] = Field(default=None, gt=0.0)


class MoveRequest(BaseModel):
    x: float = Field(..., ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    y: float = Field(..., ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)
    z: float = Field(..., ge=AXIS_Z_MIN_MM, le=AXIS_Z_MAX_MM)


class PurgeRequest(BaseModel):
    duration_s: float = Field(default=3.0, gt=0.0, le=30.0)


class FanRequest(BaseModel):
    state: bool
    manual_override: bool = True


class SerialPortRequest(BaseModel):
    port: Optional[str] = None


class ScheduleCreateRequest(BaseModel):
    pot_id: int = Field(..., ge=1, le=4)
    time_hhmm: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    volume_ml: float = Field(..., gt=0.0)
    days_of_week: List[int] = Field(default_factory=list)
    enabled: bool = True


class ScheduleUpdateRequest(BaseModel):
    time_hhmm: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    volume_ml: Optional[float] = Field(default=None, gt=0.0)
    days_of_week: Optional[List[int]] = None
    enabled: Optional[bool] = None


class SettingsUpdateRequest(BaseModel):
    pedagogical_mode: Optional[Literal["primaria", "secundaria"]] = None
    language: Optional[Literal["es", "en"]] = None
    primaria_allow_cartesian: Optional[bool] = None
    primaria_allow_watering: Optional[bool] = None
    secundaria_enforce_quadrant: Optional[bool] = None
    max_water_volume_ml: Optional[float] = Field(default=None, gt=0.0, le=500.0)
    inactivity_timeout_min: Optional[int] = Field(default=None, ge=1, le=240)
    forced_time_of_day: Optional[Literal["auto", "manana", "mediodia", "noche"]] = None
    fan_auto_enabled: Optional[bool] = None
    fan_temp_on_c: Optional[float] = None
    fan_temp_off_c: Optional[float] = None
    fan_hum_on_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    fan_hum_off_pct: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    ina219_max_current_a: Optional[float] = Field(default=None, gt=0.0)
    ina219_min_voltage_v: Optional[float] = Field(default=None, ge=0.0)
    ina219_max_voltage_v: Optional[float] = Field(default=None, gt=0.0)
    active_session_label: Optional[str] = Field(default=None, min_length=1)


class AdminCredentialsRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=4)


class PotPinUpdateRequest(BaseModel):
    pin: str = Field(..., pattern=r"^\d{4}$")


class PerturbationRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)


class DosificacionTrialRequest(BaseModel):
    ensayo_id: int = Field(..., ge=1)
    pot_id: int = Field(..., ge=1, le=4)
    volumen_objetivo_ml: float = Field(..., gt=0.0)
    volumen_sensor_vp_ml: float = Field(..., ge=0.0)
    pulsos_flujo: int = Field(..., ge=0)
    volumen_probeta_vr_ml: Optional[float] = Field(default=None, ge=0.0)
    cmd_id: Optional[str] = None
    notes: str = ""


class AIChatRequest(BaseModel):
    text: Optional[str] = None
    audio_base64: Optional[str] = None
    mode: Optional[Literal["primaria", "secundaria"]] = None
    lang: Optional[Literal["es", "en"]] = None
    synthesize_audio: bool = True
    speech_rate: float = Field(default=1.0, ge=0.5, le=2.0)
    log_for_eval: bool = False
    save_audio_file: bool = False


class ProfilerControlRequest(BaseModel):
    action: Literal["start", "stop"]
    escenario: Optional[
        Literal["1_reposo", "2_movimiento_sin_ia", "3_solo_ia", "4_simultaneo"]
    ] = None
    duration_s: Optional[float] = Field(default=None, gt=0.0, le=3600.0)
    sample_interval_s: Optional[float] = Field(default=None, ge=0.05, le=60.0)


class ProfilerStartRequest(BaseModel):
    escenario: Literal[
        "1_reposo", "2_movimiento_sin_ia", "3_solo_ia", "4_simultaneo"
    ]
    duration_s: Optional[float] = Field(default=None, gt=0.0, le=3600.0)
    sample_interval_s: Optional[float] = Field(default=None, ge=0.05, le=60.0)


class EvalIARequest(BaseModel):
    pregunta: str = Field(..., min_length=1)
    respuesta_llm: str = Field(..., min_length=1)
    snapshot_telemetria_real: Optional[str] = None
    stt_ms: float = Field(default=0.0, ge=0.0)
    llm_ms: float = Field(default=0.0, ge=0.0)
    tts_ms: float = Field(default=0.0, ge=0.0)
    interpretacion: Optional[int] = Field(default=None, ge=0, le=5)
    recuperacion_datos: Optional[int] = Field(default=None, ge=0, le=5)
    coherencia: Optional[int] = Field(default=None, ge=0, le=5)
    fidelidad: Optional[int] = Field(default=None, ge=0, le=5)
    consulta_id: Optional[int] = Field(default=None, ge=1)


# ---------------------------------------------------------------------------
# Helpers de dominio
# ---------------------------------------------------------------------------
def resolve_time_of_day(forced: str, now: Optional[datetime] = None) -> str:
    """Determina la franja horaria del fondo según el reloj local de la PC."""
    if forced in ("manana", "mediodia", "noche"):
        return forced
    hour = (now or datetime.now()).hour
    if 6 <= hour <= 11:
        return "manana"
    if 12 <= hour <= 17:
        return "mediodia"
    return "noche"


def evaluate_alerts(
    telemetry: Optional[TelemetryPacket], settings: Dict[str, Any]
) -> List[str]:
    """Evalúa alertas reales de hardware (ZP4510 e INA219) sin inventar datos."""
    if telemetry is None:
        return []
    alerts: List[str] = []
    if not telemetry.nivel_ok:
        alerts.append("TANK_EMPTY")
    max_i = float(settings.get("ina219_max_current_a", 3.5))
    min_v = float(settings.get("ina219_min_voltage_v", 10.5))
    max_v = float(settings.get("ina219_max_voltage_v", 13.5))
    if telemetry.corriente_a > max_i:
        alerts.append("INA219_OVERCURRENT")
    if telemetry.voltaje_v < min_v or telemetry.voltaje_v > max_v:
        alerts.append("INA219_VOLTAGE_OUT_OF_RANGE")
    return alerts


def _format_encarta_species(
    item: Dict[str, Any], lang: str, mode: Optional[str]
) -> Dict[str, Any]:
    lang_key = "en" if lang == "en" else "es"
    tr = item["translations"][lang_key]
    out: Dict[str, Any] = {
        "id": item["id"],
        "scientific_name": item["scientific_name"],
        "image": item["image"],
        "common_name": tr["common_name"],
        "ideal_ranges": item["ideal_ranges"],
    }
    if mode == "primaria":
        out["primaria"] = tr["primaria"]
    elif mode == "secundaria":
        out["secundaria"] = tr["secundaria"]
    else:
        out["primaria"] = tr["primaria"]
        out["secundaria"] = tr["secundaria"]
    return out


def _extract_token(
    authorization: Optional[str], x_session_token: Optional[str]
) -> Optional[str]:
    if x_session_token and x_session_token.strip():
        return x_session_token.strip()
    if authorization:
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return None


def _command_record_to_dict(record: Any) -> Dict[str, Any]:
    return {
        "cmd_id": record.cmd_id,
        "comando": record.comando,
        "estado_final": record.estado_final,
        "error_detail": record.error_detail,
        "t_envio": record.t_envio,
        "t_ack": record.t_ack,
        "t_done": record.t_done,
        "latencia_ms": record.latencia_ms,
        "is_done": record.is_done,
    }


def open_folder_in_explorer(folder: Path) -> Dict[str, Any]:
    """Abre una carpeta local en el explorador del sistema (Windows por defecto)."""
    target = folder.resolve()
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        try:
            subprocess.Popen(["xdg-open", str(target)])
        except FileNotFoundError:
            logger.warning("xdg-open no disponible para abrir %s", target)
    return {"ok": True, "path": str(target)}


# ---------------------------------------------------------------------------
# Fábrica de la aplicación FastAPI
# ---------------------------------------------------------------------------
def create_app(
    *,
    db: Optional[Database] = None,
    exporter: Optional[ThesisCSVExporter] = None,
    serial_worker: Optional[SerialWorker] = None,
    scheduler: Optional[GreenhouseScheduler] = None,
    assistant: Optional[EdenAssistant] = None,
    profiler: Optional[ProfilerWorker] = None,
    ws_interval_s: float = 1.0,
    start_serial: bool = True,
    start_scheduler: bool = True,
    encarta_path: Optional[Path] = None,
    frontend_dir: Optional[Path] = None,
) -> FastAPI:
    """Construye la aplicación FastAPI con dependencias inyectables para pruebas."""
    if SIMULATION_MODE:
        raise RuntimeError("SIMULATION_MODE debe permanecer False.")

    encarta_catalog = load_encarta_botanica(encarta_path)
    species_by_id = {sp["id"]: sp for sp in encarta_catalog["species"]}

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        owns_db = db is None
        if owns_db:
            ensure_runtime_dirs()

        active_db = db or Database()
        active_exporter = exporter or ThesisCSVExporter()

        def _on_real_telemetry(packet: TelemetryPacket) -> None:
            label = str(active_db.get_setting("active_session_label", "normal"))
            try:
                active_db.record_telemetry(packet, etiqueta_sesion=label)
            except Exception:
                logger.exception("Error guardando telemetría en SQLite")
            try:
                active_exporter.append_telemetry(packet, etiqueta_sesion=label)
            except Exception:
                logger.exception("Error guardando telemetría en telemetria.csv")

        active_worker = serial_worker or SerialWorker(
            exporter=active_exporter,
            on_telemetry=_on_real_telemetry,
        )
        if serial_worker is not None and active_worker._on_telemetry is None:
            active_worker._on_telemetry = _on_real_telemetry

        active_scheduler = scheduler or GreenhouseScheduler(
            active_db, active_worker
        )
        active_assistant = assistant or EdenAssistant(species_by_id=species_by_id)
        active_profiler = profiler or ProfilerWorker(
            exporter=active_exporter,
            telemetry_provider=active_worker.get_latest_telemetry,
        )

        fastapi_app.state.db = active_db
        fastapi_app.state.exporter = active_exporter
        fastapi_app.state.serial_worker = active_worker
        fastapi_app.state.scheduler = active_scheduler
        fastapi_app.state.assistant = active_assistant
        fastapi_app.state.profiler = active_profiler
        fastapi_app.state.species_by_id = species_by_id

        if start_serial and not active_worker.is_running:
            active_worker.start()
        if start_scheduler:
            await active_scheduler.start()

        try:
            yield
        finally:
            try:
                active_profiler.stop_session()
            except Exception:
                logger.exception("Error deteniendo ProfilerWorker al cerrar")
            if start_scheduler:
                await active_scheduler.stop()
            if start_serial and active_worker.is_running:
                active_worker.stop()
            try:
                active_db.backup_daily()
            except Exception:
                logger.exception("Error ejecutando respaldo automático diario de SQLite")
            if owns_db:
                active_db.close()

    fastapi_app = FastAPI(
        title="E.D.E.N. / EVA API",
        version="1.0.0",
        description="Backend local 100 % offline para invernadero mecatrónico educativo.",
        lifespan=lifespan,
    )

    # ------------------------------------------------------------------
    # Dependencias RBAC
    # ------------------------------------------------------------------
    def get_db() -> Database:
        return fastapi_app.state.db

    def get_exporter() -> ThesisCSVExporter:
        return fastapi_app.state.exporter

    def get_worker() -> SerialWorker:
        return fastapi_app.state.serial_worker

    def get_scheduler() -> GreenhouseScheduler:
        return fastapi_app.state.scheduler

    def get_assistant() -> EdenAssistant:
        return fastapi_app.state.assistant

    def get_profiler() -> ProfilerWorker:
        return fastapi_app.state.profiler

    def get_current_session(
        authorization: Optional[str] = Header(default=None),
        x_session_token: Optional[str] = Header(default=None),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        token = _extract_token(authorization, x_session_token)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token de sesión requerido.",
            )
        session = database.validate_session(token, touch=True)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sesión inválida o expirada por inactividad.",
            )
        return session

    def require_admin(
        session: Dict[str, Any] = Depends(get_current_session),
    ) -> Dict[str, Any]:
        if session["role"] != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Se requiere rol Administrador.",
            )
        return session

    def _assert_pot_access(session: Dict[str, Any], pot_id: int) -> None:
        if pot_id not in POT_IDS:
            raise HTTPException(status_code=404, detail=f"Maceta {pot_id} no existe.")
        if session["role"] == "team" and session["pot_id"] != pot_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Sin permisos para acceder a la maceta {pot_id}.",
            )

    # ------------------------------------------------------------------
    # Salud del sistema
    # ------------------------------------------------------------------
    @fastapi_app.get("/api/health")
    def health(
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        settings = database.get_settings()
        return {
            "ok": True,
            "simulation_mode": SIMULATION_MODE,
            "serial_status": worker.status,
            "active_port": worker.active_port,
            "pedagogical_mode": settings["pedagogical_mode"],
            "language": settings["language"],
            "time_of_day": resolve_time_of_day(settings["forced_time_of_day"]),
        }

    # ------------------------------------------------------------------
    # Autenticación RBAC
    # ------------------------------------------------------------------
    @fastapi_app.post("/api/auth/login")
    def login(
        payload: LoginRequest,
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        session = database.authenticate_user(payload.username, payload.password)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Usuario o contraseña incorrectos.",
            )
        settings = database.get_settings()
        return {
            **session,
            "pedagogical_mode": settings["pedagogical_mode"],
            "language": settings["language"],
        }

    @fastapi_app.post("/api/auth/pin-login")
    def pin_login(
        payload: PinLoginRequest,
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        session = database.authenticate_pot_pin(payload.pot_id, payload.pin)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="PIN de 4 dígitos incorrecto.",
            )
        pot = database.get_pot(payload.pot_id)
        move_record = None
        if worker.status == "CONNECTED":
            move_record = worker.enqueue_command(
                MoveCommand(
                    x=float(pot["center_x"]),
                    y=float(pot["center_y"]),
                    z=float(pot["center_z"]),
                )
            )
        settings = database.get_settings()
        return {
            **session,
            "pedagogical_mode": settings["pedagogical_mode"],
            "language": settings["language"],
            "move_command": _command_record_to_dict(move_record)
            if move_record is not None
            else None,
        }

    @fastapi_app.post("/api/auth/logout")
    def logout(
        authorization: Optional[str] = Header(default=None),
        x_session_token: Optional[str] = Header(default=None),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        token = _extract_token(authorization, x_session_token)
        if not token:
            raise HTTPException(status_code=401, detail="Token requerido.")
        revoked = database.revoke_session(token)
        return {"ok": revoked}

    @fastapi_app.get("/api/auth/me")
    def me(
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        settings = database.get_settings()
        return {
            **session,
            "pedagogical_mode": settings["pedagogical_mode"],
            "language": settings["language"],
            "time_of_day": resolve_time_of_day(settings["forced_time_of_day"]),
        }

    # ------------------------------------------------------------------
    # Macetas, Historial y Reiniciar Planta
    # ------------------------------------------------------------------
    @fastapi_app.get("/api/pots")
    def list_pots(
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        return database.list_pots()

    @fastapi_app.get("/api/pots/compare/history")
    def compare_pots_history(
        days: int = Query(default=7, ge=1, le=90),
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        settings = database.get_settings()
        if session["role"] != "admin" and settings["pedagogical_mode"] != "secundaria":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Gráficas comparativas disponibles solo en Modo Secundaria o Admin.",
            )
        return database.get_daily_pot_history(pot_id=None, days=days)

    @fastapi_app.get("/api/pots/{pot_id}")
    def get_pot(
        pot_id: int,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        _assert_pot_access(session, pot_id)
        return database.get_pot(pot_id)

    @fastapi_app.get("/api/pots/{pot_id}/history")
    def get_pot_history(
        pot_id: int,
        days: int = Query(default=7, ge=1, le=90),
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        _assert_pot_access(session, pot_id)
        return database.get_daily_pot_history(pot_id=pot_id, days=days)

    @fastapi_app.patch("/api/pots/{pot_id}")
    def update_pot(
        pot_id: int,
        payload: PotUpdateRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise HTTPException(status_code=404, detail="Maceta no encontrada.")
        if payload.species_id is not None and payload.species_id not in species_by_id:
            raise HTTPException(
                status_code=400, detail=f"Especie desconocida: {payload.species_id}"
            )
        updates = payload.model_dump(exclude_none=True)
        return database.update_pot(pot_id, **updates)

    @fastapi_app.post("/api/pots/{pot_id}/reset-plant")
    def reset_plant(
        pot_id: int,
        payload: ResetPlantRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise HTTPException(status_code=404, detail="Maceta no encontrada.")
        if payload.species_id not in species_by_id:
            raise HTTPException(
                status_code=400, detail=f"Especie desconocida: {payload.species_id}"
            )
        return database.reset_plant(
            pot_id=pot_id,
            new_species_id=payload.species_id,
            new_planted_date=payload.planted_date,
            notes=payload.notes,
        )

    @fastapi_app.get("/api/pots/{pot_id}/cycles")
    def list_pot_cycles(
        pot_id: int,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        if pot_id not in POT_IDS:
            raise HTTPException(status_code=404, detail="Maceta no encontrada.")
        return database.list_plant_cycles(pot_id=pot_id)

    # ------------------------------------------------------------------
    # Encarta Botánica Offline
    # ------------------------------------------------------------------
    @fastapi_app.get("/api/encarta")
    def list_encarta(
        lang: Literal["es", "en"] = Query(default="es"),
        mode: Optional[Literal["primaria", "secundaria"]] = Query(default=None),
        _session: Dict[str, Any] = Depends(get_current_session),
    ) -> Dict[str, Any]:
        items = [
            _format_encarta_species(sp, lang=lang, mode=mode)
            for sp in encarta_catalog["species"]
        ]
        return {"version": encarta_catalog["version"], "lang": lang, "species": items}

    @fastapi_app.get("/api/encarta/{species_id}")
    def get_encarta_species(
        species_id: str,
        lang: Literal["es", "en"] = Query(default="es"),
        mode: Optional[Literal["primaria", "secundaria"]] = Query(default=None),
        _session: Dict[str, Any] = Depends(get_current_session),
    ) -> Dict[str, Any]:
        sp = species_by_id.get(species_id)
        if sp is None:
            raise HTTPException(status_code=404, detail="Especie no encontrada.")
        return _format_encarta_species(sp, lang=lang, mode=mode)

    # ------------------------------------------------------------------
    # Control Mecatrónico (STOP, Riego, XYZ, Home, Park, Purga, Fan, COM)
    # ------------------------------------------------------------------
    @fastapi_app.post("/api/control/stop")
    def emergency_stop(
        session: Dict[str, Any] = Depends(get_current_session),
        worker: SerialWorker = Depends(get_worker),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        record = worker.enqueue_command(StopCommand())
        database.log_access(
            username=session["username"],
            role=session["role"],
            pot_id=session["pot_id"],
            action="EMERGENCY_STOP",
            success=True,
            detail=f"cmd_id={record.cmd_id}",
        )
        return _command_record_to_dict(record)

    @fastapi_app.post("/api/control/water")
    def water_pot(
        payload: WaterRequest,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        _assert_pot_access(session, payload.pot_id)
        settings = database.get_settings()
        ped_mode = settings["pedagogical_mode"]
        max_vol = float(settings["max_water_volume_ml"])

        telemetry = worker.get_latest_telemetry()
        if telemetry is not None and not telemetry.nivel_ok:
            database.log_watering(
                pot_id=payload.pot_id,
                username=session["username"],
                volume_target_ml=payload.volume_ml or 0.0,
                source="manual",
                status="BLOCKED_TANK_EMPTY",
                detail="Bloqueo ZP4510: 0 % agua - Rellenar tanque",
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="0 % agua - Rellenar tanque (bloqueo ZP4510).",
            )

        pot = database.get_pot(payload.pot_id)
        if session["role"] == "team" and ped_mode == "primaria":
            if not bool(settings.get("primaria_allow_watering", True)):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="El riego en Modo Primaria está deshabilitado por el docente.",
                )
            sp = species_by_id.get(pot["species_id"])
            target_vol = (
                float(sp["ideal_ranges"]["recommended_water_ml"])
                if sp is not None
                else 35.0
            )
        else:
            if payload.volume_ml is None:
                sp = species_by_id.get(pot["species_id"])
                target_vol = (
                    float(sp["ideal_ranges"]["recommended_water_ml"])
                    if sp is not None
                    else 35.0
                )
            else:
                target_vol = float(payload.volume_ml)

        if target_vol > max_vol:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"El volumen solicitado ({target_vol} mL) supera el tope de seguridad ({max_vol} mL).",
            )

        cmd = WaterCommand(pot_id=payload.pot_id, volume_ml=target_vol)
        record = worker.enqueue_command(cmd)
        database.log_watering(
            pot_id=payload.pot_id,
            username=session["username"],
            volume_target_ml=target_vol,
            source="manual",
            cmd_id=record.cmd_id,
            status="ERR" if record.estado_final == "ERR" else "DISPATCHED",
            detail=record.error_detail or "",
        )
        return _command_record_to_dict(record)

    @fastapi_app.post("/api/control/move")
    def move_cartesian(
        payload: MoveRequest,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        settings = database.get_settings()
        if session["role"] == "team":
            ped_mode = settings["pedagogical_mode"]
            if ped_mode == "primaria":
                if not bool(settings.get("primaria_allow_cartesian", False)):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Movimiento cartesiano en Modo Primaria deshabilitado por el docente.",
                    )
            elif ped_mode == "secundaria" and bool(
                settings.get("secundaria_enforce_quadrant", True)
            ):
                pot = database.get_pot(int(session["pot_id"]))
                in_x = pot["quadrant_x_min"] <= payload.x <= pot["quadrant_x_max"]
                in_y = pot["quadrant_y_min"] <= payload.y <= pot["quadrant_y_max"]
                if not (in_x and in_y):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Coordenadas ({payload.x}, {payload.y}) fuera del cuadrante asignado.",
                    )

        record = worker.enqueue_command(
            MoveCommand(x=payload.x, y=payload.y, z=payload.z)
        )
        return _command_record_to_dict(record)

    @fastapi_app.post("/api/control/home")
    def home_axes(
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        return _command_record_to_dict(worker.enqueue_command(HomeCommand()))

    @fastapi_app.post("/api/control/park")
    def park_axes(
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        return _command_record_to_dict(worker.enqueue_command(ParkCommand()))

    @fastapi_app.post("/api/control/purge")
    def purge_pump(
        payload: PurgeRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        telemetry = worker.get_latest_telemetry()
        if telemetry is not None and not telemetry.nivel_ok:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="0 % agua - Rellenar tanque (bloqueo ZP4510).",
            )
        return _command_record_to_dict(
            worker.enqueue_command(PurgeCommand(duration_s=payload.duration_s))
        )

    @fastapi_app.post("/api/control/fan")
    def control_fan(
        payload: FanRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
        sched: GreenhouseScheduler = Depends(get_scheduler),
    ) -> Dict[str, Any]:
        sched.set_fan_manual_override(payload.manual_override, payload.state)
        record = worker.enqueue_command(FanCommand(state=payload.state))
        return {
            **_command_record_to_dict(record),
            "fan_manual_override": sched.fan_manual_override,
            "fan_state": sched.fan_state,
        }

    @fastapi_app.post("/api/control/water-thirsty")
    def water_thirsty_pots(
        admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        telemetry = worker.get_latest_telemetry()
        if telemetry is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Sin telemetría real disponible (Arduino desconectado).",
            )
        if not telemetry.nivel_ok:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="0 % agua - Rellenar tanque (bloqueo ZP4510).",
            )

        settings = database.get_settings()
        max_vol = float(settings["max_water_volume_ml"])
        hum_map = {
            1: telemetry.hum_m1,
            2: telemetry.hum_m2,
            3: telemetry.hum_m3,
            4: telemetry.hum_m4,
        }
        dispatched: List[Dict[str, Any]] = []
        for pot in database.list_pots():
            pid = int(pot["pot_id"])
            sp = species_by_id.get(pot["species_id"])
            if sp is None:
                continue
            min_hum = float(sp["ideal_ranges"]["soil_moisture_min_pct"])
            if hum_map[pid] < min_hum:
                vol = min(float(sp["ideal_ranges"]["recommended_water_ml"]), max_vol)
                rec = worker.enqueue_command(WaterCommand(pot_id=pid, volume_ml=vol))
                database.log_watering(
                    pot_id=pid,
                    username=admin["username"],
                    volume_target_ml=vol,
                    source="water_thirsty",
                    cmd_id=rec.cmd_id,
                    status="ERR" if rec.estado_final == "ERR" else "DISPATCHED",
                    detail=f"humedad={hum_map[pid]}% < minimo={min_hum}%",
                )
                dispatched.append({"pot_id": pid, **_command_record_to_dict(rec)})
        return {"dispatched": dispatched}

    @fastapi_app.get("/api/serial/ports")
    def get_serial_ports(
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        return {
            "status": worker.status,
            "active_port": worker.active_port,
            "manual_port": worker.manual_port,
            "ports": list_serial_ports(),
        }

    @fastapi_app.post("/api/serial/port")
    def select_serial_port(
        payload: SerialPortRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        worker: SerialWorker = Depends(get_worker),
    ) -> Dict[str, Any]:
        worker.set_port(payload.port)
        return {
            "ok": True,
            "manual_port": worker.manual_port,
            "status": worker.status,
        }

    # ------------------------------------------------------------------
    # Rutinas Horarias
    # ------------------------------------------------------------------
    @fastapi_app.get("/api/schedules")
    def list_schedules(
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        pot_filter = session["pot_id"] if session["role"] == "team" else None
        return database.list_schedules(pot_id=pot_filter)

    @fastapi_app.post("/api/schedules", status_code=status.HTTP_201_CREATED)
    def create_schedule(
        payload: ScheduleCreateRequest,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        _assert_pot_access(session, payload.pot_id)
        settings = database.get_settings()
        if session["role"] == "team" and settings["pedagogical_mode"] != "secundaria":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Solo Admin o alumnos en Modo Secundaria pueden programar rutinas horarias.",
            )
        max_vol = float(settings["max_water_volume_ml"])
        if payload.volume_ml > max_vol:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"El volumen ({payload.volume_ml} mL) supera el tope ({max_vol} mL).",
            )
        return database.create_schedule(
            pot_id=payload.pot_id,
            time_hhmm=payload.time_hhmm,
            volume_ml=payload.volume_ml,
            days_of_week=payload.days_of_week,
            enabled=payload.enabled,
            created_by=session["username"],
        )

    @fastapi_app.patch("/api/schedules/{schedule_id}")
    def update_schedule(
        schedule_id: int,
        payload: ScheduleUpdateRequest,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        existing = database.get_schedule(schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Rutina no encontrada.")
        _assert_pot_access(session, int(existing["pot_id"]))
        settings = database.get_settings()
        if session["role"] == "team" and settings["pedagogical_mode"] != "secundaria":
            raise HTTPException(status_code=403, detail="Permiso denegado en Modo Primaria.")
        if payload.volume_ml is not None and payload.volume_ml > float(
            settings["max_water_volume_ml"]
        ):
            raise HTTPException(status_code=400, detail="Volumen excede el tope permitido.")
        updated = database.update_schedule(
            schedule_id, **payload.model_dump(exclude_none=True)
        )
        assert updated is not None
        return updated

    @fastapi_app.delete("/api/schedules/{schedule_id}")
    def delete_schedule(
        schedule_id: int,
        session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        existing = database.get_schedule(schedule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Rutina no encontrada.")
        _assert_pot_access(session, int(existing["pot_id"]))
        settings = database.get_settings()
        if session["role"] == "team" and settings["pedagogical_mode"] != "secundaria":
            raise HTTPException(status_code=403, detail="Permiso denegado en Modo Primaria.")
        return {"deleted": database.delete_schedule(schedule_id)}

    # ------------------------------------------------------------------
    # Admin, Configuración, Logs y Evidencias de Tesis
    # ------------------------------------------------------------------
    @fastapi_app.get("/api/admin/settings")
    def get_admin_settings(
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        return database.get_settings()

    @fastapi_app.patch("/api/admin/settings")
    def update_admin_settings(
        payload: SettingsUpdateRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        updates = payload.model_dump(exclude_none=True)
        return database.update_settings(updates)

    @fastapi_app.put("/api/admin/credentials")
    def update_admin_credentials(
        payload: AdminCredentialsRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        return database.update_admin_credentials(payload.username, payload.password)

    @fastapi_app.put("/api/admin/pots/{pot_id}/pin")
    def update_pot_pin(
        pot_id: int,
        payload: PotPinUpdateRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise HTTPException(status_code=404, detail="Maceta no encontrada.")
        return database.update_pot_pin(pot_id, payload.pin)

    @fastapi_app.get("/api/admin/logs/access")
    def get_access_logs(
        limit: int = Query(default=100, ge=1, le=500),
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        return database.list_access_logs(limit=limit)

    @fastapi_app.get("/api/admin/logs/watering")
    def get_watering_logs(
        pot_id: Optional[int] = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> List[Dict[str, Any]]:
        return database.list_watering_logs(pot_id=pot_id, limit=limit)

    @fastapi_app.post("/api/admin/backup")
    def trigger_backup(
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        backup_path = database.backup_daily()
        return {"ok": True, "backup_path": str(backup_path)}

    @fastapi_app.get("/api/thesis/perturbation")
    def get_perturbation(
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        return {"label": database.get_setting("active_session_label", "normal")}

    @fastapi_app.put("/api/thesis/perturbation")
    def set_perturbation(
        payload: PerturbationRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        updated = database.update_settings({"active_session_label": payload.label})
        return {"label": updated["active_session_label"]}

    @fastapi_app.get("/api/thesis/dosificacion")
    def list_dosificacion(
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        trials = database.list_dosificacion_trials()
        enriched = [enrich_dosificacion_trial(t) for t in trials]
        summary = compute_dosificacion_metrics(trials)
        return {"trials": enriched, "summary": summary}

    @fastapi_app.post("/api/thesis/dosificacion", status_code=status.HTTP_201_CREATED)
    def add_dosificacion(
        payload: DosificacionTrialRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
        exp: ThesisCSVExporter = Depends(get_exporter),
    ) -> Dict[str, Any]:
        trial = database.add_dosificacion_trial(
            ensayo_id=payload.ensayo_id,
            pot_id=payload.pot_id,
            volumen_objetivo_ml=payload.volumen_objetivo_ml,
            volumen_sensor_vp_ml=payload.volumen_sensor_vp_ml,
            pulsos_flujo=payload.pulsos_flujo,
            volumen_probeta_vr_ml=payload.volumen_probeta_vr_ml,
            cmd_id=payload.cmd_id,
            notes=payload.notes,
        )
        exp.append_dosificacion(
            ensayo_id=payload.ensayo_id,
            maceta=payload.pot_id,
            volumen_objetivo_ml=payload.volumen_objetivo_ml,
            volumen_sensor_Vp_ml=payload.volumen_sensor_vp_ml,
            pulsos_flujo=payload.pulsos_flujo,
            volumen_probeta_Vr_ml=payload.volumen_probeta_vr_ml,
        )
        all_trials = database.list_dosificacion_trials()
        return {
            **enrich_dosificacion_trial(trial),
            "summary": compute_dosificacion_metrics(all_trials),
        }

    # ------------------------------------------------------------------
    # Fase 4: Edge AI Local (EVA), Perfilador 4 Escenarios y Eval-IA
    # ------------------------------------------------------------------
    @fastapi_app.post("/api/ai/chat")
    async def ai_chat(
        payload: AIChatRequest,
        _session: Dict[str, Any] = Depends(get_current_session),
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
        exp: ThesisCSVExporter = Depends(get_exporter),
        eden_ai: EdenAssistant = Depends(get_assistant),
        prof: ProfilerWorker = Depends(get_profiler),
    ) -> Dict[str, Any]:
        audio_bytes: Optional[bytes] = None
        if payload.audio_base64:
            try:
                audio_bytes = base64.b64decode(payload.audio_base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="audio_base64 inválido.",
                ) from exc

        if not (payload.text and payload.text.strip()) and not audio_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Debe enviar texto o audio_base64 para consultar a EVA.",
            )

        settings = database.get_settings()
        mode = payload.mode or str(settings.get("pedagogical_mode", "primaria"))
        lang = payload.lang or str(settings.get("language", "es"))
        telemetry = (
            worker.get_latest_telemetry() if worker.status == "CONNECTED" else None
        )
        recent_telemetry = database.get_recent_telemetry(limit=30)
        watering_logs = database.list_watering_logs(limit=40)
        pots = database.list_pots()

        audio_out_path: Optional[Path] = None
        if payload.save_audio_file:
            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            audio_out_path = EXPORTS_DIR / "audio" / f"eva_{ts_tag}.wav"

        response = await asyncio.to_thread(
            eden_ai.chat,
            text=payload.text,
            audio_bytes=audio_bytes,
            mode=mode,
            lang=lang,
            telemetry=telemetry,
            recent_telemetry=recent_telemetry,
            watering_logs=watering_logs,
            pots=pots,
            species_by_id=species_by_id,
            synthesize_audio=payload.synthesize_audio,
            speech_rate=payload.speech_rate,
            save_audio_path=audio_out_path,
        )

        if prof.is_recording:
            prof.record_inference_sample(
                stt_ms=response.stt_ms,
                llm_ms=response.llm_ms,
                tts_ms=response.tts_ms,
                total_ia_ms=response.total_ia_ms,
            )

        if payload.log_for_eval:
            eval_row = database.add_ia_eval_log(
                pregunta=response.pregunta,
                snapshot_telemetria_real=response.snapshot_telemetria_real,
                respuesta_llm=response.respuesta_texto,
                stt_ms=response.stt_ms,
                llm_ms=response.llm_ms,
                tts_ms=response.tts_ms,
            )
            exp.append_consulta_ia(
                consulta_id=int(eval_row["consulta_id"]),
                pregunta=eval_row["pregunta"],
                snapshot_telemetria_real=eval_row["snapshot_telemetria_real"],
                respuesta_llm=eval_row["respuesta_llm"],
                stt_ms=eval_row["stt_ms"],
                llm_ms=eval_row["llm_ms"],
                tts_ms=eval_row["tts_ms"],
                timestamp=eval_row["timestamp"],
            )

        return response.to_dict()

    @fastapi_app.get("/api/thesis/profiler")
    def get_profiler_status(
        _admin: Dict[str, Any] = Depends(require_admin),
        prof: ProfilerWorker = Depends(get_profiler),
    ) -> Dict[str, Any]:
        return prof.get_status()

    @fastapi_app.post("/api/thesis/profiler")
    def control_profiler(
        payload: ProfilerControlRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        prof: ProfilerWorker = Depends(get_profiler),
    ) -> Dict[str, Any]:
        if payload.action == "start":
            if payload.escenario is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Debe indicar `escenario` para iniciar el perfilador.",
                )
            return prof.start_session(
                payload.escenario,
                duration_s=payload.duration_s,
                sample_interval_s=payload.sample_interval_s,
            )
        return prof.stop_session()

    @fastapi_app.post("/api/thesis/profiler/start")
    def start_profiler(
        payload: ProfilerStartRequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        prof: ProfilerWorker = Depends(get_profiler),
    ) -> Dict[str, Any]:
        return prof.start_session(
            payload.escenario,
            duration_s=payload.duration_s,
            sample_interval_s=payload.sample_interval_s,
        )

    @fastapi_app.post("/api/thesis/profiler/stop")
    def stop_profiler(
        _admin: Dict[str, Any] = Depends(require_admin),
        prof: ProfilerWorker = Depends(get_profiler),
    ) -> Dict[str, Any]:
        return prof.stop_session()

    @fastapi_app.get("/api/thesis/eval-ia")
    def list_eval_ia(
        limit: int = Query(default=100, ge=1, le=500),
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
    ) -> Dict[str, Any]:
        return {
            "summary": database.get_ia_eval_summary(50),
            "logs": database.list_ia_eval_logs(limit=limit),
        }

    @fastapi_app.post("/api/thesis/eval-ia", status_code=status.HTTP_201_CREATED)
    def add_eval_ia(
        payload: EvalIARequest,
        _admin: Dict[str, Any] = Depends(require_admin),
        database: Database = Depends(get_db),
        worker: SerialWorker = Depends(get_worker),
        exp: ThesisCSVExporter = Depends(get_exporter),
        eden_ai: EdenAssistant = Depends(get_assistant),
    ) -> Dict[str, Any]:
        snapshot = payload.snapshot_telemetria_real
        if snapshot is None:
            telemetry = (
                worker.get_latest_telemetry()
                if worker.status == "CONNECTED"
                else None
            )
            snapshot = eden_ai.build_telemetry_snapshot(telemetry)

        record = database.add_ia_eval_log(
            pregunta=payload.pregunta,
            snapshot_telemetria_real=snapshot,
            respuesta_llm=payload.respuesta_llm,
            stt_ms=payload.stt_ms,
            llm_ms=payload.llm_ms,
            tts_ms=payload.tts_ms,
            interpretacion=payload.interpretacion,
            recuperacion_datos=payload.recuperacion_datos,
            coherencia=payload.coherencia,
            fidelidad=payload.fidelidad,
            consulta_id=payload.consulta_id,
        )
        exp.append_consulta_ia(
            consulta_id=int(record["consulta_id"]),
            pregunta=record["pregunta"],
            snapshot_telemetria_real=record["snapshot_telemetria_real"],
            respuesta_llm=record["respuesta_llm"],
            stt_ms=record["stt_ms"],
            llm_ms=record["llm_ms"],
            tts_ms=record["tts_ms"],
            interpretacion=(
                "" if record["interpretacion"] is None else record["interpretacion"]
            ),
            recuperacion_datos=(
                ""
                if record["recuperacion_datos"] is None
                else record["recuperacion_datos"]
            ),
            coherencia="" if record["coherencia"] is None else record["coherencia"],
            fidelidad="" if record["fidelidad"] is None else record["fidelidad"],
            timestamp=record["timestamp"],
        )
        return {
            "record": record,
            "summary": database.get_ia_eval_summary(50),
        }

    @fastapi_app.post("/api/thesis/charts/generate")
    async def generate_charts_endpoint(
        _admin: Dict[str, Any] = Depends(require_admin),
        exp: ThesisCSVExporter = Depends(get_exporter),
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            generate_thesis_charts,
            exports_dir=exp.exports_dir,
        )

    @fastapi_app.post("/api/thesis/open-exports")
    def open_exports_endpoint(
        _admin: Dict[str, Any] = Depends(require_admin),
        exp: ThesisCSVExporter = Depends(get_exporter),
    ) -> Dict[str, Any]:
        return open_folder_in_explorer(exp.exports_dir)

    @fastapi_app.get("/api/ai/voices")
    def list_ai_voices(
        _session: Dict[str, Any] = Depends(get_current_session),
        eden_ai: EdenAssistant = Depends(get_assistant),
    ) -> Dict[str, Any]:
        voices: List[Dict[str, str]] = []
        if eden_ai.tts_dir.is_dir():
            for onnx_file in sorted(eden_ai.tts_dir.glob("*.onnx")):
                voices.append({"id": onnx_file.stem, "filename": onnx_file.name})
        return {
            "voices": voices,
            "model_tier": eden_ai.model_tier,
        }

    # ------------------------------------------------------------------
    # WebSocket de Telemetría 1 Hz
    # ------------------------------------------------------------------
    @fastapi_app.websocket("/ws/telemetry")
    async def ws_telemetry(websocket: WebSocket) -> None:
        await websocket.accept()
        database: Database = fastapi_app.state.db
        worker: SerialWorker = fastapi_app.state.serial_worker
        try:
            while True:
                settings = database.get_settings()
                connected = worker.status == "CONNECTED"
                telemetry = worker.get_latest_telemetry() if connected else None
                payload = {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "status": worker.status,
                    "connected": connected,
                    "active_port": worker.active_port,
                    "simulation_mode": SIMULATION_MODE,
                    "time_of_day": resolve_time_of_day(settings["forced_time_of_day"]),
                    "alerts": evaluate_alerts(telemetry, settings),
                    "telemetry": telemetry.model_dump() if telemetry is not None else None,
                }
                await websocket.send_json(payload)
                await asyncio.sleep(ws_interval_s)
        except WebSocketDisconnect:
            return

    # ------------------------------------------------------------------
    # Frontend HMI Local 100 % Offline (StaticFiles en /)
    # ------------------------------------------------------------------
    resolved_frontend = (frontend_dir or FRONTEND_DIR).resolve()
    if resolved_frontend.is_dir():
        fastapi_app.mount(
            "/",
            StaticFiles(directory=str(resolved_frontend), html=True),
            name="frontend",
        )

    return fastapi_app


app = create_app()
