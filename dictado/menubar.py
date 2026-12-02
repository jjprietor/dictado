"""App de barra de menú (rumps).

Arquitectura de hilos:
- Hilo principal: NSApplication (rumps). Toda actualización de UI pasa por un
  rumps.Timer (~60 fps) que lee el estado — nunca se toca Cocoa desde otros
  hilos. Los mensajes para el menú se publican con `_say()` y el timer los
  pinta.
- Hilo init: carga del modelo STT + warmup de Ollama (el icono respira).
- Hilo pynput: callbacks del hotkey; solo encolan trabajo.
- Hilo audio-ctl: arranca/para el micrófono, en orden.
- Hilo worker: corre el Pipeline dictado por dictado.
"""

from __future__ import annotations

import concurrent.futures
import queue
import subprocess
import threading
import time

import numpy as np
import rumps
from AppKit import NSImage, NSPasteboard

from . import __version__
from . import cleanup as cleanup_mod
from . import permissions, statusicon
from .audio import Recorder
from .config import LOG_PATH, PROJECT_ROOT, Config, save_state
from .hotkey import HotkeyListener, prime_keycode_context
from .meeting import MeetingRecorder
from .pipeline import Pipeline
from .stt import create_engine
from .vocab import Vocabulary

REPO_URL = "https://github.com/jjprietor/dictado"

# Nombre legible de cada tecla de pynput, para los textos del menú.
KEY_NAMES = {
    "alt_r": "⌥ derecho", "alt_l": "⌥ izquierdo", "alt": "⌥",
    "cmd_r": "⌘ derecho", "cmd_l": "⌘ izquierdo",
    "ctrl_r": "⌃ derecho", "ctrl_l": "⌃ izquierdo",
    "shift_r": "⇧ derecho", "fn": "fn",
}

HEADER = {
    "loading": "Cargando modelo de voz…",
    "error": "No se pudo iniciar",
    "idle": "Listo para dictar",
    "recording": "Escuchando…",
    "transcribing": "Transcribiendo…",
    "cleaning": "Puliendo con IA…",
    "pasting": "Pegando…",
}
ACTIVE = ("recording", "transcribing", "cleaning", "pasting")


def _symbol(name: str) -> NSImage | None:
    """SF Symbol como plantilla para un ítem de menú (macOS lo tiñe solo)."""
    try:
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, None)
        if img is not None:
            img.setTemplate_(True)
        return img
    except Exception:
        return None


def _decorate(item: rumps.MenuItem, symbol: str | None = None, subtitle: str | None = None) -> None:
    """Icono y subtítulo nativos. El subtítulo existe desde macOS 14.4: en
    versiones anteriores simplemente no se muestra."""
    mi = item._menuitem
    if symbol:
        img = _symbol(symbol)
        if img is not None:
            mi.setImage_(img)
    if subtitle is not None and mi.respondsToSelector_("setSubtitle:"):
        mi.setSubtitle_(subtitle)


def _level01(db: float) -> float:
    return 0.0 if db <= -55.0 else min(1.0, (db + 55.0) / 55.0) ** 0.65


class DictadoApp(rumps.App):
    def __init__(self, cfg: Config):
        super().__init__(
            "Dictado", title=None, quit_button=rumps.MenuItem("Salir de Dictado", key="q")
        )
        # Logo inicial (plantilla) hasta que el timer de la UI toma el control
        # del icono; sin él, rumps mostraría el nombre como texto un instante.
        icon_path = PROJECT_ROOT / "assets" / "menubar.png"
        if icon_path.exists():
            self.template = True
            self.icon = str(icon_path)
        self.cfg = cfg
        self._state = "loading"
        self._enabled = True
        self._jobs: queue.Queue[tuple[np.ndarray, float]] = queue.Queue()
        self._rec: Recorder | None = None
        self._listener: HotkeyListener | None = None
        self._pipeline: Pipeline | None = None
        self._vocab: Vocabulary | None = None
        self._meeting: MeetingRecorder | None = None
        self._last_text = ""
        self._msg = ""                 # aviso temporal en la cabecera del menú
        self._msg_until = 0.0
        self._perm_warning = ""
        self._ui_sig = None            # firma de lo último pintado en el menú
        self._icon_sig = None
        self._frame = 0
        # False = aún no se ha preguntado a Ollama; None = no responde.
        self._models: list[str] | None | bool = False
        self._models_shown: list[str] | None | bool = False
        self._models_fetching = False
        self._models_fetched_at = 0.0
        # Arrancar/parar el micrófono fuera del hilo del event tap: rec.start()
        # puede tardar cientos de ms (reconstruir PortAudio, HAL ocupado por un
        # cambio de dispositivo) y macOS desactiva el tap si el callback se
        # demora. Un solo worker conserva el orden start → stop.
        self._audio_ctl = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="audio-ctl")
        # Hilo principal: única cola desde la que HIToolbox deja leer el layout
        # de teclado en macOS 26 (ver hotkey.prime_keycode_context).
        prime_keycode_context()
        # La píldora flotante. Fail-open: si Cocoa no la deja construir (o
        # cambia una constante de AppKit), el dictado sigue funcionando sin ella.
        try:
            from .widget import DictationWidget

            self._widget: DictationWidget | None = DictationWidget()
        except Exception:
            import traceback

            traceback.print_exc()
            self._widget = None

        self._build_menu()
        self._refresh_models()
        rumps.Timer(self._refresh_ui, 1 / 60).start()
        rumps.Timer(self._watchdog, 5.0).start()
        threading.Thread(target=self._init_backend, daemon=True).start()
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------- menú ----------

    def _build_menu(self) -> None:
        cfg = self.cfg
        self.item_status = rumps.MenuItem(HEADER["loading"])
        _decorate(self.item_status, "waveform")

        self.item_copy = rumps.MenuItem("Copiar último dictado")
        _decorate(self.item_copy, "doc.on.doc", "Aún no has dictado nada")

        self.item_enabled = rumps.MenuItem("Dictado activado", callback=self._toggle_enabled)
        self.item_enabled.state = 1
        _decorate(self.item_enabled, "mic")

        # Pulido con IA: interruptor, modo e idioma de salida, y el modelo.
        self.item_cleanup = rumps.MenuItem("Activado", callback=self._toggle_cleanup)
        self.item_cleanup.state = 1 if cfg.cleanup.enabled else 0
        self.trans_items = {
            name: rumps.MenuItem(label, callback=self._pick_translation)
            for name, label in [
                ("clean", "Corregir, mantener idiomas"),
                ("translate_es", "Traducir todo a español"),
                ("translate_en", "Traducir todo a inglés"),
            ]
        }
        self.item_models = rumps.MenuItem("Modelo")
        _decorate(self.item_models, "cpu", cfg.cleanup.model)
        self.item_polish = rumps.MenuItem("Pulido con IA")
        _decorate(self.item_polish, "sparkles")
        for it in [self.item_cleanup, None, *self.trans_items.values(), None, self.item_models]:
            self.item_polish.add(it)

        self.meeting_items = [
            rumps.MenuItem("Iniciar reunión online", callback=self._meeting_start),
            rumps.MenuItem("Iniciar reunión presencial", callback=self._meeting_start),
            rumps.MenuItem("Detener y generar acta", callback=self._meeting_stop),
            None,
            rumps.MenuItem("Abrir carpeta de reuniones", callback=self._open_meetings),
        ]
        _decorate(self.meeting_items[0], "video", "Tu micrófono + el audio del Mac")
        _decorate(self.meeting_items[1], "person.2", "Solo el micrófono")
        _decorate(self.meeting_items[2], "stop.circle")
        _decorate(self.meeting_items[4], "folder")
        self.item_meeting = rumps.MenuItem("Reunión")
        _decorate(self.item_meeting, "person.wave.2")
        for it in self.meeting_items:
            self.item_meeting.add(it)

        key = KEY_NAMES.get(cfg.hotkey.key, cfg.hotkey.key)
        self.mode_items = {
            name: rumps.MenuItem(label, callback=self._pick_mode)
            for name, label in [
                ("push_to_talk", f"Mantener {key} mientras hablas"),
                ("toggle", f"Pulsar {key} para empezar y parar"),
            ]
        }
        self.item_mode = rumps.MenuItem("Atajo")
        _decorate(self.item_mode, "keyboard")
        for it in self.mode_items.values():
            self.item_mode.add(it)

        self.lang_items = {
            name: rumps.MenuItem(label, callback=self._pick_lang)
            for name, label in [("es", "Español"), ("en", "English"), ("auto", "Detectar automáticamente")]
        }
        self.item_lang = rumps.MenuItem("Idioma")
        _decorate(self.item_lang, "globe")
        for it in self.lang_items.values():
            self.item_lang.add(it)

        self.engine_items = {
            name: rumps.MenuItem(label, callback=self._pick_engine)
            for name, label in [
                ("whisper", "Whisper large-v3 turbo"),
                ("parakeet", "Parakeet TDT v3"),
            ]
        }
        _decorate(self.engine_items["whisper"], None, "Recomendado · cualquier idioma")
        _decorate(self.engine_items["parakeet"], None, "Más rápido · solo inglés")
        self.item_engine = rumps.MenuItem("Motor de voz")
        _decorate(self.item_engine, "waveform.badge.mic")
        for it in self.engine_items.values():
            self.item_engine.add(it)

        # Permisos: los dos del hotkey fallan en silencio (la app carga
        # perfecta y no pasa nada al pulsar la tecla), así que el menú dice
        # cuáles faltan y lleva directo al panel de Ajustes.
        self.perm_items = {
            key: rumps.MenuItem(label, callback=self._open_permission)
            for key, label in [
                ("input_monitoring", "Monitorización de entrada"),
                ("accessibility", "Accesibilidad"),
                ("microphone", "Micrófono"),
            ]
        }
        _decorate(self.perm_items["input_monitoring"], None, "Para oír el atajo de teclado")
        _decorate(self.perm_items["accessibility"], None, "Para pegar el texto")
        _decorate(self.perm_items["microphone"], None, "Abrir Ajustes")
        self.item_perms = rumps.MenuItem("Permisos")
        _decorate(self.item_perms, "lock.shield")
        for it in self.perm_items.values():
            self.item_perms.add(it)

        self.item_config = rumps.MenuItem("Abrir configuración…", callback=self._open_config)
        _decorate(self.item_config, "slider.horizontal.3")
        self.item_log = rumps.MenuItem("Ver registro…", callback=self._open_log)
        _decorate(self.item_log, "doc.text.magnifyingglass")
        self.item_about = rumps.MenuItem("Acerca de Dictado", callback=self._open_about)
        _decorate(self.item_about, "info.circle", f"Versión {__version__} · código abierto")

        self._sync_checkmarks()
        self.menu = [
            self.item_status,
            self.item_copy,
            None,
            self.item_enabled,
            self.item_polish,
            self.item_meeting,
            None,
            self.item_mode,
            self.item_lang,
            self.item_engine,
            self.item_perms,
            None,
            self.item_config,
            self.item_log,
            self.item_about,
            None,
        ]

    # ---------- init / worker ----------

    def _init_backend(self) -> None:
        try:
            self._vocab = Vocabulary.load(self.cfg.vocabulary.resolved_path())
            engine = create_engine(self.cfg.stt, self._vocab.boost_terms)
            engine.load()
            self._rec = Recorder(self.cfg.audio)
            self._rec.prepare()
            self._pipeline = Pipeline(self.cfg, engine, self._vocab, on_state=self._set_state)
            self._meeting = MeetingRecorder(
                self.cfg, engine, self._vocab, on_status=lambda m: self._say(m, sticky=True),
            )
            cleanup_mod.warmup(self.cfg.cleanup)
            self._listener = HotkeyListener(self.cfg.hotkey, self._on_hot_start, self._on_hot_stop)
            self._listener.start()
            self._state = "idle"
            print(f"listo: motor={self.cfg.stt.engine} hotkey={self.cfg.hotkey.key} "
                  f"modo={self.cfg.hotkey.mode} limpieza={self.cfg.cleanup.model}", flush=True)
            # Al fichero de estado: es la forma de saber qué permisos ve la app
            # en sí, que no son los del proceso desde el que se lanzó.
            self._write_status()
            # Si falta alguno, pedirlo activamente: dispara el diálogo del
            # sistema con el botón que abre Ajustes. Mucho mejor que arrancar
            # en silencio y que la tecla no haga nada.
            permissions.request_missing()
        except Exception as e:
            import traceback

            traceback.print_exc()
            self._state = "error"
            self._say(f"Error: {e}", sticky=True)

    def _worker(self) -> None:
        while True:
            audio, t_release = self._jobs.get()
            try:
                text = self._pipeline.process(audio, t_release)
                outcome = self._pipeline.last_outcome
                if outcome == "pasted" and text:
                    self._last_text = text
                    self._flash("done")
                elif outcome in ("silence", "empty"):
                    self._flash("silence")
            except Exception as e:
                import traceback

                traceback.print_exc()
                self._say(f"Error en dictado: {e}")
                self._flash("error", "Algo falló · ver registro")

    def _flash(self, kind: str, message: str = "") -> None:
        if self._widget is not None:
            self._widget.flash(kind, message)

    def _say(self, msg: str, sticky: bool = False, seconds: float = 10.0) -> None:
        """Mensaje para la cabecera del menú. Seguro desde cualquier hilo: solo
        escribe atributos, y el timer de la UI lo pinta."""
        self._msg = msg
        self._msg_until = float("inf") if sticky else time.monotonic() + seconds

    # ---------- hotkey (hilo pynput: solo encolar) ----------

    def _on_hot_start(self) -> bool:
        if not self._enabled or self._rec is None or self._state == "loading":
            return False
        self._state = "recording"
        self._audio_ctl.submit(self._rec_start)
        return True

    def _on_hot_stop(self) -> None:
        if self._rec is None:
            return
        t_release = time.perf_counter()
        self._audio_ctl.submit(self._rec_stop, t_release)

    def _rec_start(self) -> None:
        try:
            self._rec.start()
        except Exception as e:
            print(f"[mic] start falló: {e!r}", flush=True)
            self._say(f"Error de micrófono: {e}")
            self._flash("error", "Micrófono no disponible")
            self._state = "idle"

    def _rec_stop(self, t_release: float) -> None:
        try:
            audio = self._rec.stop()
        except Exception as e:
            print(f"[mic] stop falló: {e!r}", flush=True)
            self._say(f"Error de micrófono: {e}")
            self._state = "idle"
            return
        if len(audio) and self._enabled:
            self._jobs.put((audio, t_release))
        else:
            self._state = "idle"

    def _set_state(self, state: str) -> None:
        self._state = state

    # ---------- watchdog (hilo principal, cada 5 s) ----------

    def _watchdog(self, _timer) -> None:
        """Cura los dos fallos silenciosos de una sesión larga: el stream de
        micrófono muerto (cambio de dispositivo/err -50) y el listener de
        pynput caído (permiso revocado). Solo actúa en reposo para no pisar un
        dictado o una reunión en curso."""
        self._refresh_models()
        if self._state in ("loading", "error", *ACTIVE):
            return
        if self._meeting is not None and self._meeting.active:
            return
        # 1) Micrófono: si un dictado no capturó nada, reconstruye el stream ahora
        #    (en reposo) para que el próximo no se pierda por el +100 ms del rebuild.
        if self._rec is not None and self._rec.needs_resync:
            try:
                self._rec.resync()
                self._say("Micrófono reconectado")
            except Exception as e:
                self._say(f"Micrófono no recuperable: {e}", sticky=True)
        self._sync_permissions()
        # 2) Hotkey: si el listener murió, avisa si fue por falta de permiso
        #    (leído del listener difunto, fiable) y trata de recrearlo.
        if self._listener is not None and not self._listener.is_alive():
            print("[hotkey] listener caído; recreándolo", flush=True)
            if not self._listener.is_trusted():
                self._say("Falta permiso: Accesibilidad / Monitorización de entrada", sticky=True)
            try:
                self._listener.restart()
            except Exception as e:
                self._say(f"Atajo no recuperable: {e}", sticky=True)

    def _refresh_models(self) -> None:
        """Pide a Ollama la lista de modelos en segundo plano (cada 30 s) y, si
        cambió, rehace el submenú. La petición nunca bloquea el hilo principal."""
        if self._models != self._models_shown:
            self._apply_models(self._models)
        if self._models_fetching or time.monotonic() - self._models_fetched_at < 30:
            return
        self._models_fetching = True

        def fetch():
            try:
                self._models = cleanup_mod.list_models(self.cfg.cleanup)
            finally:
                self._models_fetched_at = time.monotonic()
                self._models_fetching = False

        threading.Thread(target=fetch, daemon=True).start()

    def _apply_models(self, models: list[str] | None) -> None:
        self._models_shown = models
        sub = self.item_models
        if len(sub):
            sub.clear()
        current = self.cfg.cleanup.model
        if models is None:
            off = rumps.MenuItem("Ollama no está corriendo")
            _decorate(off, None, "El dictado funciona igual, sin pulir")
            sub.add(off)
            return
        if not models:
            sub.add(rumps.MenuItem("No hay modelos instalados"))
        for name in models:
            it = rumps.MenuItem(name, callback=self._pick_model)
            it.state = 1 if name == current else 0
            sub.add(it)
        if current not in models:
            missing = rumps.MenuItem(f"{current} (no instalado)")
            _decorate(missing, None, f"ollama pull {current}")
            sub.add(None)
            sub.add(missing)
        sub.add(None)
        guide = rumps.MenuItem("¿Qué modelo elegir?", callback=self._open_models_guide)
        _decorate(guide, None, "Recomendaciones según tu RAM")
        sub.add(guide)

    # ---------- UI (hilo principal) ----------

    def _icon_kind(self) -> str:
        if self._state == "loading":
            return "loading"
        if not self._enabled:
            return "paused"
        if self._state == "recording":
            return "recording"
        if self._state in ACTIVE:
            return "processing"
        return "idle"

    def _refresh_ui(self, _timer) -> None:
        self._frame += 1
        level = self._rec.last_level_db if self._rec is not None else None
        if self._widget is not None:
            try:
                self._widget.update(self._state, level if self._state == "recording" else None)
            except Exception:
                import traceback

                traceback.print_exc()
                self._widget = None  # una píldora rota no debe tumbar la app
        self._refresh_status_icon(level)
        if self._frame % 6 == 0:  # el menú no necesita 60 fps
            self._refresh_menu()

    def _refresh_status_icon(self, level: float | None) -> None:
        nsapp = getattr(self, "_nsapp", None)
        item = getattr(nsapp, "nsstatusitem", None) if nsapp is not None else None
        if item is None:
            return
        kind = self._icon_kind()
        animated = kind in ("recording", "processing", "loading")
        if not animated and self._icon_sig == kind:
            return
        if animated and self._frame % 2:  # 30 fps bastan para un icono de 16 px
            return
        self._icon_sig = kind
        t = time.monotonic()
        img = statusicon.render(kind, level=_level01(level or -120.0), t=t)
        item.button().setImage_(img)
        meeting = self._meeting is not None and self._meeting.active
        badge = ("⏺" if meeting else "") + ("!" if self._state == "error" or self._perm_warning else "")
        if (item.button().title() or "") != badge:
            item.button().setTitle_(badge)

    def _refresh_menu(self) -> None:
        now = time.monotonic()
        if self._msg and now > self._msg_until:
            self._msg = ""
        key = KEY_NAMES.get(self.cfg.hotkey.key, self.cfg.hotkey.key)
        if not self._enabled and self._state not in ("loading", "error"):
            title, hint = "Dictado en pausa", "Reactívalo con «Dictado activado»"
        else:
            title = HEADER.get(self._state, HEADER["idle"])
            if self.cfg.hotkey.mode == "toggle":
                hint = f"Pulsa {key} para empezar y otra vez para terminar"
            else:
                hint = f"Mantén {key} mientras hablas"
            if self._state == "loading":
                hint = "La primera vez tarda unos segundos"
        if self._perm_warning:
            title, hint = self._perm_warning, "Abre el submenú Permisos"
        if self._msg:
            title = self._msg
        last = self._last_text
        sig = (title, hint, last, self._enabled)
        if sig == self._ui_sig:
            return
        self._ui_sig = sig
        self.item_status.title = title
        _decorate(self.item_status, None, hint)
        if last:
            preview = last if len(last) <= 48 else last[:47].rstrip() + "…"
            self.item_copy.set_callback(self._copy_last)
            _decorate(self.item_copy, None, f"«{preview}»")
        self.item_enabled.title = "Dictado activado" if self._enabled else "Dictado en pausa"
        self.item_enabled.state = 1 if self._enabled else 0
        _decorate(self.item_enabled, "mic" if self._enabled else "mic.slash")

    def _sync_checkmarks(self) -> None:
        for name, item in self.engine_items.items():
            item.state = 1 if name == self.cfg.stt.engine else 0
        for name, item in self.mode_items.items():
            item.state = 1 if name == self.cfg.hotkey.mode else 0
        for name, item in self.lang_items.items():
            item.state = 1 if name == self.cfg.stt.language else 0
        for name, item in self.trans_items.items():
            item.state = 1 if name == self.cfg.cleanup.mode else 0

    # ---------- callbacks de menú (hilo principal) ----------
    # Un raise dentro de un callback de Cocoa aborta el proceso entero, así que
    # los que hacen algo más que cambiar un flag capturan toda excepción.

    def _toggle_enabled(self, item) -> None:
        self._enabled = not self._enabled

    def _copy_last(self, _item) -> None:
        if not self._last_text:
            return
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        pb.setString_forType_(self._last_text, "public.utf8-plain-text")
        self._say("Copiado al portapapeles", seconds=3)

    def _toggle_cleanup(self, item) -> None:
        self.cfg.cleanup.enabled = not self.cfg.cleanup.enabled
        item.state = 1 if self.cfg.cleanup.enabled else 0
        save_state(cleanup_enabled=self.cfg.cleanup.enabled)
        if self.cfg.cleanup.enabled:
            cleanup_mod.warmup(self.cfg.cleanup)

    def _pick_model(self, item) -> None:
        try:
            target, old = item.title, self.cfg.cleanup.model
            if target == old:
                return
            self.cfg.cleanup.model = target
            save_state(cleanup_model=target)
            _decorate(self.item_models, None, target)
            cleanup_mod.unload(self.cfg.cleanup, old)  # no dejar dos modelos en RAM
            cleanup_mod.warmup(self.cfg.cleanup)
            self._apply_models(self._models)
            self._say(f"Pulido con {target}", seconds=4)
        except Exception as e:
            self._say(f"No pude cambiar el modelo: {e}")

    def _pick_engine(self, item) -> None:
        target = next(n for n, i in self.engine_items.items() if i is item)
        if target == self.cfg.stt.engine or self._state == "loading" or self._pipeline is None:
            return
        old_engine, old_name = self._pipeline.engine, self.cfg.stt.engine
        self.cfg.stt.engine = target
        self._sync_checkmarks()
        self._state = "loading"

        def switch():
            try:
                engine = create_engine(self.cfg.stt, self._vocab.boost_terms)
                engine.load()
                self._pipeline.engine = engine
                if self._meeting is not None:
                    self._meeting.engine = engine
                save_state(stt_engine=target)
                self._say(f"Motor: {target}", seconds=4)
            except Exception as e:
                self.cfg.stt.engine = old_name
                self._pipeline.engine = old_engine
                self._say(f"No se pudo cargar {target}: {e}")
            finally:
                self._state = "idle"

        threading.Thread(target=switch, daemon=True).start()

    def _pick_mode(self, item) -> None:
        target = next(n for n, i in self.mode_items.items() if i is item)
        if target == self.cfg.hotkey.mode:
            return
        self.cfg.hotkey.mode = target
        self._sync_checkmarks()
        save_state(hotkey_mode=target)
        try:
            if self._listener is not None:
                self._listener.stop()
                self._listener = HotkeyListener(self.cfg.hotkey, self._on_hot_start, self._on_hot_stop)
                self._listener.start()
            self._write_status()
        except Exception as e:
            self._say(f"No pude cambiar el modo: {e}")

    def _pick_translation(self, item) -> None:
        target = next(n for n, i in self.trans_items.items() if i is item)
        self.cfg.cleanup.mode = target
        # Traducir requiere el paso LLM: al elegir un modo de traducción con la
        # limpieza apagada, se enciende sola.
        if target != "clean" and not self.cfg.cleanup.enabled:
            self.cfg.cleanup.enabled = True
            self.item_cleanup.state = 1
            cleanup_mod.warmup(self.cfg.cleanup)
        self._sync_checkmarks()
        save_state(cleanup_mode=target, cleanup_enabled=self.cfg.cleanup.enabled)

    def _pick_lang(self, item) -> None:
        target = next(n for n, i in self.lang_items.items() if i is item)
        self.cfg.stt.language = target
        self._sync_checkmarks()
        save_state(stt_language=target)
        engine = self._pipeline.engine if self._pipeline else None
        if engine is not None and hasattr(engine, "language"):
            engine.language = None if target == "auto" else target

    def _open_config(self, _item) -> None:
        local = PROJECT_ROOT / "config.local.yaml"
        subprocess.run(["open", str(local if local.exists() else PROJECT_ROOT / "config.yaml")])

    def _open_log(self, _item) -> None:
        subprocess.run(["open", "-a", "Console", str(LOG_PATH)])

    def _open_about(self, _item) -> None:
        subprocess.run(["open", REPO_URL])

    def _open_models_guide(self, _item) -> None:
        subprocess.run(["open", f"{REPO_URL}/blob/main/docs/MODELOS.md"])

    def _open_permission(self, item) -> None:
        key = next(k for k, i in self.perm_items.items() if i is item)
        permissions.open_pane(key)

    def _write_status(self, state: dict | None = None) -> None:
        """Vuelca el estado a `.dictado-status` para diagnosticar desde fuera.

        Lanzada por LaunchServices, la app no hereda la redirección de stdout
        de launchd. Este fichero es la forma rápida de ver qué permisos tiene
        la app EN SÍ, que no son los del proceso que la lanzó.
        """
        try:
            (PROJECT_ROOT / ".dictado-status").write_text(
                f"permisos={state if state is not None else permissions.status()}\n"
                f"motor={self.cfg.stt.engine} idioma={self.cfg.stt.language}\n"
                f"hotkey={self.cfg.hotkey.key} modo={self.cfg.hotkey.mode}\n"
                f"estado={self._state}\n"
            )
        except Exception:
            pass

    def _sync_permissions(self) -> bool:
        """Marca en el menú qué permisos están concedidos y avisa si falta uno.

        El micrófono no se consulta: su API vive en AVFoundation, que no está
        instalado, y además ese sí falla de forma visible (error al grabar).
        Los otros dos son los que dejan la app muda sin decir nada.
        """
        state = permissions.status()
        if state != getattr(self, "_last_perm_state", None):
            self._last_perm_state = state
            self._write_status(state)
        for key, item in self.perm_items.items():
            ok = state.get(key)
            item.state = 1 if ok is True else 0
        missing = [k for k, v in state.items() if v is not True]
        if missing:
            names = ", ".join(permissions.LABELS[k].split(" (")[0] for k in missing)
            self._perm_warning = f"Falta permiso: {names}"
            self.item_perms.title = f"Permisos · falta {len(missing)}"
            _decorate(self.item_perms, "exclamationmark.triangle")
        elif self._perm_warning:
            self._perm_warning = ""
            self.item_perms.title = "Permisos"
            _decorate(self.item_perms, "lock.shield")
        return bool(missing)

    # ---------- reuniones ----------

    def _meeting_start(self, item) -> None:
        try:
            if self._meeting is None or self._state == "loading":
                return
            if self._meeting.active:
                self._say("Ya hay una reunión en curso")
                return
            mode = "online" if "online" in item.title else "presencial"
            out = self._meeting.start(mode)
            self._say(f"Reunión {mode} grabando · {out.name}", sticky=True)
        except Exception as e:
            self._say(f"No pude iniciar la reunión: {e}")

    def _meeting_stop(self, _item) -> None:
        try:
            if self._meeting is None or not self._meeting.active:
                self._say("No hay reunión en curso")
                return
            self._say("Transcribiendo lo pendiente…", sticky=True)
        except Exception as e:
            self._say(f"Error al detener: {e}")
            return

        def finish():
            try:
                out = self._meeting.stop()
                self._say("Acta lista", seconds=8)
                subprocess.run(["open", str(out)])
            except Exception as e:
                self._say(f"Error al cerrar la reunión: {e}")

        threading.Thread(target=finish, daemon=True).start()

    def _open_meetings(self, _item) -> None:
        try:
            d = PROJECT_ROOT / self.cfg.meeting.dir
            d.mkdir(exist_ok=True)
            subprocess.run(["open", str(d)])
        except Exception as e:
            self._say(f"No pude abrir la carpeta: {e}")
