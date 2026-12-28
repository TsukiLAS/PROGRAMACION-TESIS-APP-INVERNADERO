"""Pruebas unitarias de Fase 2: comunicación serial real en hilo independiente."""

from __future__ import annotations

import csv
import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, List, Optional
from unittest.mock import patch

import pytest
import serial

from backend.core.protocol import (
    CommandIdGenerator,
    MoveCommand,
    StopCommand,
    TelemetryPacket,
    WaterCommand,
)
from backend.db.exporters import (
    ORDENES_HMI_FILENAME,
    ORDENES_HMI_HEADERS,
    TELEMETRIA_FILENAME,
    ThesisCSVExporter,
)
from backend.serial_comm import (
    SerialWorker,
    detect_arduino_port,
    list_serial_ports,
)


def _read_csv(path: Path) -> List[List[str]]:
    with path.open("r", newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


def _sample_telemetry_dict(**overrides: object) -> dict:
    base: dict = {
        "type": "TELEMETRY",
        "timestamp": "2026-12-28T12:00:00",
        "temp_c": 24.5,
        "hum_rel_pct": 60.0,
        "press_hpa": 1012.8,
        "hum_m1": 45.0,
        "hum_m2": 52.0,
        "hum_m3": 48.0,
        "hum_m4": 50.0,
        "temp_m1": 22.1,
        "temp_m2": 22.3,
        "temp_m3": 22.0,
        "temp_m4": 22.4,
        "flujo_ml": 0.0,
        "nivel_ok": True,
        "voltaje_v": 12.1,
        "corriente_a": 0.45,
        "potencia_w": 5.45,
        "pos_x": 120.0,
        "pos_y": 240.0,
        "pos_z": 80.0,
        "estado_fsm": "IDLE",
    }
    base.update(overrides)
    return base


class InMemoryMockSerial:
    """Puerto serial simulado en memoria (solo para pruebas unitarias)."""

    def __init__(
        self,
        *,
        on_write: Optional[Callable[[dict, "InMemoryMockSerial"], None]] = None,
        timeout: float = 0.05,
    ) -> None:
        self._rx_queue: queue.Queue[bytes] = queue.Queue()
        self.tx_lines: List[str] = []
        self.closed = False
        self._on_write = on_write
        self._timeout = timeout
        self.fail_on_next_read = False

    def push_rx_json(self, payload: dict) -> None:
        self._rx_queue.put((json.dumps(payload) + "\n").encode("utf-8"))

    def push_rx_raw(self, raw_line: str) -> None:
        self._rx_queue.put(raw_line.encode("utf-8"))

    def write(self, data: bytes) -> int:
        if self.closed:
            raise serial.SerialException("Puerto cerrado")
        text = data.decode("utf-8")
        self.tx_lines.append(text)
        if self._on_write is not None:
            for line in text.strip().splitlines():
                if line:
                    self._on_write(json.loads(line), self)
        return len(data)

    def flush(self) -> None:
        return None

    def readline(self) -> bytes:
        if self.closed:
            raise serial.SerialException("Puerto cerrado")
        if self.fail_on_next_read:
            self.fail_on_next_read = False
            raise serial.SerialException("Cable USB desconectado")
        try:
            return self._rx_queue.get(timeout=self._timeout)
        except queue.Empty:
            return b""

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# 1. Autodetección y selección manual de puerto COM
# ---------------------------------------------------------------------------
def test_port_autodetection_and_listing() -> None:
    fake_ports = [
        SimpleNamespace(
            device="COM3",
            description="USB-SERIAL CH340 (COM3)",
            manufacturer="wch.cn",
            vid=0x1A86,
            pid=0x7523,
            hwid="USB VID:PID=1A86:7523",
        ),
        SimpleNamespace(
            device="COM7",
            description="Arduino Mega 2560 (COM7)",
            manufacturer="Arduino LLC",
            vid=0x2341,
            pid=0x0042,
            hwid="USB VID:PID=2341:0042",
        ),
    ]

    with patch("backend.serial_comm.serial_worker.list_ports.comports", return_value=fake_ports):
        assert detect_arduino_port() == "COM7"
        listed = list_serial_ports()
        assert [p["device"] for p in listed] == ["COM3", "COM7"]

    # Fallback a puente USB-Serial si no hay VID oficial Arduino
    with patch(
        "backend.serial_comm.serial_worker.list_ports.comports",
        return_value=[fake_ports[0]],
    ):
        assert detect_arduino_port() == "COM3"

    # Sin puertos disponibles
    with patch("backend.serial_comm.serial_worker.list_ports.comports", return_value=[]):
        assert detect_arduino_port() is None


def test_manual_port_selection_switches_active_port(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    opened_ports: List[str] = []

    def factory(**kwargs: object) -> InMemoryMockSerial:
        opened_ports.append(str(kwargs["port"]))
        return InMemoryMockSerial(timeout=0.02)

    worker = SerialWorker(
        port="COM4",
        reconnect_interval_s=0.05,
        exporter=exporter,
        serial_factory=factory,
        port_detector=lambda: "COM9",
    )
    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)

        assert worker.status == "CONNECTED"
        assert worker.active_port == "COM4"

        # Cambiar a puerto manual COM8
        worker.set_port("COM8")
        deadline = time.monotonic() + 2.0
        while worker.active_port != "COM8" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.active_port == "COM8"

        # Volver a autodetección (None -> COM9)
        worker.set_port(None)
        deadline = time.monotonic() + 2.0
        while worker.active_port != "COM9" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.active_port == "COM9"
        assert opened_ports == ["COM4", "COM8", "COM9"]
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 2. Ciclo completo de comando (cmd_id, ACK, DONE, latencia_ms, ordenes_hmi.csv)
# ---------------------------------------------------------------------------
def test_command_ack_done_and_ordenes_hmi_csv(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    gen = CommandIdGenerator()

    def arduino_behavior(cmd: dict, port: InMemoryMockSerial) -> None:
        time.sleep(0.015)
        port.push_rx_json({"type": "ACK", "cmd_id": cmd["cmd_id"], "ok": True})
        time.sleep(0.015)
        port.push_rx_json(
            {
                "type": "DONE",
                "cmd_id": cmd["cmd_id"],
                "ok": True,
                "volume_ml": 50.2,
                "pulses": 226,
            }
        )

    mock_port = InMemoryMockSerial(on_write=arduino_behavior, timeout=0.02)
    worker = SerialWorker(
        port="COM5",
        reconnect_interval_s=0.05,
        exporter=exporter,
        serial_factory=lambda **_: mock_port,
    )

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.status == "CONNECTED"

        cmd = WaterCommand(cmd_id=gen.next_id(), pot_id=2, volume_ml=50.0)
        record = worker.enqueue_command(cmd)
        assert record.wait(timeout=2.0)

        assert record.cmd_id == "CMD-0001"
        assert record.comando == "WATER"
        assert record.estado_final == "OK"
        assert record.t_envio is not None
        assert record.t_ack is not None
        assert record.t_done is not None
        assert record.latencia_ms is not None and record.latencia_ms > 0.0
        assert record.response_volume_ml == pytest.approx(50.2)
        assert record.response_pulses == 226

        rows = _read_csv(tmp_path / ORDENES_HMI_FILENAME)
        assert rows[0] == ORDENES_HMI_HEADERS
        assert len(rows) == 2
        assert rows[1][0] == "CMD-0001"
        assert rows[1][1] == "WATER"
        assert float(rows[1][5]) == pytest.approx(record.latencia_ms)
        assert rows[1][6] == "OK"
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 3. Recepción de ERR desde Arduino (ej. TANK_EMPTY)
# ---------------------------------------------------------------------------
def test_command_err_response_logged_as_err(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    gen = CommandIdGenerator()

    def arduino_err(cmd: dict, port: InMemoryMockSerial) -> None:
        port.push_rx_json({"type": "ACK", "cmd_id": cmd["cmd_id"], "ok": True})
        port.push_rx_json(
            {"type": "ERR", "cmd_id": cmd["cmd_id"], "error": "TANK_EMPTY"}
        )

    mock_port = InMemoryMockSerial(on_write=arduino_err, timeout=0.02)
    worker = SerialWorker(
        port="COM5",
        reconnect_interval_s=0.05,
        exporter=exporter,
        serial_factory=lambda **_: mock_port,
    )

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)

        record = worker.enqueue_command(
            WaterCommand(cmd_id=gen.next_id(), pot_id=1, volume_ml=30.0)
        )
        assert record.wait(timeout=2.0)
        assert record.estado_final == "ERR"
        assert record.error_detail == "TANK_EMPTY"

        rows = _read_csv(tmp_path / ORDENES_HMI_FILENAME)
        assert len(rows) == 2
        assert rows[1][0] == "CMD-0001"
        assert rows[1][6] == "ERR"
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 4. Watchdog / timeouts de seguridad (TIMEOUT_ACK y TIMEOUT_DONE)
# ---------------------------------------------------------------------------
def test_watchdog_ack_and_done_timeouts(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    gen = CommandIdGenerator()

    def behavior(cmd: dict, port: InMemoryMockSerial) -> None:
        # CMD-0001: no responde ACK; CMD-0002: responde ACK pero nunca DONE
        if cmd["cmd"] == "STOP":
            port.push_rx_json({"type": "ACK", "cmd_id": cmd["cmd_id"], "ok": True})

    mock_port = InMemoryMockSerial(on_write=behavior, timeout=0.02)
    worker = SerialWorker(
        port="COM5",
        reconnect_interval_s=0.05,
        ack_timeout_s=0.12,
        done_timeout_s=0.15,
        exporter=exporter,
        serial_factory=lambda **_: mock_port,
    )

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)

        rec_ack_timeout = worker.enqueue_command(
            MoveCommand(cmd_id=gen.next_id(), x=100.0, y=100.0, z=50.0)
        )
        assert rec_ack_timeout.wait(timeout=2.0)
        assert rec_ack_timeout.estado_final == "ERR"
        assert rec_ack_timeout.error_detail == "TIMEOUT_ACK"

        rec_done_timeout = worker.enqueue_command(StopCommand(cmd_id=gen.next_id()))
        assert rec_done_timeout.wait(timeout=2.0)
        assert rec_done_timeout.estado_final == "ERR"
        assert rec_done_timeout.error_detail == "TIMEOUT_DONE"
        assert rec_done_timeout.t_ack is not None

        rows = _read_csv(tmp_path / ORDENES_HMI_FILENAME)
        assert len(rows) == 3
        assert rows[1][6] == "ERR"
        assert rows[2][6] == "ERR"
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 5. Buffer y callback de TelemetryPacket usando serial.serial_for_url('loop://')
# ---------------------------------------------------------------------------
def test_telemetry_buffer_and_callback_with_loop_url(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    received: List[TelemetryPacket] = []
    received_event = threading.Event()

    def on_tel(pkt: TelemetryPacket) -> None:
        received.append(pkt)
        received_event.set()

    loop_port = serial.serial_for_url("loop://", baudrate=115200, timeout=0.02)
    worker = SerialWorker(
        port="loop://",
        reconnect_interval_s=0.05,
        exporter=exporter,
        on_telemetry=on_tel,
        serial_factory=lambda **_: loop_port,
    )

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)

        # Inyectar línea corrupta seguida de un paquete válido por el puerto loopback
        loop_port.write(b"{corrupt_json\n")
        loop_port.write((json.dumps(_sample_telemetry_dict(temp_c=26.7)) + "\n").encode("utf-8"))

        assert received_event.wait(timeout=2.0)
        latest = worker.get_latest_telemetry()
        assert latest is not None
        assert latest.temp_c == pytest.approx(26.7)
        assert latest.press_hpa == pytest.approx(1012.8)
        assert len(received) == 1
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 6. Manejo de desconexión USB y reconexión automática sin datos falsos
# ---------------------------------------------------------------------------
def test_usb_disconnect_and_auto_reconnect_without_fake_data(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    gen = CommandIdGenerator()
    status_history: List[str] = []
    ports_created: List[InMemoryMockSerial] = []

    def factory(**_: object) -> InMemoryMockSerial:
        p = InMemoryMockSerial(timeout=0.02)
        ports_created.append(p)
        return p

    worker = SerialWorker(
        port="COM6",
        reconnect_interval_s=0.08,
        ack_timeout_s=1.0,
        exporter=exporter,
        on_status_change=lambda st, _port: status_history.append(st),
        serial_factory=factory,
    )

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(ports_created) == 1

        # Encolar orden y simular desconexión física del cable USB antes de responder
        record = worker.enqueue_command(StopCommand(cmd_id=gen.next_id()))
        time.sleep(0.04)
        ports_created[0].fail_on_next_read = True

        assert record.wait(timeout=2.0)
        assert record.estado_final == "ERR"
        assert record.error_detail == "DISCONNECTED"

        # Debe reconectar automáticamente en un nuevo puerto
        deadline = time.monotonic() + 2.0
        while len(ports_created) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)

        assert len(ports_created) >= 2
        assert worker.status == "CONNECTED"
        assert "DISCONNECTED" in status_history

        # No deben existir filas falsas en telemetria.csv
        tel_rows = _read_csv(tmp_path / TELEMETRIA_FILENAME)
        assert len(tel_rows) == 1
    finally:
        worker.stop()


# ---------------------------------------------------------------------------
# 7. Inicio sin Arduino conectado: estado DISCONNECTED y cero datos falsos
# ---------------------------------------------------------------------------
def test_starts_disconnected_gracefully_without_hardware(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    gen = CommandIdGenerator()

    worker = SerialWorker(
        port=None,
        reconnect_interval_s=0.05,
        exporter=exporter,
        port_detector=lambda: None,
    )

    try:
        worker.start()
        time.sleep(0.08)
        assert worker.is_running
        assert worker.status == "DISCONNECTED"
        assert worker.get_latest_telemetry() is None

        rec = worker.enqueue_command(StopCommand(cmd_id=gen.next_id()))
        assert rec.is_done
        assert rec.estado_final == "ERR"
        assert rec.error_detail == "DISCONNECTED"

        # Ningún CSV debe tener filas falsas
        assert len(_read_csv(tmp_path / TELEMETRIA_FILENAME)) == 1
        assert len(_read_csv(tmp_path / ORDENES_HMI_FILENAME)) == 1
    finally:
        worker.stop()
