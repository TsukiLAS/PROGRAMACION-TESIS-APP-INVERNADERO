"""Pruebas unitarias e integración de Fase 3: FastAPI, SQLite WAL, RBAC, Scheduler y Encarta."""

from __future__ import annotations

import asyncio
import csv
import json
import queue
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
import serial
from fastapi.testclient import TestClient

from backend.core.protocol import TelemetryPacket
from backend.core.scheduler import GreenhouseScheduler
from backend.db.database import Database, get_streak_color, load_encarta_botanica
from backend.db.exporters import DOSIFICACION_FILENAME, ThesisCSVExporter
from backend.main import create_app
from backend.serial_comm.serial_worker import SerialWorker


class InMemoryMockSerial:
    """Puerto serial en memoria exclusivamente para pruebas unitarias."""

    def __init__(self, *, timeout: float = 0.02) -> None:
        self._rx_queue: queue.Queue[bytes] = queue.Queue()
        self.tx_cmds: List[Dict[str, Any]] = []
        self.closed = False
        self._timeout = timeout

    def push_rx_json(self, payload: Dict[str, Any]) -> None:
        self._rx_queue.put((json.dumps(payload) + "\n").encode("utf-8"))

    def write(self, data: bytes) -> int:
        if self.closed:
            raise serial.SerialException("Puerto cerrado")
        text = data.decode("utf-8")
        for line in text.strip().splitlines():
            if line:
                cmd = json.loads(line)
                self.tx_cmds.append(cmd)
                self.push_rx_json({"type": "ACK", "cmd_id": cmd["cmd_id"], "ok": True})
                self.push_rx_json(
                    {
                        "type": "DONE",
                        "cmd_id": cmd["cmd_id"],
                        "ok": True,
                        "volume_ml": cmd.get("volume_ml"),
                        "pulses": 180 if cmd.get("cmd") == "WATER" else None,
                    }
                )
        return len(data)

    def flush(self) -> None:
        return None

    def readline(self) -> bytes:
        if self.closed:
            raise serial.SerialException("Puerto cerrado")
        try:
            return self._rx_queue.get(timeout=self._timeout)
        except queue.Empty:
            return b""

    def close(self) -> None:
        self.closed = True


def _sample_telemetry(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "type": "TELEMETRY",
        "timestamp": "2026-12-28T12:00:00",
        "temp_c": 24.5,
        "hum_rel_pct": 60.0,
        "press_hpa": 1012.5,
        "hum_m1": 45.0,
        "hum_m2": 62.0,
        "hum_m3": 55.0,
        "hum_m4": 68.0,
        "temp_m1": 21.0,
        "temp_m2": 21.5,
        "temp_m3": 21.2,
        "temp_m4": 21.8,
        "flujo_ml": 0.0,
        "nivel_ok": True,
        "voltaje_v": 12.1,
        "corriente_a": 0.5,
        "potencia_w": 6.05,
        "pos_x": 100.0,
        "pos_y": 100.0,
        "pos_z": 150.0,
        "estado_fsm": "IDLE",
    }
    base.update(overrides)
    return base


def _build_test_context(
    tmp_path: Path, *, with_hardware: bool = False, ws_interval_s: float = 0.05
):
    db = Database(db_path=tmp_path / "eden.db", backup_dir=tmp_path / "backups")
    exporter = ThesisCSVExporter(exports_dir=tmp_path / "exports")
    mock_port: Optional[InMemoryMockSerial] = None

    if with_hardware:
        mock_port = InMemoryMockSerial()
        worker = SerialWorker(
            port="COM_TEST",
            reconnect_interval_s=0.05,
            exporter=exporter,
            serial_factory=lambda **_: mock_port,
        )
    else:
        worker = SerialWorker(
            port=None,
            reconnect_interval_s=0.5,
            exporter=exporter,
            port_detector=lambda: None,
        )

    app = create_app(
        db=db,
        exporter=exporter,
        serial_worker=worker,
        ws_interval_s=ws_interval_s,
        start_serial=True,
        start_scheduler=False,
    )
    return app, db, exporter, worker, mock_port


# ---------------------------------------------------------------------------
# 1. SQLite WAL, Racha, Inactividad y Respaldo Diario
# ---------------------------------------------------------------------------
def test_sqlite_wal_mode_inactivity_and_daily_backup(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "test_wal.db", backup_dir=tmp_path / "backups")
    try:
        mode = db._conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        # Colores del fueguito de racha
        assert get_streak_color(0) == "sin_racha"
        assert get_streak_color(2) == "gris"
        assert get_streak_color(5) == "naranja"
        assert get_streak_color(10) == "rojo"
        assert get_streak_color(16) == "morado"
        assert get_streak_color(25) == "azul"

        # Expiración de sesión por inactividad (15 min por defecto)
        session = db.authenticate_user("admin", "admin")
        assert session is not None
        assert db.validate_session(session["token"], touch=False) is not None

        future_dt = datetime.now() + timedelta(minutes=16)
        assert db.validate_session(session["token"], now=future_dt) is None

        # Respaldo diario consistente
        backup_path = db.backup_daily(backup_date="2026-12-28")
        assert backup_path.exists()
        assert backup_path.name == "eden_2026-12-28.db"
        bconn = sqlite3.connect(str(backup_path))
        pots_count = bconn.execute("SELECT COUNT(*) FROM pots").fetchone()[0]
        bconn.close()
        assert pots_count == 4
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Login, RBAC, PIN de Macetas 1–4 y Reiniciar Planta
# ---------------------------------------------------------------------------
def test_login_rbac_and_reset_plant(tmp_path: Path) -> None:
    app, db, _exp, _worker, _mock = _build_test_context(tmp_path, with_hardware=False)
    try:
        with TestClient(app) as client:
            # Sin token -> 401
            assert client.get("/api/pots").status_code == 401

            # Login admin/admin inicial
            r_login = client.post(
                "/api/auth/login", json={"username": "admin", "password": "admin"}
            )
            assert r_login.status_code == 200
            admin_token = r_login.json()["token"]
            admin_hdr = {"Authorization": f"Bearer {admin_token}"}

            # Login por PIN Maceta 2 (default 2222)
            r_pin = client.post(
                "/api/auth/pin-login", json={"pot_id": 2, "pin": "2222"}
            )
            assert r_pin.status_code == 200
            team2_token = r_pin.json()["token"]
            team2_hdr = {"Authorization": f"Bearer {team2_token}"}

            # Equipo 2 puede ver su maceta, pero no Maceta 1 ni Admin
            assert client.get("/api/pots/2", headers=team2_hdr).status_code == 200
            assert client.get("/api/pots/1", headers=team2_hdr).status_code == 403
            assert client.get("/api/admin/settings", headers=team2_hdr).status_code == 403

            # Admin edita racha de Maceta 2 y luego ejecuta "Reiniciar Planta"
            r_patch = client.patch(
                "/api/pots/2",
                json={"streak_days": 14, "cap_dry_raw": 880, "flow_pulses_per_ml": 4.7},
                headers=admin_hdr,
            )
            assert r_patch.status_code == 200
            assert r_patch.json()["streak_days"] == 14
            assert r_patch.json()["streak_color"] == "morado"

            r_reset = client.post(
                "/api/pots/2/reset-plant",
                json={"species_id": "perejil", "notes": "Fin de ciclo escolar"},
                headers=admin_hdr,
            )
            assert r_reset.status_code == 200
            assert r_reset.json()["species_id"] == "perejil"
            assert r_reset.json()["streak_days"] == 0
            assert r_reset.json()["streak_color"] == "sin_racha"

            # Verificar ciclo archivado
            r_cycles = client.get("/api/pots/2/cycles", headers=admin_hdr)
            assert r_cycles.status_code == 200
            cycles = r_cycles.json()
            assert len(cycles) == 1
            assert cycles[0]["species_id"] == "lechuga_crespa_baby"
            assert cycles[0]["final_streak_days"] == 14

            # Logout invalida token
            assert client.post("/api/auth/logout", headers=team2_hdr).status_code == 200
            assert client.get("/api/pots/2", headers=team2_hdr).status_code == 401
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Encarta Botánica Offline (8 especies, ES/EN, Primaria/Secundaria)
# ---------------------------------------------------------------------------
def test_encarta_botanica_catalog_and_endpoints(tmp_path: Path) -> None:
    catalog = load_encarta_botanica()
    assert len(catalog["species"]) == 8

    app, db, _exp, _worker, _mock = _build_test_context(tmp_path, with_hardware=False)
    try:
        with TestClient(app) as client:
            tok = client.post(
                "/api/auth/login", json={"username": "admin", "password": "admin"}
            ).json()["token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            r_es = client.get("/api/encarta?lang=es&mode=primaria", headers=hdr)
            assert r_es.status_code == 200
            data_es = r_es.json()
            assert len(data_es["species"]) == 8
            assert "did_you_know" in data_es["species"][0]["primaria"]
            assert "secundaria" not in data_es["species"][0]

            r_en = client.get(
                "/api/encarta/albahaca?lang=en&mode=secundaria", headers=hdr
            )
            assert r_en.status_code == 200
            albahaca = r_en.json()
            assert albahaca["common_name"] == "Basil"
            assert "watering_protocol" in albahaca["secundaria"]
            assert "primaria" not in albahaca

            assert (
                client.get("/api/encarta/inexistente", headers=hdr).status_code == 404
            )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Planificador Asíncrono (Rutinas Horarias + Histéresis Ventilador D9)
# ---------------------------------------------------------------------------
def test_scheduler_routines_and_fan_hysteresis(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "sched.db", backup_dir=tmp_path / "backups")
    exporter = ThesisCSVExporter(exports_dir=tmp_path / "exports")
    mock_port = InMemoryMockSerial()
    worker = SerialWorker(
        port="COM_TEST",
        reconnect_interval_s=0.05,
        exporter=exporter,
        serial_factory=lambda **_: mock_port,
    )
    scheduler = GreenhouseScheduler(db, worker)

    try:
        worker.start()
        deadline = time.monotonic() + 2.0
        while worker.status != "CONNECTED" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert worker.status == "CONNECTED"

        # Crear rutina horaria a las 08:30 para Maceta 1 (40 mL)
        db.create_schedule(
            pot_id=1,
            time_hhmm="08:30",
            volume_ml=40.0,
            days_of_week=[0, 1, 2, 3, 4, 5, 6],
            enabled=True,
        )

        # Inyectar telemetría real con temperatura alta (29.0 °C >= 28.0 °C)
        mock_port.push_rx_json(_sample_telemetry(temp_c=29.0, hum_rel_pct=65.0))
        deadline = time.monotonic() + 2.0
        while worker.get_latest_telemetry() is None and time.monotonic() < deadline:
            time.sleep(0.01)

        t_run = datetime(2026, 12, 28, 8, 30, 5)  # Lunes 08:30
        res1 = asyncio.run(scheduler.evaluate_once(now=t_run))
        assert len(res1["triggered_schedules"]) == 1
        assert res1["triggered_schedules"][0]["status"] == "DISPATCHED"
        assert res1["fan_action"] == "FAN_ON"
        assert scheduler.fan_state is True

        # Misma hora/minuto no debe duplicar riego; temperatura en zona muerta (26.5 °C) mantiene FAN ON
        mock_port.push_rx_json(_sample_telemetry(temp_c=26.5, hum_rel_pct=65.0))
        time.sleep(0.06)
        res2 = asyncio.run(scheduler.evaluate_once(now=t_run))
        assert res2["triggered_schedules"] == []
        assert res2["fan_action"] is None
        assert scheduler.fan_state is True

        # Baja temperatura <= 25.0 °C y humedad <= 70 % -> apaga ventilador D9
        mock_port.push_rx_json(_sample_telemetry(temp_c=24.5, hum_rel_pct=65.0))
        time.sleep(0.06)
        res3 = asyncio.run(scheduler.evaluate_once(now=t_run))
        assert res3["fan_action"] == "FAN_OFF"
        assert scheduler.fan_state is False
    finally:
        worker.stop()
        db.close()


# ---------------------------------------------------------------------------
# 5. WebSocket /ws/telemetry (1 Hz, DISCONNECTED sin datos falsos y conectado)
# ---------------------------------------------------------------------------
def test_websocket_telemetry_disconnected_and_connected(tmp_path: Path) -> None:
    # Caso A: Sin Arduino conectado -> DISCONNECTED, telemetry=None, simulation_mode=False
    app_disc, db_disc, _e, _w, _m = _build_test_context(
        tmp_path / "disc", with_hardware=False, ws_interval_s=0.05
    )
    try:
        with TestClient(app_disc) as client:
            with client.websocket_connect("/ws/telemetry") as ws:
                msg = ws.receive_json()
                assert msg["status"] == "DISCONNECTED"
                assert msg["connected"] is False
                assert msg["simulation_mode"] is False
                assert msg["telemetry"] is None
    finally:
        db_disc.close()

    # Caso B: Con Arduino conectado y telemetría real
    app_conn, db_conn, _e2, worker_conn, mock_port = _build_test_context(
        tmp_path / "conn", with_hardware=True, ws_interval_s=0.05
    )
    try:
        with TestClient(app_conn) as client:
            deadline = time.monotonic() + 2.0
            while worker_conn.status != "CONNECTED" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert mock_port is not None
            mock_port.push_rx_json(
                _sample_telemetry(temp_c=25.4, nivel_ok=False, corriente_a=4.2)
            )
            deadline = time.monotonic() + 2.0
            while (
                worker_conn.get_latest_telemetry() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)

            with client.websocket_connect("/ws/telemetry") as ws:
                msg = ws.receive_json()
                assert msg["status"] == "CONNECTED"
                assert msg["connected"] is True
                assert msg["telemetry"]["temp_c"] == pytest.approx(25.4)
                assert "TANK_EMPTY" in msg["alerts"]
                assert "INA219_OVERCURRENT" in msg["alerts"]
    finally:
        db_conn.close()


# ---------------------------------------------------------------------------
# 6. Endpoints de Control, Modos Pedagógicos, Perturbación y Dosificación
# ---------------------------------------------------------------------------
def test_control_modes_zp4510_and_thesis_endpoints(tmp_path: Path) -> None:
    app, db, exp, worker, mock_port = _build_test_context(tmp_path, with_hardware=True)
    try:
        with TestClient(app) as client:
            deadline = time.monotonic() + 2.0
            while worker.status != "CONNECTED" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert mock_port is not None

            admin_tok = client.post(
                "/api/auth/login", json={"username": "admin", "password": "admin"}
            ).json()["token"]
            admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

            team1_tok = client.post(
                "/api/auth/pin-login", json={"pot_id": 1, "pin": "1111"}
            ).json()["token"]
            team1_hdr = {"Authorization": f"Bearer {team1_tok}"}

            # En Modo Primaria: equipo no puede mover cartesiano por defecto (403)
            r_move_prim = client.post(
                "/api/control/move", json={"x": 50.0, "y": 50.0, "z": 100.0}, headers=team1_hdr
            )
            assert r_move_prim.status_code == 403

            # En Modo Primaria: riego usa volumen predefinido (rabanito = 35.0 mL)
            r_water_prim = client.post(
                "/api/control/water", json={"pot_id": 1, "volume_ml": 90.0}, headers=team1_hdr
            )
            assert r_water_prim.status_code == 200
            cmd_rec = worker.get_command_record(r_water_prim.json()["cmd_id"])
            assert cmd_rec is not None and cmd_rec.wait(timeout=2.0)
            water_cmds = [c for c in mock_port.tx_cmds if c["cmd"] == "WATER"]
            assert water_cmds[-1]["volume_ml"] == pytest.approx(35.0)

            # Cambiar a Modo Secundaria desde Admin
            assert (
                client.patch(
                    "/api/admin/settings",
                    json={"pedagogical_mode": "secundaria"},
                    headers=admin_hdr,
                ).status_code
                == 200
            )

            # En Modo Secundaria: equipo 1 puede mover dentro de su cuadrante [0..200, 0..200], fuera -> 403
            assert (
                client.post(
                    "/api/control/move",
                    json={"x": 120.0, "y": 120.0, "z": 100.0},
                    headers=team1_hdr,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/control/move",
                    json={"x": 300.0, "y": 300.0, "z": 100.0},
                    headers=team1_hdr,
                ).status_code
                == 403
            )

            # Tope de seguridad 150 mL
            assert (
                client.post(
                    "/api/control/water",
                    json={"pot_id": 1, "volume_ml": 200.0},
                    headers=team1_hdr,
                ).status_code
                == 400
            )

            # Bloqueo ZP4510 (nivel_ok=False) -> HTTP 409
            mock_port.push_rx_json(_sample_telemetry(nivel_ok=False))
            deadline = time.monotonic() + 2.0
            while (
                worker.get_latest_telemetry() is None
                or worker.get_latest_telemetry().nivel_ok
            ) and time.monotonic() < deadline:
                time.sleep(0.01)

            r_blocked = client.post(
                "/api/control/water",
                json={"pot_id": 1, "volume_ml": 30.0},
                headers=team1_hdr,
            )
            assert r_blocked.status_code == 409

            # Parada de emergencia STOP siempre permitida
            assert client.post("/api/control/stop", headers=team1_hdr).status_code == 200

            # Etiqueta de perturbación y ensayo de dosificación -> dosificacion.csv
            assert (
                client.put(
                    "/api/thesis/perturbation",
                    json={"label": "perturbacion_termica"},
                    headers=admin_hdr,
                ).json()["label"]
                == "perturbacion_termica"
            )

            r_dosif = client.post(
                "/api/thesis/dosificacion",
                json={
                    "ensayo_id": 1,
                    "pot_id": 1,
                    "volumen_objetivo_ml": 50.0,
                    "volumen_sensor_vp_ml": 50.4,
                    "pulsos_flujo": 227,
                    "volumen_probeta_vr_ml": 49.8,
                },
                headers=admin_hdr,
            )
            assert r_dosif.status_code == 201

            dosif_path = exp.get_path(DOSIFICACION_FILENAME)
            with dosif_path.open("r", newline="", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            assert len(rows) == 2
            assert rows[1][0] == "1"
            assert float(rows[1][5]) == pytest.approx(49.8)
    finally:
        db.close()
