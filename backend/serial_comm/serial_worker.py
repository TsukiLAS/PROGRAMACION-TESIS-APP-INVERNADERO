"""Comunicación serial real no bloqueante con Arduino Mega (115200 baud, NDJSON).

Ejecuta la lectura/escritura serial en un hilo independiente (`threading.Thread`)
para no bloquear nunca el event loop de FastAPI. Mantiene `SIMULATION_MODE = False`:
si no hay hardware conectado, expone el estado `"DISCONNECTED"` sin lanzar
excepciones fatales ni escribir datos falsos en los CSV.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Final, List, Literal, Optional, Tuple

import serial
from pydantic import ValidationError
from serial.tools import list_ports

from backend.core.config import (
    SERIAL_BAUDRATE,
    SERIAL_READ_TIMEOUT_S,
    SERIAL_RECONNECT_INTERVAL_S,
    SIMULATION_MODE,
)
from backend.core.protocol import (
    AckResponse,
    DoneResponse,
    ErrResponse,
    SerialCommand,
    TelemetryPacket,
    parse_arduino_line,
    serialize_command,
)
from backend.db.exporters import ThesisCSVExporter

logger = logging.getLogger(__name__)

ConnectionStatus = Literal["DISCONNECTED", "CONNECTED"]

DEFAULT_ACK_TIMEOUT_S: Final[float] = 2.0
DEFAULT_DONE_TIMEOUT_S: Final[float] = 30.0
SERIAL_LOOP_TIMEOUT_S: Final[float] = 0.05

# Identificadores USB típicos para Arduino Mega 2560 y puentes USB-Serial
_ARDUINO_VIDS: Final[Tuple[int, ...]] = (0x2341, 0x2A03)
_ARDUINO_MEGA_PIDS: Final[Tuple[int, ...]] = (0x0010, 0x0042, 0x0242)
_USB_BRIDGE_VIDS: Final[Tuple[int, ...]] = (0x1A86, 0x10C4, 0x0403)


def _pc_now_iso_ms() -> str:
    """Retorna la fecha/hora local del reloj de la PC con precisión de milisegundos."""
    return datetime.now().isoformat(timespec="milliseconds")


def list_serial_ports() -> List[Dict[str, object]]:
    """Lista los puertos seriales disponibles en el sistema con sus metadatos."""
    ports: List[Dict[str, object]] = []
    for port in sorted(list_ports.comports(), key=lambda p: getattr(p, "device", "") or ""):
        ports.append(
            {
                "device": getattr(port, "device", None),
                "description": getattr(port, "description", None),
                "manufacturer": getattr(port, "manufacturer", None),
                "vid": getattr(port, "vid", None),
                "pid": getattr(port, "pid", None),
                "hwid": getattr(port, "hwid", None),
            }
        )
    return ports


def detect_arduino_port() -> Optional[str]:
    """Detecta automáticamente el puerto COM del Arduino Mega 2560.

    Prioridad:
    1. VID oficial Arduino + PID de Mega 2560 (o "mega" en descripción).
    2. VID oficial Arduino o descripción/fabricante que mencione "arduino".
    3. Puentes USB-Serial comunes (CH340, CP210x, FTDI).
    """
    ports = list(list_ports.comports())
    if not ports:
        return None

    best_device: Optional[str] = None
    best_score = 0

    for port in ports:
        device = getattr(port, "device", None)
        if not device:
            continue
        vid = getattr(port, "vid", None)
        pid = getattr(port, "pid", None)
        desc = (getattr(port, "description", None) or "").lower()
        mfg = (getattr(port, "manufacturer", None) or "").lower()

        score = 0
        if vid in _ARDUINO_VIDS:
            score = 3 if (pid in _ARDUINO_MEGA_PIDS or "mega" in desc) else 2
        elif "arduino" in desc or "arduino" in mfg:
            score = 3 if "mega" in desc else 2
        elif vid in _USB_BRIDGE_VIDS or any(
            token in desc for token in ("ch340", "cp210", "ftdi", "usb-serial")
        ):
            score = 1

        if score > best_score:
            best_score = score
            best_device = device

    return best_device


@dataclass
class CommandRecord:
    """Registro de trazabilidad de una orden HMI enviada al Arduino."""

    cmd_id: str
    comando: str
    payload: str
    t_envio: Optional[str] = None
    t_ack: Optional[str] = None
    t_done: Optional[str] = None
    latencia_ms: Optional[float] = None
    estado_final: Optional[str] = None  # "OK" | "ERR"
    error_detail: Optional[str] = None
    response_volume_ml: Optional[float] = None
    response_pulses: Optional[int] = None
    _sent_monotonic: Optional[float] = field(default=None, repr=False, compare=False)
    _ack_monotonic: Optional[float] = field(default=None, repr=False, compare=False)
    _completed_event: threading.Event = field(
        default_factory=threading.Event, repr=False, compare=False
    )

    @property
    def is_done(self) -> bool:
        return self._completed_event.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Espera de forma segura hasta que la orden finalice o venza el timeout."""
        return self._completed_event.wait(timeout=timeout)


class SerialWorker:
    """Worker serial en hilo independiente para telemetría 1 Hz y comandos NDJSON."""

    def __init__(
        self,
        port: Optional[str] = None,
        *,
        baudrate: int = SERIAL_BAUDRATE,
        reconnect_interval_s: float = SERIAL_RECONNECT_INTERVAL_S,
        read_timeout_s: float = SERIAL_READ_TIMEOUT_S,
        ack_timeout_s: float = DEFAULT_ACK_TIMEOUT_S,
        done_timeout_s: float = DEFAULT_DONE_TIMEOUT_S,
        exporter: Optional[ThesisCSVExporter] = None,
        on_telemetry: Optional[Callable[[TelemetryPacket], None]] = None,
        on_status_change: Optional[Callable[[ConnectionStatus, Optional[str]], None]] = None,
        on_command_complete: Optional[Callable[[CommandRecord], None]] = None,
        serial_factory: Optional[Callable[..., Any]] = None,
        port_detector: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        if SIMULATION_MODE:
            raise RuntimeError("SIMULATION_MODE debe permanecer False.")
        if ack_timeout_s <= 0 or done_timeout_s <= 0:
            raise ValueError("Los timeouts del watchdog deben ser > 0.")

        self._manual_port: Optional[str] = port.strip() if port else None
        self._active_port: Optional[str] = None
        self._baudrate = baudrate
        self._reconnect_interval_s = reconnect_interval_s
        self._read_timeout_s = min(read_timeout_s, SERIAL_LOOP_TIMEOUT_S)
        self._ack_timeout_s = ack_timeout_s
        self._done_timeout_s = done_timeout_s

        self._exporter = exporter or ThesisCSVExporter()
        self._on_telemetry = on_telemetry
        self._on_status_change = on_status_change
        self._on_command_complete = on_command_complete
        self._serial_factory = serial_factory or serial.Serial
        self._port_detector = port_detector or detect_arduino_port

        self._lock = threading.RLock()
        self._status: ConnectionStatus = "DISCONNECTED"
        self._serial: Optional[Any] = None
        self._reconnect_requested = False

        self._cmd_queue: queue.PriorityQueue[Tuple[int, int, CommandRecord]] = (
            queue.PriorityQueue()
        )
        self._queue_seq = 0
        self._in_flight: Dict[str, CommandRecord] = {}
        self._records: Dict[str, CommandRecord] = {}
        self._latest_telemetry: Optional[TelemetryPacket] = None

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------
    # Ciclo de vida
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Inicia el hilo independiente de comunicación serial."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="EdenSerialWorker",
                daemon=True,
            )
            self._thread.start()

    def stop(self, join_timeout: float = 2.0) -> None:
        """Detiene el worker limpiamente y cierra el puerto serial."""
        with self._lock:
            thread = self._thread
            self._stop_event.set()
            self._wake_event.set()

        if thread is not None and thread.is_alive():
            thread.join(timeout=join_timeout)

        with self._lock:
            self._close_serial_unlocked()
            self._fail_in_flight_unlocked("WORKER_STOPPED", persist=True)
            self._drain_queue_unlocked("WORKER_STOPPED")
            self._set_status_unlocked("DISCONNECTED", None)
            self._thread = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def status(self) -> ConnectionStatus:
        with self._lock:
            return self._status

    @property
    def active_port(self) -> Optional[str]:
        with self._lock:
            return self._active_port

    @property
    def manual_port(self) -> Optional[str]:
        with self._lock:
            return self._manual_port

    def set_port(self, port: Optional[str]) -> None:
        """Configura un puerto COM manual (o `None` para autodetección) y reconecta."""
        cleaned = port.strip() if isinstance(port, str) and port.strip() else None
        with self._lock:
            self._manual_port = cleaned
            self._reconnect_requested = True
            self._wake_event.set()

    def get_latest_telemetry(self) -> Optional[TelemetryPacket]:
        """Retorna el último TelemetryPacket real recibido (o None si no hay conexión)."""
        with self._lock:
            return self._latest_telemetry

    def get_command_record(self, cmd_id: str) -> Optional[CommandRecord]:
        """Obtiene el registro de trazabilidad de un `cmd_id`."""
        with self._lock:
            return self._records.get(cmd_id)

    # ------------------------------------------------------------------
    # Envío de comandos (thread-safe)
    # ------------------------------------------------------------------
    def enqueue_command(self, command: SerialCommand) -> CommandRecord:
        """Encola un comando validado para enviarlo por serial.

        Si el Arduino está desconectado, retorna inmediatamente un `CommandRecord`
        finalizado con `estado_final="ERR"` y `error_detail="DISCONNECTED"` sin
        escribir datos falsos en `ordenes_hmi.csv`.
        """
        payload = serialize_command(command)
        record = CommandRecord(
            cmd_id=command.cmd_id,
            comando=command.cmd,
            payload=payload,
        )

        with self._lock:
            self._records[command.cmd_id] = record
            if self._status != "CONNECTED" or self._serial is None:
                record.estado_final = "ERR"
                record.error_detail = "DISCONNECTED"
                record._completed_event.set()
                return record

            priority = 0 if command.cmd == "STOP" else 1
            self._queue_seq += 1
            self._cmd_queue.put((priority, self._queue_seq, record))
            self._wake_event.set()
            return record

    # ------------------------------------------------------------------
    # Bucle principal en hilo independiente
    # ------------------------------------------------------------------
    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                reconnect_req = self._reconnect_requested
                if reconnect_req:
                    self._reconnect_requested = False
                    self._handle_disconnect_unlocked("PORT_CHANGED")
                ser = self._serial

            if ser is None:
                if not self._try_connect():
                    self._wake_event.wait(timeout=self._reconnect_interval_s)
                    self._wake_event.clear()
                continue

            try:
                self._flush_outgoing(ser)
                self._read_incoming(ser)
                self._check_watchdogs()
            except (serial.SerialException, OSError) as exc:
                logger.warning("Pérdida de conexión serial: %s", exc)
                with self._lock:
                    self._handle_disconnect_unlocked("DISCONNECTED")
                self._wake_event.wait(timeout=self._reconnect_interval_s)
                self._wake_event.clear()
            except Exception as exc:  # pragma: no cover - protección defensiva
                logger.exception("Error inesperado en SerialWorker: %s", exc)
                self._stop_event.wait(timeout=0.1)

    def _try_connect(self) -> bool:
        with self._lock:
            target_port = self._manual_port or self._port_detector()

        if not target_port:
            with self._lock:
                self._set_status_unlocked("DISCONNECTED", None)
            return False

        try:
            ser = self._serial_factory(
                port=target_port,
                baudrate=self._baudrate,
                timeout=self._read_timeout_s,
                write_timeout=1.0,
            )
        except (serial.SerialException, OSError, ValueError) as exc:
            logger.debug("No se pudo abrir %s: %s", target_port, exc)
            with self._lock:
                self._set_status_unlocked("DISCONNECTED", None)
            return False

        with self._lock:
            if self._stop_event.is_set():
                try:
                    ser.close()
                except Exception:
                    pass
                return False
            self._serial = ser
            self._active_port = target_port
            self._set_status_unlocked("CONNECTED", target_port)
        logger.info("Conectado a Arduino en %s (%d baud)", target_port, self._baudrate)
        return True

    def _flush_outgoing(self, ser: Any) -> None:
        while not self._stop_event.is_set():
            try:
                _, _, record = self._cmd_queue.get_nowait()
            except queue.Empty:
                return

            with self._lock:
                if self._status != "CONNECTED" or self._serial is not ser:
                    record.estado_final = "ERR"
                    record.error_detail = "DISCONNECTED"
                    record._completed_event.set()
                    continue

            encoded = record.payload.encode("utf-8")
            ser.write(encoded)
            if hasattr(ser, "flush"):
                ser.flush()

            now_mono = time.monotonic()
            now_iso = _pc_now_iso_ms()
            with self._lock:
                record.t_envio = now_iso
                record._sent_monotonic = now_mono
                self._in_flight[record.cmd_id] = record

    def _read_incoming(self, ser: Any) -> None:
        raw_bytes = ser.readline()
        if not raw_bytes:
            return

        if isinstance(raw_bytes, (bytes, bytearray)):
            line = raw_bytes.decode("utf-8", errors="replace").strip()
        else:
            line = str(raw_bytes).strip()

        if not line:
            return

        try:
            msg = parse_arduino_line(line)
        except (ValidationError, ValueError) as exc:
            logger.warning("Línea NDJSON inválida descartada (%s): %r", exc, line)
            return

        if isinstance(msg, TelemetryPacket):
            self._handle_telemetry(msg)
        elif isinstance(msg, AckResponse):
            self._handle_ack(msg)
        elif isinstance(msg, DoneResponse):
            self._handle_done(msg)
        elif isinstance(msg, ErrResponse):
            self._handle_err(msg)

    def _handle_telemetry(self, packet: TelemetryPacket) -> None:
        if packet.timestamp is None:
            packet = packet.model_copy(update={"timestamp": _pc_now_iso_ms()})

        with self._lock:
            self._latest_telemetry = packet
            callback = self._on_telemetry

        if callback is not None:
            try:
                callback(packet)
            except Exception:
                logger.exception("Error en callback on_telemetry")

    def _handle_ack(self, ack: AckResponse) -> None:
        now_mono = time.monotonic()
        now_iso = _pc_now_iso_ms()
        to_finalize: Optional[CommandRecord] = None

        with self._lock:
            record = self._in_flight.get(ack.cmd_id)
            if record is None:
                return
            record.t_ack = now_iso
            record._ack_monotonic = now_mono
            if record._sent_monotonic is not None:
                record.latencia_ms = round(
                    (now_mono - record._sent_monotonic) * 1000.0, 3
                )
            if not ack.ok:
                self._in_flight.pop(ack.cmd_id, None)
                record.t_done = now_iso
                record.estado_final = "ERR"
                record.error_detail = "ACK_REJECTED"
                to_finalize = record

        if to_finalize is not None:
            self._finalize_command(to_finalize)

    def _handle_done(self, done: DoneResponse) -> None:
        now_mono = time.monotonic()
        now_iso = _pc_now_iso_ms()

        with self._lock:
            record = self._in_flight.pop(done.cmd_id, None)
            if record is None:
                return
            record.t_done = now_iso
            if record.latencia_ms is None and record._sent_monotonic is not None:
                record.latencia_ms = round(
                    (now_mono - record._sent_monotonic) * 1000.0, 3
                )
            record.response_volume_ml = done.volume_ml
            record.response_pulses = done.pulses
            if done.ok:
                record.estado_final = "OK"
            else:
                record.estado_final = "ERR"
                record.error_detail = "DONE_NOT_OK"

        self._finalize_command(record)

    def _handle_err(self, err: ErrResponse) -> None:
        now_mono = time.monotonic()
        now_iso = _pc_now_iso_ms()

        with self._lock:
            record = self._in_flight.pop(err.cmd_id, None)
            if record is None:
                return
            record.t_done = now_iso
            if record.latencia_ms is None and record._sent_monotonic is not None:
                record.latencia_ms = round(
                    (now_mono - record._sent_monotonic) * 1000.0, 3
                )
            record.estado_final = "ERR"
            record.error_detail = f"{err.error}: {err.detail}" if err.detail else err.error

        self._finalize_command(record)

    def _check_watchdogs(self) -> None:
        now_mono = time.monotonic()
        now_iso = _pc_now_iso_ms()
        expired: List[CommandRecord] = []

        with self._lock:
            for cmd_id, record in list(self._in_flight.items()):
                if record._ack_monotonic is None:
                    if (
                        record._sent_monotonic is not None
                        and (now_mono - record._sent_monotonic) >= self._ack_timeout_s
                    ):
                        self._in_flight.pop(cmd_id, None)
                        record.t_done = now_iso
                        record.latencia_ms = round(
                            (now_mono - record._sent_monotonic) * 1000.0, 3
                        )
                        record.estado_final = "ERR"
                        record.error_detail = "TIMEOUT_ACK"
                        expired.append(record)
                else:
                    if (now_mono - record._ack_monotonic) >= self._done_timeout_s:
                        self._in_flight.pop(cmd_id, None)
                        record.t_done = now_iso
                        record.estado_final = "ERR"
                        record.error_detail = "TIMEOUT_DONE"
                        expired.append(record)

        for record in expired:
            logger.warning(
                "Watchdog serial expirado para %s (%s): %s",
                record.cmd_id,
                record.comando,
                record.error_detail,
            )
            self._finalize_command(record)

    def _finalize_command(self, record: CommandRecord) -> None:
        try:
            self._exporter.append_orden_hmi(
                cmd_id=record.cmd_id,
                comando=record.comando,
                t_envio=record.t_envio or _pc_now_iso_ms(),
                t_ack=record.t_ack,
                t_done=record.t_done,
                latencia_ms=record.latencia_ms,
                estado_final=record.estado_final or "ERR",
            )
        except Exception:
            logger.exception("Error escribiendo orden %s en ordenes_hmi.csv", record.cmd_id)
        finally:
            record._completed_event.set()

        callback = self._on_command_complete
        if callback is not None:
            try:
                callback(record)
            except Exception:
                logger.exception("Error en callback on_command_complete")

    # ------------------------------------------------------------------
    # Limpieza y cambio de estado (invocados bajo self._lock)
    # ------------------------------------------------------------------
    def _close_serial_unlocked(self) -> None:
        ser = self._serial
        self._serial = None
        self._active_port = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _handle_disconnect_unlocked(self, reason: str) -> None:
        self._close_serial_unlocked()
        self._set_status_unlocked("DISCONNECTED", None)
        self._fail_in_flight_unlocked(reason, persist=True)
        self._drain_queue_unlocked(reason)

    def _fail_in_flight_unlocked(self, reason: str, *, persist: bool) -> None:
        now_iso = _pc_now_iso_ms()
        items = list(self._in_flight.values())
        self._in_flight.clear()
        for record in items:
            record.t_done = now_iso
            record.estado_final = "ERR"
            record.error_detail = reason
            if persist:
                self._finalize_command(record)
            else:
                record._completed_event.set()

    def _drain_queue_unlocked(self, reason: str) -> None:
        while True:
            try:
                _, _, record = self._cmd_queue.get_nowait()
            except queue.Empty:
                break
            record.estado_final = "ERR"
            record.error_detail = reason
            record._completed_event.set()

    def _set_status_unlocked(
        self, new_status: ConnectionStatus, port: Optional[str]
    ) -> None:
        changed = new_status != self._status or port != self._active_port
        self._status = new_status
        self._active_port = port
        callback = self._on_status_change if changed else None
        if callback is not None:
            try:
                callback(new_status, port)
            except Exception:
                logger.exception("Error en callback on_status_change")
