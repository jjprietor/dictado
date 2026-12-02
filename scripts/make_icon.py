#!/usr/bin/env python
"""Genera el logo de dictado: AppIcon.icns + iconos de barra de menú.

Todo se dibuja con Core Graphics (pyobjc), sin dependencias de imagen ni
assets binarios en el repo: el logo es código, así que se puede versionar,
revisar en diff y regenerar en cualquier tamaño.

  .venv/bin/python scripts/make_icon.py

Sale en assets/:
  AppIcon.icns          icono de la app (Dock, Launchpad, Finder)
  menubar.png / @2x     plantilla de la barra de menú (macOS la invierte sola
                        según el tema; por eso es negro puro sobre alfa)
  preview-*.png         vistas grandes para revisar el diseño
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from AppKit import (
    NSBezierPath,
    NSBitmapImageRep,
    NSColor,
    NSDeviceRGBColorSpace,
    NSGraphicsContext,
    NSMakeRect,
)

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
PNG_TYPE = 4  # NSBitmapImageFileTypePNG

# La onda: barras simétricas, con el número ajustado al tamaño.
# A 16 px, cinco barras dejan tiras de ~1.1 px separadas por ~0.8 px y el icono
# se ve como una mancha gris; con tres, cada barra son 2.2 px y se lee.
BARS_LARGE = (0.36, 0.66, 1.00, 0.66, 0.36)
BARS_SMALL = (0.55, 1.00, 0.55)


def bars_for(logical: float) -> tuple[float, ...]:
    """El número de barras lo fija el tamaño LÓGICO, no el de píxeles.

    icon_32x32.png y icon_32x32@2x.png son el mismo icono a 32 pt: si se
    eligiera por píxeles, el de retina saldría con 5 barras y el otro con 3,
    y el icono cambiaría de dibujo al mover la ventana entre pantallas.
    """
    return BARS_SMALL if logical <= 32 else BARS_LARGE


def _render(size: int, draw, logical: float | None = None) -> bytes:
    """Dibuja a `size` píxeles; `logical` es el tamaño en puntos (default: size)."""
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    draw(float(size), float(logical if logical is not None else size))
    NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(PNG_TYPE, {}))


def _waveform(logical: float, cx: float, cy: float, span: float, color) -> None:
    """Dibuja la onda centrada en (cx, cy) ocupando `span` de ancho."""
    bars = bars_for(logical)
    n = len(bars)
    # Proporción barra:hueco de 4:3 — suficiente aire para que no se empasten
    # al reducir, sin que las barras se vuelvan hilos.
    unit = span / (n * 4 + (n - 1) * 3)
    bw, gap = unit * 4, unit * 3
    tallest = span * (0.62 if n > 3 else 0.95)
    color.set()
    x = cx - span / 2
    for h in bars:
        bh = max(tallest * h, bw)  # nunca más bajo que ancho: cápsula, no raya
        path = NSBezierPath.bezierPath()
        path.appendBezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x, cy - bh / 2, bw, bh), bw / 2, bw / 2
        )
        path.fill()
        x += bw + gap


def draw_app_icon(s: float, logical: float) -> None:
    """Squircle casi negro con la onda en blanco.

    Un icono de app no se adapta al tema —macOS no lo invierte—, así que el
    diseño tiene que funcionar sobre fondo claro y oscuro por sí solo. El
    contraste alto dentro de una forma cerrada lo consigue.
    """
    inset = s * 0.055
    radius = s * 0.2235  # proporción del squircle de macOS
    rect = NSMakeRect(inset, inset, s - inset * 2, s - inset * 2)
    body = NSBezierPath.bezierPath()
    body.appendBezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)

    # Degradado monocromo muy corto: da volumen sin introducir color.
    NSGraphicsContext.currentContext().saveGraphicsState()
    body.addClip()
    from AppKit import NSGradient

    NSGradient.alloc().initWithStartingColor_endingColor_(
        NSColor.colorWithCalibratedWhite_alpha_(0.20, 1.0),
        NSColor.colorWithCalibratedWhite_alpha_(0.04, 1.0),
    ).drawInRect_angle_(rect, 90.0)
    NSGraphicsContext.currentContext().restoreGraphicsState()

    _waveform(logical, s / 2, s / 2, s * 0.56, NSColor.whiteColor())


def draw_menubar(s: float, logical: float) -> None:
    """Plantilla de barra de menú: negro puro sobre alfa, sin fondo.

    macOS trata cualquier imagen marcada como `template` por su canal alfa y
    la recolorea según el tema y el estado del menú. Por eso NO lleva fondo ni
    blanco: cualquier píxel opaco se pintaría del color del sistema.
    """
    _waveform(logical, s / 2, s / 2, s * 0.86, NSColor.blackColor())


def main() -> int:
    ASSETS.mkdir(exist_ok=True)

    # --- icono de la app (.icns) ---
    iconset = ASSETS / "AppIcon.iconset"
    iconset.mkdir(exist_ok=True)
    for base in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = base * scale
            name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
            (iconset / name).write_bytes(_render(px, draw_app_icon, logical=base))
    icns = ASSETS / "AppIcon.icns"
    r = subprocess.run(
        ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        print(f"iconutil falló: {r.stderr}", file=sys.stderr)
        return 1

    # --- barra de menú ---
    # 18 pt lógicos en ambas densidades: mismo dibujo en retina y no-retina.
    (ASSETS / "menubar.png").write_bytes(_render(18, draw_menubar, logical=18))
    (ASSETS / "menubar@2x.png").write_bytes(_render(36, draw_menubar, logical=18))

    # --- vistas para revisar ---
    (ASSETS / "preview-app.png").write_bytes(_render(512, draw_app_icon))
    (ASSETS / "preview-menubar.png").write_bytes(_render(256, draw_menubar, logical=18))

    print(f"✓ {icns.relative_to(ROOT)} ({icns.stat().st_size//1024} KB)")
    for n in ("menubar.png", "menubar@2x.png", "preview-app.png"):
        print(f"✓ assets/{n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
