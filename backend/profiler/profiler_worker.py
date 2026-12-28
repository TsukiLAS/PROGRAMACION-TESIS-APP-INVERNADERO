"""Perfilador computacional y energético en hilo independiente para E.D.E.N.

Registra automáticamente en `perfilador.csv`:
- % CPU (`psutil.cpu_percent`), memoria RAM en MB (`psutil.Process().memory_info().rss`)
- Potencia en W (lectura real del INA219 cuando el Arduino está conectado)
- Latencias de inferencia en ms (STT, LLM, TTS y total_ia_ms)
- Timestamps exactos en el historial de sesión en memoria

Soporta los 4 escenarios experimentales de tesis:
`1_reposo`, `2_movimiento_sin_ia`, `3_solo_ia`, `4_simultaneo`.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import psutil

from backend.core.protocol import TelemetryPacket
from backend.db.exporters import (
    PERFILADOR_FILENAME,
    ThesisCSVExporter,
    VALID_PROFILER_SCENARIOS,
)

logger = logging.getLogger(__name__)


def _now_iso_ms() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


class ProfilerWorker:
    """Muestreador thread-safe para los 4 escenarios de perfilamiento de tesis."""

    def __init__(
        self,
        exporter: ThesisCSVExporter,
        telemetry_provider: Optional[Callable[[], Optional[TelemetryPacket]]] = None,
        sample_interval_s: float = 1.0,
    ) -> None:
        self._exporter = exporter
        self._telemetry_provider = telemetry_provider
        self._default_interval_s = max(0.05, float(sample_interval_s))

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._process = psutil.Process(os.getpid())

        # Inicializa lectura base de CPU para que las muestras siguientes no sean 0.0
        psutil.cpu_percent(interval=None)

        self._active: bool = False
        self._scenario: Optional[str] = None
        self._started_at: Optional[str] = None
        self._stopped_at: Optional[str] = None
        self._duration_s: Optional[float] = None
        self._samples: List[Dict[str, Any]] = []

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._active

    @property
    def active_scenario(self) -> Optional[str]:
        with self._lock:
            return self._scenario

    def sample_system_metrics(self) -> Tuple[float, float, float]:
        """Retorna (cpu_pct, ram_mb, potencia_w) usando psutil y telemetría real."""
        cpu_pct = round(float(psutil.cpu_percent(interval=None)), 2)
        ram_mb = round(float(self._process.memory_info().rss) / (1024.0 * 1024.0), 2)
        potencia_w = 0.0
        if self._telemetry_provider is not None:
            try:
                pkt = self._telemetry_provider()
                if pkt is not None:
                    potencia_w = round(float(pkt.potencia_w), 3)
            except Exception:
                logger.exception("Error leyendo potencia_w para el perfilador")
        return cpu_pct, ram_mb, potencia_w

    def start_session(
        self,
        escenario: str,
        *,
        duration_s: Optional[float] = None,
        sample_interval_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Inicia una sesión de muestreo periódico para uno de los 4 escenarios."""
        if escenario not in VALID_PROFILER_SCENARIOS:
            raise ValueError(
                f"Escenario inválido ({escenario}). "
                f"Permitidos: {VALID_PROFILER_SCENARIOS}"
            )

        self.stop_session()

        interval = (
            max(0.05, float(sample_interval_s))
            if sample_interval_s is not None
            else self._default_interval_s
        )
        with self._lock:
            self._stop_event.clear()
            self._active = True
            self._scenario = escenario
            self._started_at = _now_iso_ms()
            self._stopped_at = None
            self._duration_s = float(duration_s) if duration_s is not None else None
            self._samples = []

            self._thread = threading.Thread(
                target=self._run_loop,
                args=(escenario, interval, self._duration_s),
                name=f"ProfilerWorker-{escenario}",
                daemon=True,
            )
            self._thread.start()
            return self.get_status()

    def _run_loop(
        self,
        escenario: str,
        interval_s: float,
        duration_s: Optional[float],
    ) -> None:
        start_mono = time.monotonic()
        while not self._stop_event.is_set():
            if duration_s is not None and (time.monotonic() - start_mono) >= duration_s:
                break
            self._record_sample_internal(
                escenario=escenario,
                stt_ms=0.0,
                llm_ms=0.0,
                tts_ms=0.0,
                total_ia_ms=0.0,
            )
            if self._stop_event.wait(interval_s):
                break

        with self._lock:
            if self._active and self._scenario == escenario:
                self._active = False
                self._stopped_at = _now_iso_ms()

    def _record_sample_internal(
        self,
        *,
        escenario: str,
        stt_ms: float,
        llm_ms: float,
        tts_ms: float,
        total_ia_ms: Optional[float] = None,
    ) -> Dict[str, Any]:
        cpu_pct, ram_mb, potencia_w = self.sample_system_metrics()
        total_ms = (
            round(float(stt_ms) + float(llm_ms) + float(tts_ms), 3)
            if total_ia_ms is None
            else round(float(total_ia_ms), 3)
        )
        ts = _now_iso_ms()
        self._exporter.append_perfilador(
            escenario=escenario,
            stt_ms=round(float(stt_ms), 3),
            llm_ms=round(float(llm_ms), 3),
            tts_ms=round(float(tts_ms), 3),
            total_ia_ms=total_ms,
            cpu_pct=cpu_pct,
            ram_mb=ram_mb,
            potencia_w=potencia_w,
        )
        sample = {
            "timestamp": ts,
            "escenario": escenario,
            "stt_ms": round(float(stt_ms), 3),
            "llm_ms": round(float(llm_ms), 3),
            "tts_ms": round(float(tts_ms), 3),
            "total_ia_ms": total_ms,
            "cpu_pct": cpu_pct,
            "ram_mb": ram_mb,
            "potencia_w": potencia_w,
        }
        with self._lock:
            self._samples.append(sample)
            if len(self._samples) > 500:
                self._samples = self._samples[-500:]
        return sample

    def record_inference_sample(
        self,
        *,
        stt_ms: float,
        llm_ms: float,
        tts_ms: float,
        total_ia_ms: Optional[float] = None,
        escenario: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Registra una muestra inmediata con las latencias reales de inferencia IA."""
        with self._lock:
            target_scenario = escenario or self._scenario
        if target_scenario is None:
            return None
        if target_scenario not in VALID_PROFILER_SCENARIOS:
            raise ValueError(
                f"Escenario inválido ({target_scenario}). "
                f"Permitidos: {VALID_PROFILER_SCENARIOS}"
            )
        return self._record_sample_internal(
            escenario=target_scenario,
            stt_ms=stt_ms,
            llm_ms=llm_ms,
            tts_ms=tts_ms,
            total_ia_ms=total_ia_ms,
        )

    def stop_session(self) -> Dict[str, Any]:
        """Detiene la sesión activa de perfilamiento de forma segura."""
        thread_to_join: Optional[threading.Thread] = None
        with self._lock:
            self._stop_event.set()
            thread_to_join = self._thread
            self._thread = None

        if thread_to_join is not None and thread_to_join.is_alive():
            thread_to_join.join(timeout=2.0)

        with self._lock:
            if self._active or (self._started_at is not None and self._stopped_at is None):
                self._active = False
                self._stopped_at = _now_iso_ms()
            return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "scenario": self._scenario,
                "started_at": self._started_at,
                "stopped_at": self._stopped_at,
                "duration_s": self._duration_s,
                "samples_count": len(self._samples),
                "latest_sample": self._samples[-1] if self._samples else None,
                "recent_samples": list(self._samples[-20:]),
                "valid_scenarios": list(VALID_PROFILER_SCENARIOS),
                "csv_path": str(self._exporter.get_path(PERFILADOR_FILENAME)),
            }
