"""Planificador asíncrono de rutinas horarias y control térmico (ventilador D9).

Cumple estrictamente con las reglas de AGENTS.md:
- 100 % asíncrono sobre `asyncio` (prohibido usar `time.sleep()`).
- Usa únicamente el reloj local de la PC (`datetime.now()`).
- Control automático del ventilador D9 mediante histéresis de temperatura y humedad.
- Respeta desconexión serial (`SIMULATION_MODE = False`), parada de emergencia y
  bloqueo por tanque vacío (`ZP4510` / `nivel_ok == False`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from backend.core.protocol import FanCommand, WaterCommand
from backend.db.database import Database
from backend.serial_comm.serial_worker import SerialWorker

logger = logging.getLogger(__name__)


class GreenhouseScheduler:
    """Ejecuta rutinas horarias de riego y histéresis del ventilador D9 en asyncio."""

    def __init__(
        self,
        db: Database,
        serial_worker: SerialWorker,
        *,
        clock: Callable[[], datetime] = datetime.now,
        check_interval_s: float = 1.0,
    ) -> None:
        if check_interval_s <= 0:
            raise ValueError("check_interval_s debe ser > 0.")
        self._db = db
        self._serial_worker = serial_worker
        self._clock = clock
        self._check_interval_s = check_interval_s

        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None

        self._fan_state: Optional[bool] = None
        self._fan_manual_override: bool = False

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def fan_state(self) -> Optional[bool]:
        return self._fan_state

    @property
    def fan_manual_override(self) -> bool:
        return self._fan_manual_override

    def set_fan_manual_override(
        self, enabled: bool, state: Optional[bool] = None
    ) -> None:
        """Activa/desactiva el modo manual del ventilador D9 desde Admin."""
        self._fan_manual_override = bool(enabled)
        if state is not None:
            self._fan_state = bool(state)

    async def start(self) -> None:
        """Inicia la tarea asíncrona periódica del planificador."""
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="EdenScheduler")

    async def stop(self) -> None:
        """Detiene la tarea asíncrona limpiamente."""
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._stop_event = None

    async def _run_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.evaluate_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error inesperado en GreenhouseScheduler")

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._check_interval_s
                )
            except asyncio.TimeoutError:
                pass

    async def evaluate_once(
        self, now: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """Evalúa una iteración de rutinas horarias y control de ventilador D9."""
        current_dt = now or self._clock()
        triggered_schedules = self._evaluate_schedules(current_dt)
        fan_action = self._evaluate_fan_hysteresis()
        return {
            "timestamp": current_dt.isoformat(timespec="seconds"),
            "triggered_schedules": triggered_schedules,
            "fan_action": fan_action,
            "fan_state": self._fan_state,
        }

    def _evaluate_schedules(self, current_dt: datetime) -> List[Dict[str, Any]]:
        triggered: List[Dict[str, Any]] = []
        if self._serial_worker.status != "CONNECTED":
            return triggered

        telemetry = self._serial_worker.get_latest_telemetry()
        if telemetry is not None and telemetry.estado_fsm == "EMERGENCY_STOP":
            return triggered

        hhmm = current_dt.strftime("%H:%M")
        trigger_key = current_dt.strftime("%Y-%m-%d %H:%M")
        weekday = current_dt.weekday()  # 0=Lunes .. 6=Domingo

        settings = self._db.get_settings()
        max_vol = float(settings.get("max_water_volume_ml", 150.0))

        for sched in self._db.list_schedules(enabled_only=True):
            if sched["time_hhmm"] != hhmm:
                continue
            days = sched["days_of_week"]
            if days and weekday not in days:
                continue
            if sched.get("last_triggered_key") == trigger_key:
                continue

            pot_id = int(sched["pot_id"])
            target_vol = min(float(sched["volume_ml"]), max_vol)

            # Bloqueo estricto contra marcha en seco (ZP4510)
            if telemetry is not None and not telemetry.nivel_ok:
                self._db.mark_schedule_triggered(int(sched["id"]), trigger_key)
                self._db.log_watering(
                    pot_id=pot_id,
                    username="scheduler",
                    volume_target_ml=target_vol,
                    source="schedule",
                    status="BLOCKED_TANK_EMPTY",
                    detail=f"Rutina #{sched['id']} bloqueada por ZP4510 (nivel_ok=False)",
                )
                triggered.append(
                    {
                        "schedule_id": sched["id"],
                        "pot_id": pot_id,
                        "status": "BLOCKED_TANK_EMPTY",
                    }
                )
                continue

            cmd = WaterCommand(pot_id=pot_id, volume_ml=target_vol)
            record = self._serial_worker.enqueue_command(cmd)
            self._db.mark_schedule_triggered(int(sched["id"]), trigger_key)
            self._db.log_watering(
                pot_id=pot_id,
                username="scheduler",
                volume_target_ml=target_vol,
                source="schedule",
                cmd_id=record.cmd_id,
                status="DISPATCHED" if record.estado_final != "ERR" else "ERR",
                detail=f"Rutina horaria #{sched['id']} ({hhmm})",
            )
            triggered.append(
                {
                    "schedule_id": sched["id"],
                    "pot_id": pot_id,
                    "cmd_id": record.cmd_id,
                    "volume_ml": target_vol,
                    "status": "DISPATCHED",
                }
            )

        return triggered

    def _evaluate_fan_hysteresis(self) -> Optional[str]:
        if self._serial_worker.status != "CONNECTED":
            return None
        if self._fan_manual_override:
            return None

        telemetry = self._serial_worker.get_latest_telemetry()
        if telemetry is None or telemetry.estado_fsm == "EMERGENCY_STOP":
            return None

        settings = self._db.get_settings()
        if not bool(settings.get("fan_auto_enabled", True)):
            return None

        temp_on = float(settings.get("fan_temp_on_c", 28.0))
        temp_off = float(settings.get("fan_temp_off_c", 25.0))
        hum_on = float(settings.get("fan_hum_on_pct", 80.0))
        hum_off = float(settings.get("fan_hum_off_pct", 70.0))

        temp_c = telemetry.temp_c
        hum_pct = telemetry.hum_rel_pct

        if self._fan_state is not True:
            if temp_c >= temp_on or hum_pct >= hum_on:
                self._serial_worker.enqueue_command(FanCommand(state=True))
                self._fan_state = True
                return "FAN_ON"
        else:
            if temp_c <= temp_off and hum_pct <= hum_off:
                self._serial_worker.enqueue_command(FanCommand(state=False))
                self._fan_state = False
                return "FAN_OFF"

        return None
