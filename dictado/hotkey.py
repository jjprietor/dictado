"""Hotkey global con pynput: push-to-talk (mantener) o toggle.

Requiere permiso de Input Monitoring (Ajustes → Privacidad y seguridad →
Monitorización de entrada) para la app anfitriona.

Los callbacks on_start/on_stop se ejecutan en el hilo del listener de pynput:
deben ser rápidos (encolar trabajo, no procesarlo). Si el callback tarda,
macOS desactiva el event tap (kCGEventTapDisabledByTimeout) y la tecla deja
de responder sin que el hilo muera.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from pynput import keyboard
from pynput._util import darwin as _pynput_darwin
from Quartz import CGEventTapEnable

from .config import HotkeyConfig

# Tipos de evento que macOS entrega al callback cuando desactiva el tap.
_TAP_DISABLED_BY_TIMEOUT = 0xFFFFFFFE
_TAP_DISABLED_BY_USER_INPUT = 0xFFFFFFFF

_keycode_context: tuple | None = None


def prime_keycode_context() -> None:
    """Captura el layout de teclado. LLAMAR DESDE EL HILO PRINCIPAL.

    pynput lo calcula dentro del hilo del listener (TSMGetInputSourceProperty),
    y en macOS 26 esa API exige la cola principal: dispatch_assert_queue mata
    el proceso con SIGTRAP. No falla siempre — depende de la caché de input
    sources de HIToolbox —, por eso la app moría "a veces" al recrear el
    listener (cambio de modo de hotkey, watchdog). El contexto es una tupla
    inmutable (tipo de teclado, bytes del layout): se puede reutilizar.
    """
    global _keycode_context
    with _pynput_darwin.keycode_context() as ctx:
        _keycode_context = ctx


class _Listener(keyboard.Listener):
    """Listener de pynput que no toca HIToolbox fuera del hilo principal y que
    reactiva el event tap si macOS lo desactiva."""

    def _run(self):
        if _keycode_context is None:
            raise RuntimeError("prime_keycode_context() no se llamó en el hilo principal")
        self._context = _keycode_context
        try:
            # Salta Listener._run (el que llama a keycode_context) y va directo
            # al bucle del event tap de la clase base.
            super(keyboard.Listener, self)._run()
        finally:
            self._context = None

    def _create_event_tap(self):
        self._tap = super()._create_event_tap()
        return self._tap

    def _handler(self, proxy, event_type, event, refcon):
        if event_type in (_TAP_DISABLED_BY_TIMEOUT, _TAP_DISABLED_BY_USER_INPUT):
            tap = getattr(self, "_tap", None)
            if tap is not None:
                CGEventTapEnable(tap, True)
                print(f"[hotkey] event tap desactivado por macOS ({event_type:#x}); reactivado", flush=True)
            return event
        return super()._handler(proxy, event_type, event, refcon)


def parse_key(name: str):
    """'alt_r' → Key.alt_r; un carácter literal → KeyCode."""
    try:
        return keyboard.Key[name]
    except KeyError:
        if len(name) == 1:
            return keyboard.KeyCode.from_char(name)
        raise ValueError(
            f"Tecla desconocida: {name!r}. Usa un nombre de pynput "
            "(alt_r, cmd_r, f13...) o un carácter."
        )


class HotkeyListener:
    """on_start devuelve False si no arrancó el dictado (app pausada o
    cargando): en modo toggle eso evita que el estado se desfase y la
    siguiente pulsación 'detenga' un dictado que nunca empezó."""

    def __init__(
        self,
        cfg: HotkeyConfig,
        on_start: Callable[[], bool | None],
        on_stop: Callable[[], None],
    ):
        self._key = parse_key(cfg.key)
        self._mode = cfg.mode
        self._on_start = on_start
        self._on_stop = on_stop
        self._active = False          # ¿hay dictado en curso?
        self._key_down = False        # filtra auto-repeat de teclas normales
        self._lock = threading.Lock()
        self._listener = _Listener(
            on_press=self._handle_press, on_release=self._handle_release
        )

    def _matches(self, key) -> bool:
        if key == self._key:
            return True
        # Con modificadores activos pynput puede entregar KeyCode con vk:
        return (
            hasattr(key, "vk")
            and hasattr(self._key, "vk")
            and key.vk is not None
            and key.vk == self._key.vk
        )

    def _safe(self, callback):
        """Una excepción del callback NO debe matar el hilo del listener:
        si muere, el hotkey deja de responder hasta reiniciar la app."""
        try:
            return callback()
        except Exception:
            import traceback

            traceback.print_exc()
            return False

    def _start(self) -> None:
        self._active = self._safe(self._on_start) is not False

    def _handle_press(self, key):
        if not self._matches(key):
            return
        with self._lock:
            if self._key_down:
                return  # auto-repeat mientras se mantiene presionada
            self._key_down = True
            if self._mode == "push_to_talk" or not self._active:
                self._start()
            else:  # toggle, segunda pulsación
                self._active = False
                self._safe(self._on_stop)

    def _handle_release(self, key):
        if not self._matches(key):
            return
        with self._lock:
            self._key_down = False
            if self._mode == "push_to_talk" and self._active:
                self._active = False
                self._safe(self._on_stop)

    def start(self) -> None:
        self._listener.start()

    def stop(self) -> None:
        self._listener.stop()

    def join(self) -> None:
        self._listener.join()

    # ---------- salud del listener (para el watchdog) ----------

    def is_alive(self) -> bool:
        """False si el hilo del listener murió: pynput cierra el tap y sale del
        _run cuando falta el permiso de Monitoreo de entrada, o si el event tap
        se cae en una sesión larga. Un listener muerto = el hotkey no responde."""
        lst = self._listener
        return bool(lst is not None and getattr(lst, "running", False) and lst.is_alive())

    def is_trusted(self) -> bool:
        """pynput fija IS_TRUSTED = AXIsProcessTrusted() al arrancar el _run.
        Si es False, el proceso no tiene permiso de Accesibilidad/Monitoreo de
        entrada y el listener no puede recibir eventos."""
        return bool(getattr(self._listener, "IS_TRUSTED", True))

    def restart(self) -> None:
        """Recrea el listener de pynput. Un Listener es un Thread y no se puede
        reiniciar una vez detenido: hay que instanciar uno nuevo."""
        try:
            self._listener.stop()
        except Exception:
            pass
        with self._lock:
            self._key_down = False
            self._active = False
        self._listener = _Listener(
            on_press=self._handle_press, on_release=self._handle_release
        )
        self._listener.start()
