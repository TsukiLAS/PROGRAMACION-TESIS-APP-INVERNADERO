"""Comunicación serial asíncrona con Arduino (115200 baud, NDJSON)."""

from backend.serial_comm.serial_worker import (
    DEFAULT_ACK_TIMEOUT_S,
    DEFAULT_DONE_TIMEOUT_S,
    CommandRecord,
    ConnectionStatus,
    SerialWorker,
    detect_arduino_port,
    list_serial_ports,
)

__all__ = [
    "CommandRecord",
    "ConnectionStatus",
    "DEFAULT_ACK_TIMEOUT_S",
    "DEFAULT_DONE_TIMEOUT_S",
    "SerialWorker",
    "detect_arduino_port",
    "list_serial_ports",
]
