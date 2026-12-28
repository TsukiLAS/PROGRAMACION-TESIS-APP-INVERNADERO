"""Persistencia SQLite en modo WAL para E.D.E.N. / EVA.

Gestiona de forma thread-safe (con `threading.RLock`):
- Usuarios y autenticación RBAC (`admin` / `admin` inicial y equipos Macetas 1–4 con PIN de 4 dígitos).
- Sesiones con expiración por inactividad configurable (15 min por defecto).
- Estado, calibración (capacitivo seco/agua, YF-S201 pulsos/mL), fueguito de racha y
  función "Reiniciar Planta" (archivado de ciclo anterior + reinicio de racha a 0).
- Registro de accesos, riegos, historial diario de telemetría real por maceta,
  ensayos de dosificación hídrica y respaldo automático diario de SQLite.
- Rutinas horarias de riego y configuración global del sistema.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import statistics
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Final, List, Optional, Tuple

from backend.core.config import (
    DATA_DIR,
    DEFAULT_INACTIVITY_TIMEOUT_MIN,
    DEFAULT_MAX_WATER_VOLUME_ML,
    POT_IDS,
    SQLITE_DB_PATH,
)
from backend.core.protocol import TelemetryPacket

ENCARTA_JSON_PATH: Final[Path] = Path(__file__).resolve().parent / "encarta_botanica.json"
DEFAULT_BACKUP_DIR_NAME: Final[str] = "backups"

_PBKDF2_ITERATIONS: Final[int] = 120_000

DEFAULT_SYSTEM_SETTINGS: Final[Dict[str, Any]] = {
    "pedagogical_mode": "primaria",
    "language": "es",
    "primaria_allow_cartesian": False,
    "primaria_allow_watering": True,
    "secundaria_enforce_quadrant": True,
    "max_water_volume_ml": float(DEFAULT_MAX_WATER_VOLUME_ML),
    "inactivity_timeout_min": int(DEFAULT_INACTIVITY_TIMEOUT_MIN),
    "forced_time_of_day": "auto",  # "auto" | "manana" | "mediodia" | "noche"
    "fan_auto_enabled": True,
    "fan_temp_on_c": 28.0,
    "fan_temp_off_c": 25.0,
    "fan_hum_on_pct": 80.0,
    "fan_hum_off_pct": 70.0,
    "ina219_max_current_a": 3.5,
    "ina219_min_voltage_v": 10.5,
    "ina219_max_voltage_v": 13.5,
    "active_session_label": "normal",
}

DEFAULT_POTS_SEED: Final[List[Dict[str, Any]]] = [
    {
        "pot_id": 1,
        "name": "Maceta 1",
        "species_id": "rabanito",
        "center_x": 100.0,
        "center_y": 100.0,
        "center_z": 150.0,
        "quadrant_x_min": 0.0,
        "quadrant_x_max": 200.0,
        "quadrant_y_min": 0.0,
        "quadrant_y_max": 200.0,
        "default_pin": "1111",
    },
    {
        "pot_id": 2,
        "name": "Maceta 2",
        "species_id": "lechuga_crespa_baby",
        "center_x": 300.0,
        "center_y": 100.0,
        "center_z": 150.0,
        "quadrant_x_min": 200.0,
        "quadrant_x_max": 400.0,
        "quadrant_y_min": 0.0,
        "quadrant_y_max": 200.0,
        "default_pin": "2222",
    },
    {
        "pot_id": 3,
        "name": "Maceta 3",
        "species_id": "albahaca",
        "center_x": 100.0,
        "center_y": 300.0,
        "center_z": 150.0,
        "quadrant_x_min": 0.0,
        "quadrant_x_max": 200.0,
        "quadrant_y_min": 200.0,
        "quadrant_y_max": 400.0,
        "default_pin": "3333",
    },
    {
        "pot_id": 4,
        "name": "Maceta 4",
        "species_id": "menta",
        "center_x": 300.0,
        "center_y": 300.0,
        "center_z": 150.0,
        "quadrant_x_min": 200.0,
        "quadrant_x_max": 400.0,
        "quadrant_y_min": 200.0,
        "quadrant_y_max": 400.0,
        "default_pin": "4444",
    },
]


def _pc_now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _pc_today_iso() -> str:
    return date.today().isoformat()


def get_streak_color(streak_days: int) -> str:
    """Retorna el color del fueguito de racha según AGENTS.md."""
    if streak_days <= 0:
        return "sin_racha"
    if streak_days <= 2:
        return "gris"
    if streak_days <= 6:
        return "naranja"
    if streak_days <= 13:
        return "rojo"
    if streak_days <= 20:
        return "morado"
    return "azul"


def load_encarta_botanica(path: Optional[Path] = None) -> Dict[str, Any]:
    """Carga el catálogo offline de Encarta Botánica desde JSON UTF-8."""
    target = (path or ENCARTA_JSON_PATH).resolve()
    with target.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _hash_secret(secret: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"{salt.hex()}${digest.hex()}"


def _verify_secret(secret: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return hmac.compare_digest(candidate, expected)


class Database:
    """Capa de persistencia SQLite en modo WAL para E.D.E.N. / EVA."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        backup_dir: Optional[Path] = None,
    ) -> None:
        self.db_path: Path = (db_path or SQLITE_DB_PATH).resolve()
        self.backup_dir: Path = (
            (backup_dir or (self.db_path.parent / DEFAULT_BACKUP_DIR_NAME)).resolve()
            if db_path is not None
            else (backup_dir or (DATA_DIR / DEFAULT_BACKUP_DIR_NAME)).resolve()
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._create_schema()
        self._seed_defaults()

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")

    def _create_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'team')),
                    pot_id INTEGER UNIQUE CHECK (pot_id IS NULL OR pot_id IN (1, 2, 3, 4)),
                    secret_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    username TEXT NOT NULL,
                    role TEXT NOT NULL CHECK (role IN ('admin', 'team')),
                    pot_id INTEGER,
                    created_at TEXT NOT NULL,
                    last_activity_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pots (
                    pot_id INTEGER PRIMARY KEY CHECK (pot_id IN (1, 2, 3, 4)),
                    name TEXT NOT NULL,
                    species_id TEXT NOT NULL,
                    planted_date TEXT NOT NULL,
                    streak_days INTEGER NOT NULL DEFAULT 0 CHECK (streak_days >= 0),
                    cap_dry_raw INTEGER NOT NULL DEFAULT 850,
                    cap_wet_raw INTEGER NOT NULL DEFAULT 320,
                    flow_pulses_per_ml REAL NOT NULL DEFAULT 4.5,
                    center_x REAL NOT NULL,
                    center_y REAL NOT NULL,
                    center_z REAL NOT NULL,
                    quadrant_x_min REAL NOT NULL,
                    quadrant_x_max REAL NOT NULL,
                    quadrant_y_min REAL NOT NULL,
                    quadrant_y_max REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS plant_cycles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pot_id INTEGER NOT NULL REFERENCES pots(pot_id) ON DELETE CASCADE,
                    species_id TEXT NOT NULL,
                    planted_date TEXT NOT NULL,
                    archived_at TEXT NOT NULL,
                    final_streak_days INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pot_id INTEGER NOT NULL REFERENCES pots(pot_id) ON DELETE CASCADE,
                    time_hhmm TEXT NOT NULL,
                    days_of_week_json TEXT NOT NULL DEFAULT '[]',
                    volume_ml REAL NOT NULL CHECK (volume_ml > 0),
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_by TEXT NOT NULL,
                    last_triggered_key TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    date_day TEXT NOT NULL,
                    temp_c REAL NOT NULL,
                    hum_rel_pct REAL NOT NULL,
                    press_hpa REAL,
                    hum_m1 REAL NOT NULL,
                    hum_m2 REAL NOT NULL,
                    hum_m3 REAL NOT NULL,
                    hum_m4 REAL NOT NULL,
                    temp_m1 REAL NOT NULL,
                    temp_m2 REAL NOT NULL,
                    temp_m3 REAL NOT NULL,
                    temp_m4 REAL NOT NULL,
                    flujo_ml REAL NOT NULL,
                    nivel_ok INTEGER NOT NULL,
                    voltaje_v REAL NOT NULL,
                    corriente_a REAL NOT NULL,
                    potencia_w REAL NOT NULL,
                    pos_x REAL NOT NULL,
                    pos_y REAL NOT NULL,
                    pos_z REAL NOT NULL,
                    estado_fsm TEXT NOT NULL,
                    etiqueta_sesion TEXT NOT NULL DEFAULT 'normal'
                );

                CREATE INDEX IF NOT EXISTS idx_telemetry_date_day
                    ON telemetry_history(date_day);

                CREATE TABLE IF NOT EXISTS access_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    username TEXT NOT NULL,
                    role TEXT NOT NULL,
                    pot_id INTEGER,
                    action TEXT NOT NULL,
                    success INTEGER NOT NULL,
                    detail TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS watering_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    pot_id INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    volume_target_ml REAL NOT NULL,
                    volume_actual_ml REAL,
                    pulses INTEGER,
                    source TEXT NOT NULL,
                    cmd_id TEXT,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS dosificacion_trials (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    ensayo_id INTEGER NOT NULL,
                    pot_id INTEGER NOT NULL,
                    volumen_objetivo_ml REAL NOT NULL,
                    volumen_sensor_vp_ml REAL NOT NULL,
                    pulsos_flujo INTEGER NOT NULL,
                    volumen_probeta_vr_ml REAL,
                    cmd_id TEXT,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS ia_eval_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    consulta_id INTEGER NOT NULL,
                    timestamp TEXT NOT NULL,
                    pregunta TEXT NOT NULL,
                    snapshot_telemetria_real TEXT NOT NULL,
                    respuesta_llm TEXT NOT NULL,
                    stt_ms REAL NOT NULL DEFAULT 0.0,
                    llm_ms REAL NOT NULL DEFAULT 0.0,
                    tts_ms REAL NOT NULL DEFAULT 0.0,
                    interpretacion INTEGER,
                    recuperacion_datos INTEGER,
                    coherencia INTEGER,
                    fidelidad INTEGER
                );
                """
            )

    def _seed_defaults(self) -> None:
        now = _pc_now_iso()
        today = _pc_today_iso()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                # 1. Usuario admin inicial (admin / admin)
                existing_admin = cur.execute(
                    "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
                ).fetchone()
                if existing_admin is None:
                    cur.execute(
                        """
                        INSERT INTO users (username, role, pot_id, secret_hash, created_at, updated_at)
                        VALUES (?, 'admin', NULL, ?, ?, ?)
                        """,
                        ("admin", _hash_secret("admin"), now, now),
                    )

                # 2. Equipos de macetas 1–4 y configuración inicial de macetas
                for seed in DEFAULT_POTS_SEED:
                    pot_id = seed["pot_id"]
                    existing_team = cur.execute(
                        "SELECT id FROM users WHERE pot_id = ? LIMIT 1", (pot_id,)
                    ).fetchone()
                    if existing_team is None:
                        cur.execute(
                            """
                            INSERT INTO users (username, role, pot_id, secret_hash, created_at, updated_at)
                            VALUES (?, 'team', ?, ?, ?, ?)
                            """,
                            (
                                f"equipo{pot_id}",
                                pot_id,
                                _hash_secret(seed["default_pin"]),
                                now,
                                now,
                            ),
                        )

                    existing_pot = cur.execute(
                        "SELECT pot_id FROM pots WHERE pot_id = ? LIMIT 1", (pot_id,)
                    ).fetchone()
                    if existing_pot is None:
                        cur.execute(
                            """
                            INSERT INTO pots (
                                pot_id, name, species_id, planted_date, streak_days,
                                cap_dry_raw, cap_wet_raw, flow_pulses_per_ml,
                                center_x, center_y, center_z,
                                quadrant_x_min, quadrant_x_max, quadrant_y_min, quadrant_y_max,
                                updated_at
                            ) VALUES (?, ?, ?, ?, 0, 850, 320, 4.5, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                pot_id,
                                seed["name"],
                                seed["species_id"],
                                today,
                                seed["center_x"],
                                seed["center_y"],
                                seed["center_z"],
                                seed["quadrant_x_min"],
                                seed["quadrant_x_max"],
                                seed["quadrant_y_min"],
                                seed["quadrant_y_max"],
                                now,
                            ),
                        )

                # 3. Configuración global por defecto
                for key, value in DEFAULT_SYSTEM_SETTINGS.items():
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO system_settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        """,
                        (key, json.dumps(value), now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Autenticación, RBAC y Sesiones
    # ------------------------------------------------------------------
    def authenticate_user(
        self, username: str, password: str
    ) -> Optional[Dict[str, Any]]:
        """Autentica un usuario (admin o equipo) por usuario y contraseña/PIN."""
        cleaned_user = username.strip()
        with self._lock:
            row = self._conn.execute(
                "SELECT id, username, role, pot_id, secret_hash FROM users WHERE username = ?",
                (cleaned_user,),
            ).fetchone()
            if row is None or not _verify_secret(password, row["secret_hash"]):
                self.log_access(
                    username=cleaned_user or "unknown",
                    role="unknown",
                    pot_id=None,
                    action="LOGIN",
                    success=False,
                    detail="Credenciales inválidas",
                )
                return None

            session = self.create_session(
                user_id=row["id"],
                username=row["username"],
                role=row["role"],
                pot_id=row["pot_id"],
            )
            self.log_access(
                username=row["username"],
                role=row["role"],
                pot_id=row["pot_id"],
                action="LOGIN",
                success=True,
                detail="Login por usuario/contraseña",
            )
            return session

    def authenticate_pot_pin(
        self, pot_id: int, pin: str
    ) -> Optional[Dict[str, Any]]:
        """Autentica al equipo de una maceta (1–4) mediante PIN de 4 dígitos."""
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        with self._lock:
            row = self._conn.execute(
                "SELECT id, username, role, pot_id, secret_hash FROM users WHERE pot_id = ? AND role = 'team'",
                (pot_id,),
            ).fetchone()
            if row is None or not _verify_secret(pin, row["secret_hash"]):
                self.log_access(
                    username=f"equipo{pot_id}",
                    role="team",
                    pot_id=pot_id,
                    action="PIN_LOGIN",
                    success=False,
                    detail="PIN incorrecto",
                )
                return None

            session = self.create_session(
                user_id=row["id"],
                username=row["username"],
                role=row["role"],
                pot_id=row["pot_id"],
            )
            self.log_access(
                username=row["username"],
                role=row["role"],
                pot_id=row["pot_id"],
                action="PIN_LOGIN",
                success=True,
                detail=f"Acceso a maceta {pot_id} por PIN",
            )
            return session

    def create_session(
        self,
        *,
        user_id: int,
        username: str,
        role: str,
        pot_id: Optional[int],
    ) -> Dict[str, Any]:
        token = secrets.token_urlsafe(32)
        now = _pc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (token, user_id, username, role, pot_id, created_at, last_activity_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (token, user_id, username, role, pot_id, now, now),
            )
            return {
                "token": token,
                "user_id": user_id,
                "username": username,
                "role": role,
                "pot_id": pot_id,
                "created_at": now,
                "last_activity_at": now,
            }

    def validate_session(
        self,
        token: str,
        *,
        touch: bool = True,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        """Valida un token y verifica el cierre de sesión por inactividad."""
        if not token:
            return None
        current_dt = now or datetime.now()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE token = ?",
                (token,),
            ).fetchone()
            if row is None:
                return None

            timeout_min = int(self.get_setting("inactivity_timeout_min", 15))
            if timeout_min > 0:
                last_dt = datetime.fromisoformat(row["last_activity_at"])
                if (current_dt - last_dt) > timedelta(minutes=timeout_min):
                    self._conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                    self.log_access(
                        username=row["username"],
                        role=row["role"],
                        pot_id=row["pot_id"],
                        action="SESSION_EXPIRED",
                        success=False,
                        detail=f"Inactividad > {timeout_min} min",
                    )
                    return None

            last_activity = row["last_activity_at"]
            if touch:
                last_activity = current_dt.isoformat(timespec="seconds")
                self._conn.execute(
                    "UPDATE sessions SET last_activity_at = ? WHERE token = ?",
                    (last_activity, token),
                )

            return {
                "token": row["token"],
                "user_id": row["user_id"],
                "username": row["username"],
                "role": row["role"],
                "pot_id": row["pot_id"],
                "created_at": row["created_at"],
                "last_activity_at": last_activity,
            }

    def revoke_session(self, token: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT username, role, pot_id FROM sessions WHERE token = ?",
                (token,),
            ).fetchone()
            cur = self._conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            if row is not None:
                self.log_access(
                    username=row["username"],
                    role=row["role"],
                    pot_id=row["pot_id"],
                    action="LOGOUT",
                    success=True,
                    detail="Cierre de sesión",
                )
            return cur.rowcount > 0

    def update_admin_credentials(
        self, new_username: str, new_password: str
    ) -> Dict[str, Any]:
        cleaned_user = new_username.strip()
        if not cleaned_user or len(new_password) < 4:
            raise ValueError(
                "El usuario no puede estar vacío y la contraseña debe tener al menos 4 caracteres."
            )
        now = _pc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE users
                SET username = ?, secret_hash = ?, updated_at = ?
                WHERE role = 'admin'
                """,
                (cleaned_user, _hash_secret(new_password), now),
            )
            return {"username": cleaned_user, "updated_at": now}

    def update_pot_pin(self, pot_id: int, new_pin: str) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        if not (len(new_pin) == 4 and new_pin.isdigit()):
            raise ValueError("El PIN de equipo debe tener exactamente 4 dígitos numéricos.")
        now = _pc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE users
                SET secret_hash = ?, updated_at = ?
                WHERE pot_id = ? AND role = 'team'
                """,
                (_hash_secret(new_pin), now, pot_id),
            )
            return {"pot_id": pot_id, "updated_at": now}

    # ------------------------------------------------------------------
    # Macetas, Racha, Calibración y Reiniciar Planta
    # ------------------------------------------------------------------
    def _pot_row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["streak_color"] = get_streak_color(int(data["streak_days"]))
        return data

    def list_pots(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pots ORDER BY pot_id ASC"
            ).fetchall()
            return [self._pot_row_to_dict(r) for r in rows]

    def get_pot(self, pot_id: int) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM pots WHERE pot_id = ?", (pot_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Maceta {pot_id} no encontrada.")
            return self._pot_row_to_dict(row)

    def update_pot(self, pot_id: int, **fields: Any) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        allowed = {
            "name",
            "species_id",
            "planted_date",
            "streak_days",
            "cap_dry_raw",
            "cap_wet_raw",
            "flow_pulses_per_ml",
            "center_x",
            "center_y",
            "center_z",
            "quadrant_x_min",
            "quadrant_x_max",
            "quadrant_y_min",
            "quadrant_y_max",
        }
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_pot(pot_id)
        if "streak_days" in updates and int(updates["streak_days"]) < 0:
            raise ValueError("La racha no puede ser negativa.")
        if "flow_pulses_per_ml" in updates and float(updates["flow_pulses_per_ml"]) <= 0:
            raise ValueError("flow_pulses_per_ml debe ser > 0.")

        updates["updated_at"] = _pc_now_iso()
        assignments = ", ".join(f"{col} = ?" for col in updates.keys())
        values = list(updates.values()) + [pot_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE pots SET {assignments} WHERE pot_id = ?",
                values,
            )
            return self.get_pot(pot_id)

    def reset_plant(
        self,
        pot_id: int,
        new_species_id: str,
        new_planted_date: Optional[str] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        """Archiva el ciclo anterior, reinicia la racha a 0 y asigna nueva especie."""
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        now = _pc_now_iso()
        planted_date = new_planted_date or _pc_today_iso()
        with self._lock:
            current = self.get_pot(pot_id)
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                cur.execute(
                    """
                    INSERT INTO plant_cycles (
                        pot_id, species_id, planted_date, archived_at, final_streak_days, notes
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pot_id,
                        current["species_id"],
                        current["planted_date"],
                        now,
                        int(current["streak_days"]),
                        notes,
                    ),
                )
                cur.execute(
                    """
                    UPDATE pots
                    SET species_id = ?, planted_date = ?, streak_days = 0, updated_at = ?
                    WHERE pot_id = ?
                    """,
                    (new_species_id, planted_date, now, pot_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return self.get_pot(pot_id)

    def list_plant_cycles(self, pot_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if pot_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM plant_cycles WHERE pot_id = ? ORDER BY id DESC",
                    (pot_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM plant_cycles ORDER BY id DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Configuración Global del Sistema
    # ------------------------------------------------------------------
    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value_json FROM system_settings"
            ).fetchall()
            result = dict(DEFAULT_SYSTEM_SETTINGS)
            for row in rows:
                result[row["key"]] = json.loads(row["value_json"])
            return result

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM system_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return DEFAULT_SYSTEM_SETTINGS.get(key, default)
            return json.loads(row["value_json"])

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now = _pc_now_iso()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            try:
                for key, value in updates.items():
                    if key not in DEFAULT_SYSTEM_SETTINGS:
                        raise ValueError(f"Configuración desconocida: {key}")
                    cur.execute(
                        """
                        INSERT INTO system_settings (key, value_json, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at = excluded.updated_at
                        """,
                        (key, json.dumps(value), now),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            return self.get_settings()

    # ------------------------------------------------------------------
    # Rutinas Horarias de Riego
    # ------------------------------------------------------------------
    def _schedule_row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "pot_id": row["pot_id"],
            "time_hhmm": row["time_hhmm"],
            "days_of_week": json.loads(row["days_of_week_json"]),
            "volume_ml": float(row["volume_ml"]),
            "enabled": bool(row["enabled"]),
            "created_by": row["created_by"],
            "last_triggered_key": row["last_triggered_key"],
            "created_at": row["created_at"],
        }

    def list_schedules(
        self, pot_id: Optional[int] = None, *, enabled_only: bool = False
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if pot_id is not None:
            clauses.append("pot_id = ?")
            params.append(pot_id)
        if enabled_only:
            clauses.append("enabled = 1")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM schedules {where_sql} ORDER BY time_hhmm ASC, id ASC",
                params,
            ).fetchall()
            return [self._schedule_row_to_dict(r) for r in rows]

    def create_schedule(
        self,
        *,
        pot_id: int,
        time_hhmm: str,
        volume_ml: float,
        days_of_week: Optional[List[int]] = None,
        enabled: bool = True,
        created_by: str = "admin",
    ) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        if volume_ml <= 0:
            raise ValueError("El volumen de riego debe ser > 0.")
        days = sorted({int(d) for d in (days_of_week or []) if 0 <= int(d) <= 6})
        now = _pc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO schedules (
                    pot_id, time_hhmm, days_of_week_json, volume_ml, enabled, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pot_id, time_hhmm, json.dumps(days), float(volume_ml), int(enabled), created_by, now),
            )
            row = self._conn.execute(
                "SELECT * FROM schedules WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return self._schedule_row_to_dict(row)

    def get_schedule(self, schedule_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
            ).fetchone()
            return self._schedule_row_to_dict(row) if row is not None else None

    def update_schedule(self, schedule_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        existing = self.get_schedule(schedule_id)
        if existing is None:
            return None
        updates: Dict[str, Any] = {}
        if "time_hhmm" in fields and fields["time_hhmm"] is not None:
            updates["time_hhmm"] = fields["time_hhmm"]
        if "days_of_week" in fields and fields["days_of_week"] is not None:
            days = sorted({int(d) for d in fields["days_of_week"] if 0 <= int(d) <= 6})
            updates["days_of_week_json"] = json.dumps(days)
        if "volume_ml" in fields and fields["volume_ml"] is not None:
            if float(fields["volume_ml"]) <= 0:
                raise ValueError("El volumen debe ser > 0.")
            updates["volume_ml"] = float(fields["volume_ml"])
        if "enabled" in fields and fields["enabled"] is not None:
            updates["enabled"] = int(bool(fields["enabled"]))

        if not updates:
            return existing
        assignments = ", ".join(f"{col} = ?" for col in updates.keys())
        values = list(updates.values()) + [schedule_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE schedules SET {assignments} WHERE id = ?", values
            )
            return self.get_schedule(schedule_id)

    def delete_schedule(self, schedule_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            return cur.rowcount > 0

    def mark_schedule_triggered(self, schedule_id: int, trigger_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE schedules SET last_triggered_key = ? WHERE id = ?",
                (trigger_key, schedule_id),
            )

    # ------------------------------------------------------------------
    # Telemetría Real, Historial Diario y Logs
    # ------------------------------------------------------------------
    def record_telemetry(
        self, packet: TelemetryPacket, etiqueta_sesion: str = "normal"
    ) -> None:
        ts = packet.timestamp or _pc_now_iso()
        date_day = ts[:10]
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO telemetry_history (
                    timestamp, date_day, temp_c, hum_rel_pct, press_hpa,
                    hum_m1, hum_m2, hum_m3, hum_m4,
                    temp_m1, temp_m2, temp_m3, temp_m4,
                    flujo_ml, nivel_ok, voltaje_v, corriente_a, potencia_w,
                    pos_x, pos_y, pos_z, estado_fsm, etiqueta_sesion
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    date_day,
                    packet.temp_c,
                    packet.hum_rel_pct,
                    packet.press_hpa,
                    packet.hum_m1,
                    packet.hum_m2,
                    packet.hum_m3,
                    packet.hum_m4,
                    packet.temp_m1,
                    packet.temp_m2,
                    packet.temp_m3,
                    packet.temp_m4,
                    packet.flujo_ml,
                    int(packet.nivel_ok),
                    packet.voltaje_v,
                    packet.corriente_a,
                    packet.potencia_w,
                    packet.pos_x,
                    packet.pos_y,
                    packet.pos_z,
                    packet.estado_fsm,
                    etiqueta_sesion,
                ),
            )

    def get_daily_pot_history(
        self, pot_id: Optional[int] = None, days: int = 7
    ) -> List[Dict[str, Any]]:
        """Retorna promedios diarios por maceta (o las 4 macetas para comparativa)."""
        since_day = (date.today() - timedelta(days=max(days - 1, 0))).isoformat()
        with self._lock:
            if pot_id is not None:
                if pot_id not in POT_IDS:
                    raise ValueError(f"Maceta inválida: {pot_id}")
                rows = self._conn.execute(
                    f"""
                    SELECT
                        date_day,
                        COUNT(*) AS samples,
                        ROUND(AVG(hum_m{pot_id}), 2) AS avg_hum_pct,
                        ROUND(MIN(hum_m{pot_id}), 2) AS min_hum_pct,
                        ROUND(MAX(hum_m{pot_id}), 2) AS max_hum_pct,
                        ROUND(AVG(temp_m{pot_id}), 2) AS avg_temp_c,
                        ROUND(AVG(temp_c), 2) AS avg_air_temp_c,
                        ROUND(AVG(hum_rel_pct), 2) AS avg_air_hum_pct
                    FROM telemetry_history
                    WHERE date_day >= ?
                    GROUP BY date_day
                    ORDER BY date_day DESC
                    """,
                    (since_day,),
                ).fetchall()
                return [dict(r) for r in rows]

            rows = self._conn.execute(
                """
                SELECT
                    date_day,
                    COUNT(*) AS samples,
                    ROUND(AVG(hum_m1), 2) AS avg_hum_m1,
                    ROUND(AVG(hum_m2), 2) AS avg_hum_m2,
                    ROUND(AVG(hum_m3), 2) AS avg_hum_m3,
                    ROUND(AVG(hum_m4), 2) AS avg_hum_m4,
                    ROUND(AVG(temp_m1), 2) AS avg_temp_m1,
                    ROUND(AVG(temp_m2), 2) AS avg_temp_m2,
                    ROUND(AVG(temp_m3), 2) AS avg_temp_m3,
                    ROUND(AVG(temp_m4), 2) AS avg_temp_m4
                FROM telemetry_history
                WHERE date_day >= ?
                GROUP BY date_day
                ORDER BY date_day DESC
                """,
                (since_day,),
            ).fetchall()
            return [dict(r) for r in rows]

    def log_access(
        self,
        *,
        username: str,
        role: str,
        pot_id: Optional[int],
        action: str,
        success: bool,
        detail: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO access_logs (timestamp, username, role, pot_id, action, success, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (_pc_now_iso(), username, role, pot_id, action, int(success), detail),
            )

    def list_access_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM access_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def log_watering(
        self,
        *,
        pot_id: int,
        username: str,
        volume_target_ml: float,
        source: str,
        status: str,
        volume_actual_ml: Optional[float] = None,
        pulses: Optional[int] = None,
        cmd_id: Optional[str] = None,
        detail: str = "",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO watering_logs (
                    timestamp, pot_id, username, volume_target_ml,
                    volume_actual_ml, pulses, source, cmd_id, status, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _pc_now_iso(),
                    pot_id,
                    username,
                    float(volume_target_ml),
                    volume_actual_ml,
                    pulses,
                    source,
                    cmd_id,
                    status,
                    detail,
                ),
            )
            return int(cur.lastrowid)

    def list_watering_logs(
        self, pot_id: Optional[int] = None, limit: int = 100
    ) -> List[Dict[str, Any]]:
        with self._lock:
            if pot_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM watering_logs WHERE pot_id = ? ORDER BY id DESC LIMIT ?",
                    (pot_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM watering_logs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Ensayos de Dosificación (Tesis)
    # ------------------------------------------------------------------
    def add_dosificacion_trial(
        self,
        *,
        ensayo_id: int,
        pot_id: int,
        volumen_objetivo_ml: float,
        volumen_sensor_vp_ml: float,
        pulsos_flujo: int,
        volumen_probeta_vr_ml: Optional[float] = None,
        cmd_id: Optional[str] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        if pot_id not in POT_IDS:
            raise ValueError(f"Maceta inválida: {pot_id}")
        now = _pc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO dosificacion_trials (
                    timestamp, ensayo_id, pot_id, volumen_objetivo_ml,
                    volumen_sensor_vp_ml, pulsos_flujo, volumen_probeta_vr_ml,
                    cmd_id, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    ensayo_id,
                    pot_id,
                    float(volumen_objetivo_ml),
                    float(volumen_sensor_vp_ml),
                    int(pulsos_flujo),
                    volumen_probeta_vr_ml,
                    cmd_id,
                    notes,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM dosificacion_trials WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def list_dosificacion_trials(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dosificacion_trials ORDER BY id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Telemetría Reciente y Evaluación de 50 Consultas IA (Tesis)
    # ------------------------------------------------------------------
    def get_recent_telemetry(self, limit: int = 30) -> List[Dict[str, Any]]:
        """Retorna las últimas `limit` lecturas reales en orden cronológico."""
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM telemetry_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def add_ia_eval_log(
        self,
        *,
        pregunta: str,
        snapshot_telemetria_real: str,
        respuesta_llm: str,
        stt_ms: float = 0.0,
        llm_ms: float = 0.0,
        tts_ms: float = 0.0,
        interpretacion: Optional[int] = None,
        recuperacion_datos: Optional[int] = None,
        coherencia: Optional[int] = None,
        fidelidad: Optional[int] = None,
        consulta_id: Optional[int] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        ts = timestamp or _pc_now_iso()
        with self._lock:
            if consulta_id is None:
                row_max = self._conn.execute(
                    "SELECT COALESCE(MAX(consulta_id), 0) AS max_id FROM ia_eval_logs"
                ).fetchone()
                assigned_id = int(row_max["max_id"]) + 1
            else:
                assigned_id = int(consulta_id)

            cur = self._conn.execute(
                """
                INSERT INTO ia_eval_logs (
                    consulta_id, timestamp, pregunta, snapshot_telemetria_real,
                    respuesta_llm, stt_ms, llm_ms, tts_ms,
                    interpretacion, recuperacion_datos, coherencia, fidelidad
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assigned_id,
                    ts,
                    pregunta,
                    snapshot_telemetria_real,
                    respuesta_llm,
                    float(stt_ms),
                    float(llm_ms),
                    float(tts_ms),
                    interpretacion,
                    recuperacion_datos,
                    coherencia,
                    fidelidad,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM ia_eval_logs WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def list_ia_eval_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ia_eval_logs ORDER BY consulta_id ASC, id ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_ia_eval_summary(self, target_total: int = 50) -> Dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT stt_ms, llm_ms, tts_ms,
                       interpretacion, recuperacion_datos, coherencia, fidelidad
                FROM ia_eval_logs
                """
            ).fetchall()
            total = len(rows)
            if total == 0:
                return {
                    "total": 0,
                    "target": target_total,
                    "remaining": target_total,
                    "completed": False,
                    "avg_stt_ms": 0.0,
                    "avg_llm_ms": 0.0,
                    "avg_tts_ms": 0.0,
                    "avg_precision_score": None,
                }
            avg_stt = round(sum(float(r["stt_ms"]) for r in rows) / total, 3)
            avg_llm = round(sum(float(r["llm_ms"]) for r in rows) / total, 3)
            avg_tts = round(sum(float(r["tts_ms"]) for r in rows) / total, 3)
            rubric_scores: List[float] = []
            for r in rows:
                for col in (
                    "interpretacion",
                    "recuperacion_datos",
                    "coherencia",
                    "fidelidad",
                ):
                    if r[col] is not None:
                        rubric_scores.append(float(r[col]))
            avg_prec = (
                round(sum(rubric_scores) / len(rubric_scores), 3)
                if rubric_scores
                else None
            )
            return {
                "total": total,
                "target": target_total,
                "remaining": max(0, target_total - total),
                "completed": total >= target_total,
                "avg_stt_ms": avg_stt,
                "avg_llm_ms": avg_llm,
                "avg_tts_ms": avg_tts,
                "avg_precision_score": avg_prec,
            }

    # ------------------------------------------------------------------
    # Respaldo Diario y Cierre
    # ------------------------------------------------------------------
    def backup_daily(self, backup_date: Optional[str] = None) -> Path:
        """Crea un respaldo consistente de SQLite usando sqlite3.Connection.backup()."""
        day_str = backup_date or _pc_today_iso()
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        dest_path = self.backup_dir / f"eden_{day_str}.db"
        with self._lock:
            dest_conn = sqlite3.connect(str(dest_path))
            try:
                self._conn.backup(dest_conn)
                dest_conn.commit()
            finally:
                dest_conn.close()
        return dest_path

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def enrich_dosificacion_trial(trial: Dict[str, Any]) -> Dict[str, Any]:
    """Calcula errores absolutos y relativos entre objetivo, V_p y V_r."""
    obj = float(trial["volumen_objetivo_ml"])
    vp = float(trial["volumen_sensor_vp_ml"])
    vr_raw = trial.get("volumen_probeta_vr_ml")
    vr = float(vr_raw) if vr_raw is not None else None

    error_vp = round(vp - obj, 3)
    error_rel_vp = round(abs(vp - obj) / obj * 100.0, 2) if obj > 0 else None

    if vr is not None:
        error_vr: Optional[float] = round(vr - obj, 3)
        error_vp_vr: Optional[float] = round(vp - vr, 3)
        error_rel_vr: Optional[float] = (
            round(abs(vr - obj) / obj * 100.0, 2) if obj > 0 else None
        )
        error_rel_vp_vr: Optional[float] = (
            round(abs(vp - vr) / vr * 100.0, 2) if vr > 0 else None
        )
    else:
        error_vr = None
        error_vp_vr = None
        error_rel_vr = None
        error_rel_vp_vr = None

    return {
        **trial,
        "error_vp_ml": error_vp,
        "error_relativo_vp_pct": error_rel_vp,
        "error_vr_ml": error_vr,
        "error_sensor_vs_probeta_ml": error_vp_vr,
        "error_relativo_vr_pct": error_rel_vr,
        "error_relativo_sensor_vs_probeta_pct": error_rel_vp_vr,
    }


def compute_dosificacion_metrics(
    trials: List[Dict[str, Any]], *, objetivo_ensayos: int = 20
) -> Dict[str, Any]:
    """Calcula errores medios (MAE) y desviaciones estándar de dosificación."""
    enriched = [enrich_dosificacion_trial(t) for t in trials]
    total = len(enriched)
    if total == 0:
        return {
            "total_ensayos": 0,
            "objetivo_ensayos": objetivo_ensayos,
            "ensayos_con_probeta": 0,
            "mae_vp_ml": 0.0,
            "std_error_vp_ml": 0.0,
            "mae_vr_ml": None,
            "std_error_vr_ml": None,
            "mae_sensor_vs_probeta_ml": None,
            "std_sensor_vs_probeta_ml": None,
        }

    err_vp_list = [float(t["error_vp_ml"]) for t in enriched]
    mae_vp = round(sum(abs(e) for e in err_vp_list) / total, 3)
    std_vp = round(statistics.stdev(err_vp_list), 3) if total >= 2 else 0.0

    with_vr = [t for t in enriched if t["error_vr_ml"] is not None]
    n_vr = len(with_vr)
    if n_vr > 0:
        err_vr_list = [float(t["error_vr_ml"]) for t in with_vr]
        err_vp_vr_list = [float(t["error_sensor_vs_probeta_ml"]) for t in with_vr]
        mae_vr: Optional[float] = round(sum(abs(e) for e in err_vr_list) / n_vr, 3)
        std_vr: Optional[float] = (
            round(statistics.stdev(err_vr_list), 3) if n_vr >= 2 else 0.0
        )
        mae_vp_vr: Optional[float] = round(
            sum(abs(e) for e in err_vp_vr_list) / n_vr, 3
        )
        std_vp_vr: Optional[float] = (
            round(statistics.stdev(err_vp_vr_list), 3) if n_vr >= 2 else 0.0
        )
    else:
        mae_vr = None
        std_vr = None
        mae_vp_vr = None
        std_vp_vr = None

    return {
        "total_ensayos": total,
        "objetivo_ensayos": objetivo_ensayos,
        "ensayos_con_probeta": n_vr,
        "mae_vp_ml": mae_vp,
        "std_error_vp_ml": std_vp,
        "mae_vr_ml": mae_vr,
        "std_error_vr_ml": std_vr,
        "mae_sensor_vs_probeta_ml": mae_vp_vr,
        "std_sensor_vs_probeta_ml": std_vp_vr,
    }

