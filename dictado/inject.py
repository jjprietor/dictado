"""Inyección de texto: NSPasteboard + Cmd+V simulado + restauración segura.

Patrón (consenso de speak2/macparakeet):
  1. snapshot de TODOS los tipos del portapapeles
  2. escribir el texto, registrar changeCount
  3. Cmd+V sintético
  4. tras un delay, restaurar el snapshot SOLO si changeCount no cambió
     (si el usuario copió algo mientras tanto, no se lo pisamos)

Requiere permiso de Accesibilidad para la app anfitriona (pynput.Controller).
"""

from __future__ import annotations

import threading
import time

from AppKit import NSPasteboard, NSPasteboardItem
from pynput.keyboard import Controller, Key

from .config import InjectConfig

_keyboard = Controller()


def _snapshot(pb: NSPasteboard) -> list[list[tuple[str, bytes]]]:
    """Copia cada item del portapapeles con todos sus tipos."""
    items = []
    for item in pb.pasteboardItems() or []:
        entry = []
        for t in item.types() or []:
            data = item.dataForType_(t)
            if data is not None:
                entry.append((str(t), bytes(data)))
        if entry:
            items.append(entry)
    return items


def _restore(pb: NSPasteboard, snapshot: list[list[tuple[str, bytes]]]) -> None:
    from Foundation import NSData

    pb.clearContents()
    restored = []
    for entry in snapshot:
        item = NSPasteboardItem.alloc().init()
        for type_name, raw in entry:
            item.setData_forType_(NSData.dataWithBytes_length_(raw, len(raw)), type_name)
        restored.append(item)
    if restored:
        pb.writeObjects_(restored)


def paste_text(text: str, cfg: InjectConfig) -> None:
    """Pega `text` en la app con foco. No bloquea más allá del keystroke."""
    if not text:
        return
    pb = NSPasteboard.generalPasteboard()
    snapshot = _snapshot(pb) if cfg.restore_clipboard else []

    pb.clearContents()
    pb.setString_forType_(text, "public.utf8-plain-text")
    our_change_count = pb.changeCount()

    # Pequeña pausa: algunas apps leen el portapapeles justo al recibir Cmd+V
    # y necesitan que el write anterior esté asentado.
    time.sleep(0.03)
    with _keyboard.pressed(Key.cmd):
        _keyboard.press("v")
        _keyboard.release("v")

    if cfg.restore_clipboard and snapshot:
        def restore_later():
            time.sleep(cfg.restore_delay_s)
            if pb.changeCount() == our_change_count:
                _restore(pb, snapshot)
            # si cambió: el usuario copió algo después del pegado — no tocar

        threading.Thread(target=restore_later, daemon=True).start()
