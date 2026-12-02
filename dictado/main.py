"""Punto de entrada de la app de menú.

  .venv/bin/python -m dictado.main        (o ./run.sh para dejarla corriendo)
"""

from __future__ import annotations

import faulthandler
import fcntl
import os
import sys
import time

from .config import LOG_PATH, PROJECT_ROOT, load_config
from .menubar import DictadoApp

_lock_handle = None  # global: el lock vive lo que viva el proceso


def _acquire_lock() -> bool:
    """Instancia única vía flock — atómico, sin la carrera de pgrep (dos
    instancias lanzadas a la vez se veían mutuamente y ambas salían)."""
    global _lock_handle
    _lock_handle = open(PROJECT_ROOT / ".dictado.lock", "w")
    try:
        fcntl.flock(_lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


_LOG_MAX_BYTES = 5 * 1024 * 1024


def _setup_log() -> None:
    """stdout/stderr → ~/Library/Logs/Dictado.log (visible en Consola.app).

    Lanzada por LaunchServices la app no hereda la redirección de launchd, así
    que sin esto todo print y traceback se perdía. faulthandler vuelca la pila
    de Python también cuando el proceso muere por una señal nativa (SIGTRAP de
    libdispatch, SIGSEGV), que es justo el caso que no deja traceback.
    """
    global _log_handle
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > _LOG_MAX_BYTES:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.1"))
        _log_handle = open(LOG_PATH, "a", buffering=1)
        sys.stdout = sys.stderr = _log_handle
        faulthandler.enable(_log_handle, all_threads=True)
        print(f"\n=== dictado arranca {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} ===")
    except Exception:
        pass  # sin log la app funciona igual


_log_handle = None


def main() -> None:
    _setup_log()
    if not _acquire_lock():
        # exit 0 para que KeepAlive/SuccessfulExit no relance en loop.
        print("dictado ya está corriendo; saliendo.")
        sys.exit(0)
    cfg = load_config()
    DictadoApp(cfg).run()


if __name__ == "__main__":
    main()
