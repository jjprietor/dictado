"""Widget flotante de dictado — la píldora que cuenta qué está pasando.

La restricción que manda sobre todo el diseño: el widget NO puede robar el
foco. El dictado termina con un Cmd+V sintético dirigido a la app que el
usuario tenía delante; si al aparecer la píldora esa app pierde el foco, el
texto se pega en el widget (o en ningún sitio). De ahí vienen tres decisiones
que no son negociables:

  - NSPanel con `NSWindowStyleMaskNonactivatingPanel`: se muestra sin activar
    la app dueña, así que el foco de teclado no se mueve.
  - `orderFrontRegardless()` en vez de `makeKeyAndOrderFront_`: mostrar sin
    pedir ser la ventana clave.
  - `ignoresMouseEvents = True`: la píldora es puramente informativa; los
    clics la atraviesan y llegan a lo que haya debajo.

Todo se dibuja en una sola vista (fondo, sombra, contenido) en vez de apoyarse
en NSVisualEffectView: el aspecto es idéntico sobre cualquier fondo de
pantalla, y la misma vista se puede renderizar fuera de pantalla para las
capturas de la documentación (scripts/render_ui.py).

Las animaciones no usan Core Animation: cada fotograma, el timer de la UI
llama a `update()` y los valores (opacidad, ancho, niveles) se acercan a su
objetivo con un suavizado exponencial. Es poco código, no tiene estados
intermedios que se queden colgados y sobrevive a cambios de fase a mitad de
una animación.

Todo lo de aquí corre en el hilo principal (Cocoa no admite otra cosa), salvo
`flash()`, que solo escribe atributos y puede llamarse desde el worker.
"""

from __future__ import annotations

import math
import time

import objc
from AppKit import (
    NSAttributedString,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSColor,
    NSEvent,
    NSFont,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSGradient,
    NSGraphicsContext,
    NSImage,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSShadow,
    NSView,
)
from Foundation import NSMakePoint, NSMakeSize, NSPointInRect
# Importar Quartz registra el tipo CGContextRef: sin esto, ctx.CGContext()
# devuelve un puntero opaco que las funciones CG no aceptan.
from Quartz import (
    CGContextBeginTransparencyLayer,
    CGContextEndTransparencyLayer,
    CGContextSetBlendMode,
    kCGBlendModeDestinationIn,
)

# ─────────────────────────── geometría ───────────────────────────
PILL_H = 38.0
CANVAS_W = 320.0          # la ventana es fija y transparente; la píldora se
CANVAS_H = 76.0           # dibuja centrada y cambia de ancho dentro de ella
BOTTOM_MARGIN = 64.0      # sobre el borde inferior del área visible

N_BARS = 26
BAR_W = 2.6
BAR_GAP = 2.2
WAVE_W = N_BARS * BAR_W + (N_BARS - 1) * BAR_GAP
FLOOR_DB = -55.0          # por debajo: silencio para la onda

# ─────────────────────────── tiempos ───────────────────────────
FADE_TAU = 0.07           # constante de tiempo del fundido (s)
WIDTH_TAU = 0.09          # y del cambio de ancho
XFADE_S = 0.16            # fundido cruzado del contenido entre fases
FLASH_S = {"done": 0.9, "silence": 1.6, "error": 2.4}

# Constantes de AppKit que pyobjc no exporta con nombre en todas las versiones.
STYLE_NONACTIVATING_PANEL = 1 << 7
LEVEL_STATUS = 25
BEHAVIOR_ALL_SPACES = 1 << 0
BEHAVIOR_STATIONARY = 1 << 4
BEHAVIOR_FULLSCREEN_AUX = 1 << 8

PROCESSING_LABELS = {
    "transcribing": "Transcribiendo",
    "cleaning": "Puliendo",
    "pasting": "Pegando",
}
FLASH_LABELS = {"done": "Pegado", "silence": "No se escuchó voz"}
FLASH_SYMBOLS = {
    "done": "checkmark.circle.fill",
    "silence": "mic.slash.fill",
    "error": "exclamationmark.triangle.fill",
}


def _rgb(r, g, b, a=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, a)


def _white(a):
    return NSColor.colorWithWhite_alpha_(1.0, a)


RED = (1.0, 0.27, 0.23)        # systemRed en oscuro
GREEN = (0.19, 0.82, 0.35)     # systemGreen
AMBER = (1.0, 0.72, 0.18)


def _ease_out_back(x: float) -> float:
    """0→1 con un pequeño rebote al final: el ✓ 'aterriza' en vez de aparecer."""
    x = max(0.0, min(1.0, x))
    c1, c3 = 1.4, 2.4
    return 1 + c3 * (x - 1) ** 3 + c1 * (x - 1) ** 2


def _approach(cur: float, target: float, dt: float, tau: float) -> float:
    """Suavizado exponencial independiente de los fps."""
    return target + (cur - target) * math.exp(-dt / tau) if tau > 0 else target


def _symbol(name: str, size: float, colors: list) -> NSImage | None:
    """SF Symbol coloreado. None si el sistema no lo tiene (se dibuja sin icono)."""
    try:
        from AppKit import NSImageSymbolConfiguration

        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
        if img is None:
            return None
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            size, NSFontWeightSemibold
        ).configurationByApplyingConfiguration_(
            NSImageSymbolConfiguration.configurationWithPaletteColors_(colors)
        )
        return img.imageWithSymbolConfiguration_(cfg)
    except Exception:
        return None


class PillView(NSView):
    """Dibuja la píldora completa. El estado lo fija DictationWidget."""

    def initWithFrame_(self, frame):
        self = objc.super(PillView, self).initWithFrame_(frame)
        if self is None:
            return None
        self.pill_w = 120.0
        self.phase = None           # fase actual (lo que se dibuja)
        self.prev_phase = None      # la anterior, mientras dura el fundido
        self.xfade = 1.0            # 0 → 1: progreso del fundido cruzado
        self.phase_t0 = time.monotonic()
        self.levels = [0.0] * N_BARS
        self.elapsed = 0.0
        self.message = ""
        self.t = 0.0
        self._symbols = {}
        return self

    def isFlipped(self):
        return False

    # ---------------- medidas ----------------

    @objc.python_method
    def _font(self, size=12.0, weight=NSFontWeightMedium):
        return NSFont.systemFontOfSize_weight_(size, weight)

    @objc.python_method
    def _text(self, s: str, alpha=0.92, size=12.0, mono=False):
        font = (
            NSFont.monospacedDigitSystemFontOfSize_weight_(size, NSFontWeightMedium)
            if mono
            else self._font(size)
        )
        return NSAttributedString.alloc().initWithString_attributes_(
            s, {"NSFont": font, "NSColor": _white(alpha)}
        )

    @objc.python_method
    def width_for(self, phase) -> float:
        """Ancho objetivo de la píldora en cada fase: se ajusta al contenido."""
        if phase == "recording":
            return 16 + 8 + 12 + WAVE_W + 12 + 30 + 14
        if phase in PROCESSING_LABELS:
            tw = self._text(PROCESSING_LABELS[phase]).size().width
            return 18 + 22 + 10 + tw + 20
        if phase in FLASH_SYMBOLS:
            label = self.message if phase == "error" else FLASH_LABELS[phase]
            tw = self._text(label).size().width
            return 16 + 18 + 9 + tw + 20
        return 120.0

    # ---------------- dibujo ----------------

    def drawRect_(self, rect):
        b = self.bounds()
        w, h = self.pill_w, PILL_H
        x0 = (b.size.width - w) / 2
        y0 = (b.size.height - h) / 2 + 6  # deja sitio a la sombra por debajo
        pill = NSMakeRect(x0, y0, w, h)
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(pill, h / 2, h / 2)

        # Sombra suave y amplia: separa la píldora de cualquier fondo.
        NSGraphicsContext.saveGraphicsState()
        shadow = NSShadow.alloc().init()
        shadow.setShadowColor_(NSColor.colorWithWhite_alpha_(0.0, 0.38))
        shadow.setShadowBlurRadius_(16.0)
        shadow.setShadowOffset_(NSMakeSize(0, -5))
        shadow.set()
        NSColor.colorWithWhite_alpha_(0.075, 0.94).set()
        path.fill()
        NSGraphicsContext.restoreGraphicsState()

        # Brillo superior casi imperceptible + filo de 1 px: da volumen sin
        # que se note el truco.
        NSGraphicsContext.saveGraphicsState()
        path.addClip()
        NSGradient.alloc().initWithStartingColor_endingColor_(
            _white(0.0), _white(0.06)
        ).drawInRect_angle_(NSMakeRect(x0, y0 + h * 0.35, w, h * 0.65), 90.0)
        NSGraphicsContext.restoreGraphicsState()
        inner = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x0 + 0.5, y0 + 0.5, w - 1, h - 1), (h - 1) / 2, (h - 1) / 2
        )
        inner.setLineWidth_(1.0)
        _white(0.10).set()
        inner.stroke()

        # Contenido, con fundido cruzado entre fases. Se recorta a la píldora
        # para que nada se salga mientras el ancho todavía está animando.
        NSGraphicsContext.saveGraphicsState()
        path.addClip()
        cx, cy = x0 + w / 2, y0 + h / 2
        if self.prev_phase is not None and self.xfade < 1.0:
            self._draw_phase(self.prev_phase, cx, cy, 1.0 - self.xfade)
        if self.phase is not None:
            self._draw_phase(self.phase, cx, cy, self.xfade)
        NSGraphicsContext.restoreGraphicsState()

    @objc.python_method
    def _draw_phase(self, phase, cx, cy, alpha):
        if alpha <= 0.01:
            return
        if phase == "recording":
            self._draw_recording(cx, cy, alpha)
        elif phase in PROCESSING_LABELS:
            self._draw_processing(phase, cx, cy, alpha)
        elif phase in FLASH_SYMBOLS:
            self._draw_flash(phase, cx, cy, alpha)

    @objc.python_method
    def _capsule(self, x, cy, bw, bh):
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(x, cy - bh / 2, bw, bh), bw / 2, bw / 2
        ).fill()

    @objc.python_method
    def _draw_recording(self, cx, cy, alpha):
        w = self.width_for("recording")
        left = cx - w / 2

        # Punto rojo que late (~0.8 Hz) con halo: "esto está grabando".
        pulse = 0.5 + 0.5 * math.sin(self.t * 2 * math.pi * 0.8)
        dot_x = left + 16 + 4
        halo_r = 4 + 3.5 * pulse
        _rgb(*RED, 0.22 * (1 - pulse) * alpha).set()
        NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(dot_x - halo_r, cy - halo_r, halo_r * 2, halo_r * 2)
        ).fill()
        _rgb(*RED, (0.85 + 0.15 * pulse) * alpha).set()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(dot_x - 4, cy - 4, 8, 8)).fill()

        # Onda: el pasado a la izquierda, el presente a la derecha. Una
        # envolvente tipo lente atenúa los extremos para que la onda "nazca"
        # y "muera" en vez de cortarse en seco.
        x = left + 16 + 8 + 12
        max_h = PILL_H - 14
        for i, lvl in enumerate(self.levels):
            env = math.sin(math.pi * (i + 0.5) / N_BARS) ** 0.7
            bh = max(BAR_W, BAR_W + (max_h - BAR_W) * lvl * (0.45 + 0.55 * env))
            _white((0.30 + 0.62 * env) * alpha).set()
            self._capsule(x, cy, BAR_W, bh)
            x += BAR_W + BAR_GAP

        # Cronómetro con dígitos tabulares (no "baila" al cambiar el número).
        secs = int(self.elapsed)
        t = self._text(f"{secs // 60}:{secs % 60:02d}", alpha=0.62 * alpha, size=11.5, mono=True)
        tw, th = t.size().width, t.size().height
        t.drawAtPoint_(NSMakePoint(cx + w / 2 - 14 - tw, cy - th / 2))

    @objc.python_method
    def _draw_processing(self, phase, cx, cy, alpha):
        label = PROCESSING_LABELS[phase]
        w = self.width_for(phase)
        left = cx - w / 2

        # Indicador: cinco barras que respiran en ola. No dependen de datos —
        # ya no entra audio—; solo dicen "sigo trabajando".
        x = left + 18
        n, bw, gap = 4, 2.6, 2.6
        for i in range(n):
            ph = 0.5 + 0.5 * math.sin(self.t * 5.0 - i * 0.8)
            bh = 5 + 11 * ph
            _white((0.55 + 0.4 * ph) * alpha).set()
            self._capsule(x, cy, bw, bh)
            x += bw + gap

        # Texto con un brillo que lo recorre (shimmer): el texto tenue de base
        # y, encima, una copia brillante enmascarada a una franja móvil. La
        # máscara es DestinationIn dentro de una capa de transparencia: deja
        # la copia solo donde la franja tiene alfa, sin tocar el fondo.
        dim = self._text(label, alpha=0.5 * alpha)
        tw, th = dim.size().width, dim.size().height
        tx = left + 18 + 22 + 10
        origin = NSMakePoint(tx, cy - th / 2)
        dim.drawAtPoint_(origin)

        period = 1.7
        p = (self.t % period) / period
        band = 42.0
        bx = tx - band + (tw + band * 2) * p
        ctx = NSGraphicsContext.currentContext()
        cg = ctx.CGContext()
        CGContextBeginTransparencyLayer(cg, None)
        self._text(label, alpha=0.98 * alpha).drawAtPoint_(origin)
        ctx.saveGraphicsState()
        CGContextSetBlendMode(cg, kCGBlendModeDestinationIn)
        NSColor.clearColor().set()
        NSBezierPath.fillRect_(NSMakeRect(tx - 2, cy - th, max(0.0, bx - tx + 2), th * 2))
        NSBezierPath.fillRect_(NSMakeRect(bx + band, cy - th, max(0.0, tx + tw + 2 - bx - band), th * 2))
        NSGradient.alloc().initWithColors_(
            [_white(0.0), _white(1.0), _white(0.0)]
        ).drawInRect_angle_(NSMakeRect(bx, cy - th, band, th * 2), 0.0)
        ctx.restoreGraphicsState()
        CGContextEndTransparencyLayer(cg)

    @objc.python_method
    def _draw_flash(self, phase, cx, cy, alpha):
        label = self.message if phase == "error" else FLASH_LABELS[phase]
        w = self.width_for(phase)
        left = cx - w / 2
        tint = {"done": GREEN, "silence": (0.62, 0.62, 0.66), "error": AMBER}[phase]

        img = self._symbols.get(phase)
        if img is None and phase not in self._symbols:
            colors = (
                [_white(1.0), _rgb(*tint)] if phase == "done" else [_rgb(*tint)]
            )
            img = self._symbols[phase] = _symbol(FLASH_SYMBOLS[phase], 15.0, colors)

        # El icono entra con un pequeño rebote; el texto, con fundido.
        age = time.monotonic() - self.phase_t0
        s = _ease_out_back(age / 0.32) if phase == "done" else 1.0
        size = 18.0 * s
        ix, iy = left + 16 + (18 - size) / 2, cy - size / 2
        if img is not None:
            img.drawInRect_fromRect_operation_fraction_(
                NSMakeRect(ix, iy, size, size), NSMakeRect(0, 0, 0, 0), 2, alpha
            )
        else:
            _rgb(*tint, alpha).set()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(ix, iy, size, size)).fill()

        t = self._text(label, alpha=0.92 * alpha)
        th = t.size().height
        t.drawAtPoint_(NSMakePoint(left + 16 + 18 + 9, cy - th / 2))


class DictationWidget:
    """Ciclo de vida de la píldora. `update()` solo desde el hilo principal."""

    def __init__(self) -> None:
        self._panel: NSPanel | None = None
        self._view: PillView | None = None
        self._alpha = 0.0
        self._last_tick = time.monotonic()
        self._targets = [0.0] * N_BARS   # niveles recibidos (onda desplazante)
        self._rec_t0 = 0.0
        self._last_state = "idle"
        self._flash_kind: str | None = None
        self._flash_msg = ""
        self._flash_until = 0.0
        self._ordered_in = False

    # ---------- construcción perezosa ----------

    def _build(self) -> None:
        if self._panel is not None:
            return
        rect = NSMakeRect(0, 0, CANVAS_W, CANVAS_H)
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, STYLE_NONACTIVATING_PANEL, NSBackingStoreBuffered, False
        )
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setLevel_(LEVEL_STATUS)
        panel.setCollectionBehavior_(
            BEHAVIOR_ALL_SPACES | BEHAVIOR_STATIONARY | BEHAVIOR_FULLSCREEN_AUX
        )
        panel.setIgnoresMouseEvents_(True)
        panel.setHasShadow_(False)  # la sombra la dibuja la vista
        panel.setHidesOnDeactivate_(False)
        panel.setMovableByWindowBackground_(False)
        panel.setAlphaValue_(0.0)

        view = PillView.alloc().initWithFrame_(rect)
        panel.setContentView_(view)
        self._panel, self._view = panel, view

    def _screen_frame(self):
        """Área visible de la pantalla donde está el puntero (no siempre la
        principal: con dos monitores, la píldora aparece donde estás mirando)."""
        mouse = NSEvent.mouseLocation()
        for screen in NSScreen.screens() or []:
            if NSPointInRect(mouse, screen.frame()):
                return screen.visibleFrame()
        main = NSScreen.mainScreen()
        return main.visibleFrame() if main is not None else None

    def _place(self, rise: float) -> None:
        vf = self._screen_frame()
        if vf is None:
            return
        x = vf.origin.x + (vf.size.width - CANVAS_W) / 2
        y = vf.origin.y + BOTTOM_MARGIN - (CANVAS_H - PILL_H) / 2 - rise
        self._panel.setFrameOrigin_(NSMakePoint(round(x), round(y)))

    # ---------- API pública ----------

    def flash(self, kind: str, message: str = "") -> None:
        """Mensaje breve al terminar: 'done' | 'silence' | 'error'.
        Seguro desde cualquier hilo (solo escribe atributos)."""
        self._flash_msg = message
        self._flash_until = time.monotonic() + FLASH_S.get(kind, 1.5)
        self._flash_kind = kind

    def push_level(self, db: float) -> None:
        """Añade una muestra de nivel a la onda (dBFS → 0..1)."""
        norm = 0.0 if db <= FLOOR_DB else min(1.0, (db - FLOOR_DB) / -FLOOR_DB)
        # Curva suave: la voz normal se queda en la parte baja del rango de dB
        # y sin esto la onda se veía plana.
        self._targets = self._targets[1:] + [norm**0.65]

    @property
    def visible(self) -> bool:
        return self._ordered_in

    def update(self, state: str, level_db: float | None = None) -> None:
        """Avanza un fotograma. Llamar desde el timer de la UI (~60 fps)."""
        now = time.monotonic()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now

        if state == "recording" and self._last_state != "recording":
            self._rec_t0 = now
            self._targets = [0.0] * N_BARS
            self._flash_kind = None  # un dictado nuevo pisa el aviso anterior
        self._last_state = state

        if state == "recording":
            phase = "recording"
            if level_db is not None:
                self.push_level(level_db)
        elif state in PROCESSING_LABELS:
            phase = state
        elif self._flash_kind is not None and now < self._flash_until:
            phase = self._flash_kind
        else:
            phase = None

        want_visible = phase is not None
        if not want_visible and not self._ordered_in:
            return  # oculta y sin nada que mostrar: coste cero
        self._build()
        v = self._view

        if want_visible and not self._ordered_in:
            # Aparece: empieza ya con su ancho final, sin animar desde 120.
            v.pill_w = v.width_for(phase)
            v.phase, v.prev_phase, v.xfade = phase, None, 1.0
            v.phase_t0 = now
            self._place(10.0)
            # orderFrontRegardless y NO makeKeyAndOrderFront_: mostrar sin robar
            # el foco de teclado a la app en la que el usuario está escribiendo.
            self._panel.orderFrontRegardless()
            self._ordered_in = True

        if phase is not None and phase != v.phase:
            v.prev_phase, v.phase = v.phase, phase
            v.xfade = 0.0
            v.phase_t0 = now
        if v.xfade < 1.0:
            v.xfade = min(1.0, v.xfade + dt / XFADE_S)

        if v.phase is not None:
            v.pill_w = _approach(v.pill_w, v.width_for(v.phase), dt, WIDTH_TAU)
        v.levels = [
            _approach(cur, tgt, dt, 0.045 if tgt > cur else 0.11)  # ataque rápido, caída lenta
            for cur, tgt in zip(v.levels, self._targets)
        ]
        v.elapsed = now - self._rec_t0
        v.message = self._flash_msg
        v.t = now

        self._alpha = _approach(self._alpha, 1.0 if want_visible else 0.0, dt, FADE_TAU)
        self._panel.setAlphaValue_(self._alpha)
        self._place(10.0 * (1.0 - self._alpha))  # sube 10 px al aparecer
        v.setNeedsDisplay_(True)

        if not want_visible and self._alpha < 0.02:
            self._panel.orderOut_(None)
            self._panel.setAlphaValue_(0.0)
            self._alpha = 0.0
            self._ordered_in = False
            v.phase = v.prev_phase = None
