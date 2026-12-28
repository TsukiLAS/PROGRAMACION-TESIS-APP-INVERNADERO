"""Exportadores CSV de evidencias de tesis (Sección 5 de AGENTS.md).

Inicializa y escribe filas de forma thread-safe en los 5 archivos CSV dentro de
`/data/exports/`:
1. `telemetria.csv`
2. `dosificacion.csv`
3. `perfilador.csv`
4. `ordenes_hmi.csv`
5. `consultas_ia.csv`
"""

from __future__ import annotations

import csv
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, Final, List, Optional, Tuple, Union

from backend.core.config import EXPORTS_DIR, POT_IDS
from backend.core.protocol import TelemetryPacket

TELEMETRIA_FILENAME: Final[str] = "telemetria.csv"
DOSIFICACION_FILENAME: Final[str] = "dosificacion.csv"
PERFILADOR_FILENAME: Final[str] = "perfilador.csv"
ORDENES_HMI_FILENAME: Final[str] = "ordenes_hmi.csv"
CONSULTAS_IA_FILENAME: Final[str] = "consultas_ia.csv"

TELEMETRIA_HEADERS: Final[List[str]] = [
    "timestamp",
    "temp_c",
    "hum_rel_pct",
    "hum_m1",
    "hum_m2",
    "hum_m3",
    "hum_m4",
    "temp_m1",
    "temp_m2",
    "temp_m3",
    "temp_m4",
    "flujo_ml",
    "nivel_ok",
    "voltaje_v",
    "corriente_a",
    "potencia_w",
    "pos_x",
    "pos_y",
    "pos_z",
    "estado_fsm",
    "etiqueta_sesion",
]

DOSIFICACION_HEADERS: Final[List[str]] = [
    "ensayo_id",
    "maceta",
    "volumen_objetivo_ml",
    "volumen_sensor_Vp_ml",
    "pulsos_flujo",
    "volumen_probeta_Vr_ml",
]

PERFILADOR_HEADERS: Final[List[str]] = [
    "escenario",
    "stt_ms",
    "llm_ms",
    "tts_ms",
    "total_ia_ms",
    "cpu_pct",
    "ram_mb",
    "potencia_w",
]

ORDENES_HMI_HEADERS: Final[List[str]] = [
    "cmd_id",
    "comando",
    "t_envio",
    "t_ack",
    "t_done",
    "latencia_ms",
    "estado_final",
]

CONSULTAS_IA_HEADERS: Final[List[str]] = [
    "consulta_id",
    "timestamp",
    "pregunta",
    "snapshot_telemetria_real",
    "respuesta_llm",
    "stt_ms",
    "llm_ms",
    "tts_ms",
    "interpretacion",
    "recuperacion_datos",
    "coherencia",
    "fidelidad",
]

CSV_SCHEMAS: Final[Dict[str, List[str]]] = {
    TELEMETRIA_FILENAME: TELEMETRIA_HEADERS,
    DOSIFICACION_FILENAME: DOSIFICACION_HEADERS,
    PERFILADOR_FILENAME: PERFILADOR_HEADERS,
    ORDENES_HMI_FILENAME: ORDENES_HMI_HEADERS,
    CONSULTAS_IA_FILENAME: CONSULTAS_IA_HEADERS,
}

VALID_PROFILER_SCENARIOS: Final[Tuple[str, ...]] = (
    "1_reposo",
    "2_movimiento_sin_ia",
    "3_solo_ia",
    "4_simultaneo",
)


def _pc_now_iso() -> str:
    """Retorna la fecha/hora local del reloj de la PC en formato ISO-8601."""
    return datetime.now().isoformat(timespec="seconds")


class ThesisCSVExporter:
    """Gestor thread-safe de los 5 archivos CSV de evidencias de tesis."""

    def __init__(
        self,
        exports_dir: Optional[Path] = None,
        *,
        init_files: bool = True,
    ) -> None:
        self.exports_dir: Path = (exports_dir or EXPORTS_DIR).resolve()
        self._lock = threading.Lock()
        if init_files:
            self.initialize_all()

    def get_path(self, filename: str) -> Path:
        if filename not in CSV_SCHEMAS:
            raise ValueError(f"Archivo CSV no reconocido: {filename}")
        return self.exports_dir / filename

    def initialize_all(self) -> Dict[str, Path]:
        """Crea los 5 CSV con sus encabezados si no existen o están vacíos."""
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        paths: Dict[str, Path] = {}
        with self._lock:
            for filename, headers in CSV_SCHEMAS.items():
                path = self.exports_dir / filename
                self._ensure_header_unlocked(path, headers)
                paths[filename] = path
        return paths

    def _ensure_header_unlocked(self, path: Path, headers: List[str]) -> None:
        if path.exists() and path.stat().st_size > 0:
            return
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(headers)

    def _append_row(self, filename: str, row: List[object]) -> Path:
        headers = CSV_SCHEMAS[filename]
        if len(row) != len(headers):
            raise ValueError(
                f"Cantidad de columnas inválida para {filename}: "
                f"esperado {len(headers)}, recibido {len(row)}."
            )
        path = self.exports_dir / filename
        with self._lock:
            self.exports_dir.mkdir(parents=True, exist_ok=True)
            self._ensure_header_unlocked(path, headers)
            with path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(row)
        return path

    def append_telemetry(
        self,
        packet: TelemetryPacket,
        etiqueta_sesion: str = "normal",
        timestamp: Optional[str] = None,
    ) -> Path:
        """Registra una fila de telemetría real (1 Hz) en `telemetria.csv`."""
        ts = timestamp or packet.timestamp or _pc_now_iso()
        row: List[object] = [
            ts,
            packet.temp_c,
            packet.hum_rel_pct,
            packet.hum_m1,
            packet.hum_m2,
            packet.hum_m3,
            packet.hum_m4,
            packet.temp_m1,
            packet.temp_m2,
            packet.temp_m3,
            packet.temp_m4,
            packet.flujo_ml,
            packet.nivel_ok,
            packet.voltaje_v,
            packet.corriente_a,
            packet.potencia_w,
            packet.pos_x,
            packet.pos_y,
            packet.pos_z,
            packet.estado_fsm,
            etiqueta_sesion,
        ]
        return self._append_row(TELEMETRIA_FILENAME, row)

    def append_dosificacion(
        self,
        ensayo_id: int,
        maceta: int,
        volumen_objetivo_ml: float,
        volumen_sensor_Vp_ml: float,
        pulsos_flujo: int,
        volumen_probeta_Vr_ml: Optional[float] = None,
    ) -> Path:
        """Registra un ensayo de dosificación hídrica en `dosificacion.csv`."""
        if maceta not in POT_IDS:
            raise ValueError(f"Maceta inválida ({maceta}). Debe estar en {POT_IDS}.")
        vr_val: Union[float, str] = (
            "" if volumen_probeta_Vr_ml is None else volumen_probeta_Vr_ml
        )
        row: List[object] = [
            ensayo_id,
            maceta,
            volumen_objetivo_ml,
            volumen_sensor_Vp_ml,
            pulsos_flujo,
            vr_val,
        ]
        return self._append_row(DOSIFICACION_FILENAME, row)

    def append_perfilador(
        self,
        escenario: str,
        stt_ms: float,
        llm_ms: float,
        tts_ms: float,
        cpu_pct: float,
        ram_mb: float,
        potencia_w: float,
        total_ia_ms: Optional[float] = None,
    ) -> Path:
        """Registra una muestra del perfilador computacional/energético en `perfilador.csv`."""
        if escenario not in VALID_PROFILER_SCENARIOS:
            raise ValueError(
                f"Escenario inválido ({escenario}). "
                f"Valores permitidos: {VALID_PROFILER_SCENARIOS}"
            )
        total_ms = (
            round(stt_ms + llm_ms + tts_ms, 3)
            if total_ia_ms is None
            else total_ia_ms
        )
        row: List[object] = [
            escenario,
            stt_ms,
            llm_ms,
            tts_ms,
            total_ms,
            cpu_pct,
            ram_mb,
            potencia_w,
        ]
        return self._append_row(PERFILADOR_FILENAME, row)

    def append_orden_hmi(
        self,
        cmd_id: str,
        comando: str,
        t_envio: str,
        t_ack: Optional[str],
        t_done: Optional[str],
        latencia_ms: Optional[float],
        estado_final: str,
    ) -> Path:
        """Registra la trazabilidad de una orden HMI en `ordenes_hmi.csv`."""
        row: List[object] = [
            cmd_id,
            comando,
            t_envio,
            "" if t_ack is None else t_ack,
            "" if t_done is None else t_done,
            "" if latencia_ms is None else latencia_ms,
            estado_final,
        ]
        return self._append_row(ORDENES_HMI_FILENAME, row)

    def append_consulta_ia(
        self,
        consulta_id: int,
        pregunta: str,
        snapshot_telemetria_real: str,
        respuesta_llm: str,
        stt_ms: float,
        llm_ms: float,
        tts_ms: float,
        interpretacion: Union[int, str] = "",
        recuperacion_datos: Union[int, str] = "",
        coherencia: Union[int, str] = "",
        fidelidad: Union[int, str] = "",
        timestamp: Optional[str] = None,
    ) -> Path:
        """Registra una consulta evaluada de EVA en `consultas_ia.csv`."""
        ts = timestamp or _pc_now_iso()
        row: List[object] = [
            consulta_id,
            ts,
            pregunta,
            snapshot_telemetria_real,
            respuesta_llm,
            stt_ms,
            llm_ms,
            tts_ms,
            interpretacion,
            recuperacion_datos,
            coherencia,
            fidelidad,
        ]
        return self._append_row(CONSULTAS_IA_FILENAME, row)
