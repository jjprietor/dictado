"""Icono de la barra de menú, dibujado en vivo.

El logo son tres barras (las mismas de scripts/make_icon.py). En reposo es una
imagen plantilla (`template`): macOS la pinta del color del texto de la barra,
así que funciona en claro, en oscuro y con la barra resaltada. Mientras graba,
las barras se vuelven rojas y siguen el nivel del micrófono — la única señal
que se ve aunque la píldora quede fuera de la vista (pantalla completa, otro
monitor).

Se usa `imageWithSize:flipped:drawingHandler:` en vez de un bitmap: el bloque se
ejecuta a la resolución de la pantalla donde se muestra, nítido en Retina y en
monitores 1x sin generar dos versiones.
"""

from __future__ import annotations

import math

from AppKit import NSBezierPath, NSColor, NSImage, NSMakeRect
from Foundation import NSMakeSize

W, H = 18.0, 16.0
BASE = (0.55, 1.0, 0.55)
BAR_W = 3.2
GAP = 2.4
RED = (1.0, 0.27, 0.23)


def _bars(heights, color, alpha=1.0) -> None:
    total = len(heights) * BAR_W + (len(heights) - 1) * GAP
    x = (W - total) / 2
    color.colorWithAlphaComponent_(alpha).set()
    for h in heights:
        bh = max(BAR_W, (H - 2) * h)
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x, (H - bh) / 2, BAR_W, bh), BAR_W / 2, BAR_W / 2
        ).fill()
        x += BAR_W + GAP


def render(kind: str, level: float = 0.0, t: float = 0.0, color=None) -> NSImage:
    """kind: idle | recording | processing | paused | loading.

    `color` solo lo usa scripts/render_ui.py para previsualizar una plantilla;
    la app lo deja en None.
    """
    template = kind != "recording"
    ink = color or NSColor.blackColor()

    def draw(_rect):
        if kind == "recording":
            # Cada barra con su propia fase: parece voz, no un vúmetro.
            lv = max(0.0, min(1.0, level))
            hs = [
                b * (0.4 + 0.6 * lv * (0.75 + 0.25 * math.sin(t * 11 + i * 2.1)))
                for i, b in enumerate(BASE)
            ]
            _bars(hs, NSColor.colorWithSRGBRed_green_blue_alpha_(*RED, 1.0))
        elif kind == "processing":
            hs = [0.35 + 0.55 * (0.5 + 0.5 * math.sin(t * 6 - i * 0.9)) for i in range(3)]
            _bars(hs, ink)
        elif kind == "loading":
            _bars(BASE, ink, 0.35 + 0.3 * (0.5 + 0.5 * math.sin(t * 3)))
        elif kind == "paused":
            _bars(BASE, ink, 0.35)
            ink.set()
            slash = NSBezierPath.bezierPath()
            slash.moveToPoint_((2.5, 1.5))
            slash.lineToPoint_((W - 2.5, H - 1.5))
            slash.setLineWidth_(1.6)
            slash.setLineCapStyle_(1)  # round
            slash.stroke()
        else:
            _bars(BASE, ink)
        return True

    img = NSImage.imageWithSize_flipped_drawingHandler_(NSMakeSize(W, H), False, draw)
    img.setTemplate_(template and color is None)
    return img
