"""Estado de los permisos de macOS que el dictado necesita para funcionar.

Existe porque los dos permisos que hacen falta para el hotkey fallan EN
SILENCIO: sin Monitorización de entrada, pynput no recibe ni un evento; sin
Accesibilidad, el Cmd+V sintético no llega. En ambos casos la app arranca
perfecta, el modelo carga, y al usuario le parece que "simplemente no
funciona". Preguntarle al sistema y decirlo en el menú convierte ese silencio
en una frase y un botón.

Se consulta por ctypes en vez de con bindings: `AXIsProcessTrusted` está en
ApplicationServices e `IOHIDCheckAccess` en IOKit, y pyobjc no trae la segunda.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import subprocess

# IOHIDRequestType
_LISTEN_EVENT = 1
# IOHIDAccessType
_GRANTED, _DENIED, _UNKNOWN = 0, 1, 2

# Paneles de Ajustes del sistema (macOS 13+).
PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}


def _framework(name: str, path: str):
    try:
        return ctypes.CDLL(path)
    except OSError:
        found = ctypes.util.find_library(name)
        return ctypes.CDLL(found) if found else None


def accessibility_ok() -> bool | None:
    """¿Puede la app enviar el Cmd+V? None si no se pudo consultar."""
    lib = _framework(
        "ApplicationServices",
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices",
    )
    if lib is None or not hasattr(lib, "AXIsProcessTrusted"):
        return None
    lib.AXIsProcessTrusted.restype = ctypes.c_bool
    return bool(lib.AXIsProcessTrusted())


def input_monitoring_ok() -> bool | None:
    """¿Puede la app oír el hotkey global? None si no se pudo consultar."""
    lib = _framework("IOKit", "/System/Library/Frameworks/IOKit.framework/IOKit")
    if lib is None or not hasattr(lib, "IOHIDCheckAccess"):
        return None
    lib.IOHIDCheckAccess.restype = ctypes.c_int
    lib.IOHIDCheckAccess.argtypes = [ctypes.c_int]
    value = lib.IOHIDCheckAccess(_LISTEN_EVENT)
    if value == _GRANTED:
        return True
    if value == _DENIED:
        return False
    return None  # _UNKNOWN: aún no se ha pedido


def request_input_monitoring() -> bool:
    """Pide Monitorización de entrada, mostrando el diálogo del sistema.

    Sin esto el usuario tiene que adivinar: la app arranca bien y la tecla no
    hace nada. `IOHIDRequestAccess` es lo que dispara el prompt de macOS con el
    botón que abre Ajustes en el panel correcto.
    """
    lib = _framework("IOKit", "/System/Library/Frameworks/IOKit.framework/IOKit")
    if lib is None or not hasattr(lib, "IOHIDRequestAccess"):
        return False
    lib.IOHIDRequestAccess.restype = ctypes.c_bool
    lib.IOHIDRequestAccess.argtypes = [ctypes.c_int]
    return bool(lib.IOHIDRequestAccess(_LISTEN_EVENT))


def request_accessibility() -> bool:
    """Pide Accesibilidad mostrando el diálogo del sistema."""
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )

        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
    except Exception:
        return False


def request_missing() -> list[str]:
    """Lanza los diálogos de los permisos que falten. Devuelve cuáles faltaban.

    macOS solo muestra cada diálogo una vez por identidad de app; si el usuario
    ya lo descartó, el prompt no reaparece y hay que ir a Ajustes a mano — por
    eso el menú "Permisos" lleva a los paneles directamente.
    """
    bad = missing()
    if "input_monitoring" in bad:
        request_input_monitoring()
    if "accessibility" in bad:
        request_accessibility()
    return bad


def status() -> dict[str, bool | None]:
    return {
        "accessibility": accessibility_ok(),
        "input_monitoring": input_monitoring_ok(),
    }


def missing() -> list[str]:
    """Permisos que están explícitamente denegados o sin conceder."""
    return [k for k, v in status().items() if v is not True]


def open_pane(which: str) -> None:
    url = PANES.get(which)
    if url:
        subprocess.run(["open", url], capture_output=True)


LABELS = {
    "accessibility": "Accesibilidad (pegar con Cmd+V)",
    "input_monitoring": "Monitorización de entrada (hotkey)",
    "microphone": "Micrófono",
}


def summary() -> str:
    """Una línea para la barra de menú."""
    bad = missing()
    if not bad:
        return "Permisos OK"
    return "⚠️ Falta: " + ", ".join(LABELS[k].split(" (")[0] for k in bad)
