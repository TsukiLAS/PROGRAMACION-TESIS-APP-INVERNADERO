"""Contrato JSON estricto (NDJSON 115200 baud) entre PC y Arduino.

Define los modelos Pydantic v2 para:
- Telemetría 1 Hz desde Arduino hacia PC (incluyendo `press_hpa` opcional del BME280).
- Comandos desde PC hacia Arduino con `cmd_id` único (`CMD-0001`, ...).
- Respuestas desde Arduino hacia PC (`ACK`, `DONE`, `ERR`).
"""

from __future__ import annotations

import threading
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from backend.core.config import (
    AXIS_X_MAX_MM,
    AXIS_X_MIN_MM,
    AXIS_Y_MAX_MM,
    AXIS_Y_MIN_MM,
    AXIS_Z_MAX_MM,
    AXIS_Z_MIN_MM,
    DEFAULT_MAX_WATER_VOLUME_ML,
)

CMD_ID_PATTERN = r"^CMD-\d{4,}$"

FSMState = Literal[
    "IDLE",
    "HOMING",
    "MOVING",
    "WATERING",
    "PURGING",
    "PARKING",
    "EMERGENCY_STOP",
    "ERROR",
    "DISCONNECTED",
]


class CommandIdGenerator:
    """Generador thread-safe de identificadores únicos de comando (`CMD-0001`)."""

    def __init__(self, start: int = 1) -> None:
        if start < 1:
            raise ValueError("El contador inicial de cmd_id debe ser >= 1.")
        self._counter = start - 1
        self._lock = threading.Lock()

    def next_id(self) -> str:
        with self._lock:
            self._counter += 1
            return f"CMD-{self._counter:04d}"

    def reset(self, start: int = 1) -> None:
        if start < 1:
            raise ValueError("El contador inicial de cmd_id debe ser >= 1.")
        with self._lock:
            self._counter = start - 1


default_cmd_id_generator = CommandIdGenerator()


# ---------------------------------------------------------------------------
# Telemetría 1 Hz (Arduino -> PC)
# ---------------------------------------------------------------------------
class TelemetryPacket(BaseModel):
    """Paquete de telemetría de sensores reales emitido a 1 Hz."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["TELEMETRY"] = "TELEMETRY"
    timestamp: Optional[str] = None

    # Ambiente (BME280 en I2C 0x76)
    temp_c: float = Field(..., ge=-40.0, le=85.0)
    hum_rel_pct: float = Field(..., ge=0.0, le=100.0)
    press_hpa: Optional[float] = Field(default=None, ge=300.0, le=1100.0)

    # Humedad capacitiva de sustrato (A5, A9, A10, A11)
    hum_m1: float = Field(..., ge=0.0, le=100.0)
    hum_m2: float = Field(..., ge=0.0, le=100.0)
    hum_m3: float = Field(..., ge=0.0, le=100.0)
    hum_m4: float = Field(..., ge=0.0, le=100.0)

    # Temperatura de sustrato DS18B20 (D40)
    temp_m1: float = Field(..., ge=-55.0, le=125.0)
    temp_m2: float = Field(..., ge=-55.0, le=125.0)
    temp_m3: float = Field(..., ge=-55.0, le=125.0)
    temp_m4: float = Field(..., ge=-55.0, le=125.0)

    # Flujo YF-S201 (D2) y nivel de tanque ZP4510 (D42)
    flujo_ml: float = Field(..., ge=0.0)
    nivel_ok: bool

    # Monitoreo energético INA219 (I2C 0x40, línea 12 VDC)
    voltaje_v: float = Field(..., ge=0.0, le=26.0)
    corriente_a: float = Field(..., ge=0.0, le=20.0)
    potencia_w: float = Field(..., ge=0.0, le=300.0)

    # Posición cartesiana NEMA 17 (400 x 400 x 250 mm)
    pos_x: float = Field(..., ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    pos_y: float = Field(..., ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)
    pos_z: float = Field(..., ge=AXIS_Z_MIN_MM, le=AXIS_Z_MAX_MM)

    estado_fsm: FSMState


# ---------------------------------------------------------------------------
# Comandos (PC -> Arduino)
# ---------------------------------------------------------------------------
class _BaseCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cmd_id: str = Field(
        default_factory=default_cmd_id_generator.next_id,
        pattern=CMD_ID_PATTERN,
    )


class WaterCommand(_BaseCommand):
    cmd: Literal["WATER"] = "WATER"
    pot_id: int = Field(..., ge=1, le=4)
    volume_ml: float = Field(..., gt=0.0, le=DEFAULT_MAX_WATER_VOLUME_ML)


class MoveCommand(_BaseCommand):
    cmd: Literal["MOVE"] = "MOVE"
    x: float = Field(..., ge=AXIS_X_MIN_MM, le=AXIS_X_MAX_MM)
    y: float = Field(..., ge=AXIS_Y_MIN_MM, le=AXIS_Y_MAX_MM)
    z: float = Field(..., ge=AXIS_Z_MIN_MM, le=AXIS_Z_MAX_MM)


class HomeCommand(_BaseCommand):
    cmd: Literal["HOME"] = "HOME"


class ParkCommand(_BaseCommand):
    cmd: Literal["PARK"] = "PARK"


class FanCommand(_BaseCommand):
    cmd: Literal["FAN"] = "FAN"
    state: bool


class PurgeCommand(_BaseCommand):
    cmd: Literal["PURGE"] = "PURGE"
    duration_s: float = Field(default=3.0, gt=0.0, le=30.0)


class StopCommand(_BaseCommand):
    cmd: Literal["STOP"] = "STOP"


class StatusCommand(_BaseCommand):
    cmd: Literal["STATUS"] = "STATUS"


SerialCommand = Annotated[
    Union[
        WaterCommand,
        MoveCommand,
        HomeCommand,
        ParkCommand,
        FanCommand,
        PurgeCommand,
        StopCommand,
        StatusCommand,
    ],
    Field(discriminator="cmd"),
]


def serialize_command(command: SerialCommand) -> str:
    """Serializa un comando a una línea NDJSON lista para enviar por serial."""
    return command.model_dump_json() + "\n"


# ---------------------------------------------------------------------------
# Respuestas de ciclo de confirmación (Arduino -> PC)
# ---------------------------------------------------------------------------
class AckResponse(BaseModel):
    """Confirmación de recepción del comando en Arduino."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["ACK"] = "ACK"
    cmd_id: str = Field(..., pattern=CMD_ID_PATTERN)
    ok: bool = True


class DoneResponse(BaseModel):
    """Confirmación de finalización física de la acción en Arduino."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["DONE"] = "DONE"
    cmd_id: str = Field(..., pattern=CMD_ID_PATTERN)
    ok: bool = True
    volume_ml: Optional[float] = Field(default=None, ge=0.0)
    pulses: Optional[int] = Field(default=None, ge=0)


class ErrResponse(BaseModel):
    """Reporte de error físico o lógico devuelto por Arduino."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["ERR"] = "ERR"
    cmd_id: str = Field(..., pattern=CMD_ID_PATTERN)
    error: str = Field(..., min_length=1)
    detail: Optional[str] = None


ArduinoMessage = Annotated[
    Union[TelemetryPacket, AckResponse, DoneResponse, ErrResponse],
    Field(discriminator="type"),
]

_ARDUINO_MESSAGE_ADAPTER: TypeAdapter[ArduinoMessage] = TypeAdapter(ArduinoMessage)


def parse_arduino_line(raw_line: str) -> ArduinoMessage:
    """Valida una línea NDJSON recibida desde Arduino y retorna el modelo tipado."""
    cleaned = raw_line.strip()
    if not cleaned:
        raise ValueError("La línea serial recibida está vacía.")
    return _ARDUINO_MESSAGE_ADAPTER.validate_json(cleaned)
