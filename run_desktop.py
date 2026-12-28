"""Lanzador de escritorio nativo (pywebview) y modo navegador para E.D.E.N. / EVA.

Características:
- 100 % offline en 127.0.0.1 sobre un puerto libre asignado dinámicamente.
- Ejecuta uvicorn (`backend.main:create_app()`) en un hilo demonio y espera
  la confirmación del endpoint `/api/health` antes de abrir la ventana.
- Abre la HMI en una ventana nativa pywebview (título oficial, 1280x800,
  redimensionable y soporte de pantalla completa).
- Soporta `--browser` para abrir en el navegador local sin pywebview.
- Apagado ordenado de ProfilerWorker, GreenhouseScheduler, SerialWorker y
  respaldo diario automático de SQLite al cerrar la ventana.
"""

from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from typing import Optional, Sequence

import uvicorn
from fastapi import FastAPI

from backend.core.config import DEFAULT_HOST, SIMULATION_MODE
from backend.main import create_app

logger = logging.getLogger(__name__)

WINDOW_TITLE = "E.D.E.N. — Invernadero Mecatrónico Educativo"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 800
HEALTH_ENDPOINT = "/api/health"


def find_free_port(host: str = DEFAULT_HOST) -> int:
    """Encuentra un puerto TCP libre en la interfaz local indicada."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def wait_for_health(
    base_url: str,
    timeout_s: float = 15.0,
    interval_s: float = 0.15,
) -> bool:
    """Espera a que `/api/health` responda HTTP 200 antes de abrir la UI."""
    url = f"{base_url.rstrip('/')}{HEALTH_ENDPOINT}"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(interval_s)
    return False


class _ThreadedUvicornServer(uvicorn.Server):
    """Subclase de uvicorn.Server segura para ejecutarse en un hilo demonio."""

    def install_signal_handlers(self) -> None:  # pragma: no cover - solo hilo secundario
        # Los manejadores de señales de Python solo funcionan en el hilo principal.
        return None


class DesktopServer:
    """Administra el ciclo de vida de uvicorn en hilo demonio y su apagado ordenado."""

    def __init__(
        self,
        app: Optional[FastAPI] = None,
        host: str = DEFAULT_HOST,
        port: int = 0,
        log_level: str = "warning",
    ) -> None:
        if SIMULATION_MODE:
            raise RuntimeError("SIMULATION_MODE debe permanecer False.")
        self.app: FastAPI = app or create_app()
        self.host = host
        self.port = port if port > 0 else find_free_port(host)
        self._config = uvicorn.Config(
            app=self.app,
            host=self.host,
            port=self.port,
            log_level=log_level,
            access_log=False,
        )
        self._server = _ThreadedUvicornServer(self._config)
        self._thread: Optional[threading.Thread] = None
        self._shutdown_lock = threading.Lock()
        self._closed = False

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def start(self, wait_health: bool = True, timeout_s: float = 15.0) -> str:
        """Inicia uvicorn en un hilo demonio y espera `/api/health` si `wait_health=True`."""
        if self.is_running:
            return self.base_url

        self._closed = False
        self._server.should_exit = False
        self._thread = threading.Thread(
            target=self._server.run,
            name="eden-uvicorn",
            daemon=True,
        )
        self._thread.start()

        if wait_health:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if not self._thread.is_alive():
                    raise RuntimeError(
                        "El servidor uvicorn finalizó inesperadamente durante el arranque."
                    )
                if wait_for_health(self.base_url, timeout_s=0.35, interval_s=0.1):
                    return self.base_url
            self.shutdown()
            raise RuntimeError(
                f"Timeout ({timeout_s}s) esperando health-check en {self.base_url}{HEALTH_ENDPOINT}"
            )
        return self.base_url

    def shutdown(self, join_timeout_s: float = 10.0) -> None:
        """Apaga uvicorn ordenadamente y verifica cierre de workers y respaldo SQLite."""
        with self._shutdown_lock:
            if self._closed:
                return
            self._closed = True

            self._server.should_exit = True
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=join_timeout_s)

            # Red de seguridad si el hilo no terminó dentro del tiempo límite:
            # el lifespan de FastAPI ya ejecuta estos cierres en condiciones normales.
            if self._thread is not None and self._thread.is_alive():
                state = getattr(self.app, "state", None)
                if state is not None:
                    profiler = getattr(state, "profiler", None)
                    if profiler is not None:
                        try:
                            profiler.stop_session()
                        except Exception:
                            logger.exception("Error deteniendo ProfilerWorker en fallback")

                    worker = getattr(state, "serial_worker", None)
                    if worker is not None and getattr(worker, "is_running", False):
                        try:
                            worker.stop()
                        except Exception:
                            logger.exception("Error deteniendo SerialWorker en fallback")

                    db = getattr(state, "db", None)
                    if db is not None:
                        try:
                            db.backup_daily()
                        except Exception:
                            logger.exception("Error respaldando SQLite en fallback")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_desktop.py",
        description="Lanzador de escritorio 100 % offline para E.D.E.N. / EVA.",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Abre la HMI en el navegador web local sin usar pywebview.",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Interfaz local donde escuchar (por defecto: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Puerto TCP local (0 = selecciona un puerto libre automáticamente).",
    )
    parser.add_argument(
        "--windowed",
        action="store_true",
        help="Inicia en ventana de 1280x800 en lugar de pantalla completa.",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="En modo --browser, evita abrir automáticamente el navegador.",
    )
    return parser


def _run_browser_loop(base_url: str, auto_open: bool = True) -> None:
    logger.info("E.D.E.N. disponible en %s (modo navegador)", base_url)
    print(f"E.D.E.N. ejecutándose en: {base_url}")
    print("Presiona Ctrl+C para detener el servidor y ejecutar el respaldo diario.")
    if auto_open:
        webbrowser.open(base_url)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


def launch_desktop(argv: Optional[Sequence[str]] = None) -> int:
    """Punto de entrada principal del lanzador de escritorio."""
    if SIMULATION_MODE:
        raise RuntimeError("SIMULATION_MODE debe permanecer False.")

    args = build_arg_parser().parse_args(argv)
    server = DesktopServer(host=args.host, port=args.port)
    base_url = server.start(wait_health=True, timeout_s=15.0)

    try:
        if args.browser:
            _run_browser_loop(base_url, auto_open=not args.no_open)
            return 0

        try:
            import webview  # type: ignore[import-not-found]
        except ImportError:
            logger.warning(
                "pywebview no está instalado; cambiando automáticamente a modo --browser."
            )
            _run_browser_loop(base_url, auto_open=not args.no_open)
            return 0

        webview.create_window(
            WINDOW_TITLE,
            url=base_url,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            resizable=True,
            fullscreen=not args.windowed,
        )
        webview.start()
        return 0
    finally:
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(launch_desktop())
