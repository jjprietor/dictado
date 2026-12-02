#!/usr/bin/env python
"""Renderiza la píldora y el icono de la barra de menú a PNG, fuera de pantalla.

Sirve para revisar el diseño sin dictar y para las capturas del README:

  .venv/bin/python scripts/render_ui.py [carpeta]     # default: docs/img

Usa exactamente las mismas vistas que la app (dictado/widget.py y
dictado/statusicon.py), así que lo que sale aquí es lo que se ve en pantalla.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from AppKit import (  # noqa: E402
    NSApplication,
    NSBezierPath,
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSColor,
    NSGradient,
    NSGraphicsContext,
    NSMakeRect,
)

from dictado import statusicon  # noqa: E402
from dictado.widget import CANVAS_H, CANVAS_W, N_BARS, PillView  # noqa: E402

SCALE = 2
PNG = 4


def _bitmap(w, h):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, int(w * SCALE), int(h * SCALE), 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
    )
    rep.setSize_((w, h))
    return rep


def _backdrop(w, h, dark: bool):
    """Fondo tipo escritorio para ver la sombra y el contraste."""
    if dark:
        a, b = (0.16, 0.18, 0.24), (0.07, 0.08, 0.11)
    else:
        a, b = (0.86, 0.89, 0.95), (0.70, 0.76, 0.86)
    NSGradient.alloc().initWithStartingColor_endingColor_(
        NSColor.colorWithSRGBRed_green_blue_alpha_(*a, 1.0),
        NSColor.colorWithSRGBRed_green_blue_alpha_(*b, 1.0),
    ).drawInRect_angle_(NSMakeRect(0, 0, w, h), -90.0)


def render_pill(out: Path, phase: str, dark=True, **attrs) -> None:
    view = PillView.alloc().initWithFrame_(NSMakeRect(0, 0, CANVAS_W, CANVAS_H))
    view.phase = phase
    view.pill_w = view.width_for(phase)
    view.phase_t0 = time.monotonic() - 5  # animaciones de entrada ya terminadas
    for k, v in attrs.items():
        setattr(view, k, v)
    rep = _bitmap(CANVAS_W, CANVAS_H)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    _backdrop(CANVAS_W, CANVAS_H, dark)
    view.drawRect_(view.bounds())
    NSGraphicsContext.restoreGraphicsState()
    out.write_bytes(bytes(rep.representationUsingType_properties_(PNG, {})))


def render_status(out: Path, kind: str, dark: bool, **kw) -> None:
    """Icono de barra de menú sobre una franja del color de la barra."""
    # Una plantilla la pinta macOS del color del texto de la barra: aquí se
    # simula pasándole ese color directamente.
    ink = NSColor.colorWithWhite_alpha_(1.0 if dark else 0.0, 0.88)
    img = statusicon.render(kind, color=ink, **kw)
    w, h = 44.0, 24.0
    rep = _bitmap(w, h)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    NSColor.colorWithWhite_alpha_(0.16 if dark else 0.93, 1.0).set()
    NSBezierPath.fillRect_(NSMakeRect(0, 0, w, h))
    size = img.size()
    r = NSMakeRect((w - size.width) / 2, (h - size.height) / 2, size.width, size.height)
    img.drawInRect_fromRect_operation_fraction_(r, NSMakeRect(0, 0, 0, 0), 2, 1.0)
    NSGraphicsContext.restoreGraphicsState()
    out.write_bytes(bytes(rep.representationUsingType_properties_(PNG, {})))


def render_hero(out: Path, levels) -> None:
    """Las tres fases de un dictado, apiladas: la imagen de cabecera del README."""
    from AppKit import NSAffineTransform

    phases = [
        ("recording", {"levels": levels, "elapsed": 4.2, "t": 0.15}),
        ("transcribing", {"t": 0.5}),
        ("done", {}),
    ]
    step = 58.0
    w, h = CANVAS_W * 1.5, step * len(phases) + 36
    rep = _bitmap(w, h)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    _backdrop(w, h, True)
    for i, (phase, attrs) in enumerate(phases):
        view = PillView.alloc().initWithFrame_(NSMakeRect(0, 0, CANVAS_W, CANVAS_H))
        view.phase = phase
        view.pill_w = view.width_for(phase)
        view.phase_t0 = time.monotonic() - 5
        for k, v in attrs.items():
            setattr(view, k, v)
        NSGraphicsContext.saveGraphicsState()
        tr = NSAffineTransform.transform()
        tr.translateXBy_yBy_((w - CANVAS_W) / 2, h - 18 - step * (i + 1) - (CANVAS_H - step) / 2)
        tr.concat()
        view.drawRect_(view.bounds())
        NSGraphicsContext.restoreGraphicsState()
    NSGraphicsContext.restoreGraphicsState()
    out.write_bytes(bytes(rep.representationUsingType_properties_(PNG, {})))


def main() -> None:
    NSApplication.sharedApplication()
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "img"
    out.mkdir(parents=True, exist_ok=True)

    # Una frase hablada: sílabas con picos y valles, más fuerte hacia el final.
    levels = [
        max(0.0, min(1.0, 0.18 + 0.55 * abs(math.sin(i * 0.9)) * (0.5 + i / N_BARS * 0.6)))
        for i in range(N_BARS)
    ]
    for dark in (True, False):
        sfx = "dark" if dark else "light"
        render_pill(out / f"pill-recording-{sfx}.png", "recording", dark, levels=levels, elapsed=7.4, t=0.15)
        render_pill(out / f"pill-transcribing-{sfx}.png", "transcribing", dark, t=0.55)
        render_pill(out / f"pill-cleaning-{sfx}.png", "cleaning", dark, t=0.9)
        render_pill(out / f"pill-done-{sfx}.png", "done", dark)
        render_pill(out / f"pill-silence-{sfx}.png", "silence", dark)
        render_status(out / f"status-idle-{sfx}.png", "idle", dark)
        render_status(out / f"status-recording-{sfx}.png", "recording", dark, level=0.7, t=0.3)
        render_status(out / f"status-processing-{sfx}.png", "processing", dark, t=0.4)
        render_status(out / f"status-paused-{sfx}.png", "paused", dark)
    render_hero(out / "hero.png", levels)
    print(f"✓ {out}")


if __name__ == "__main__":
    main()
