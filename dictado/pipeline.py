"""Pipeline de un dictado: audio crudo → texto pegado.

Orden: trim silencio → normalizar → STT → diccionario → limpieza LLM → pegar.
La limpieza es fail-open (cleanup.clean devuelve el crudo si falla) y el
diccionario ya corrió antes, así que el peor caso pega texto sin pulir, nunca
bloquea ni pierde el dictado.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from . import cleanup as cleanup_mod
from . import vad
from .audio import normalize_rms, trim_silence
from .config import Config
from .inject import paste_text
from .stt.base import SttEngine
from .vocab import Vocabulary


class Pipeline:
    """on_state recibe: 'transcribing' | 'cleaning' | 'pasting' | 'idle'.

    Tras process(), `last_outcome` dice cómo terminó — la píldora lo usa para
    el aviso final: 'pasted' | 'short' (toque accidental) | 'silence' (el VAD
    no oyó voz) | 'empty' (el STT no devolvió texto).
    """

    def __init__(
        self,
        cfg: Config,
        engine: SttEngine,
        vocab: Vocabulary,
        on_state: Callable[[str], None] = lambda s: None,
        debug: bool = False,
    ):
        self.cfg = cfg
        self.engine = engine
        self.vocab = vocab
        self.on_state = on_state
        self.debug = debug
        self.last_outcome = "empty"
        self.last_text = ""

    def process(self, audio: np.ndarray, t_release: float | None = None) -> str | None:
        """Procesa un dictado completo. Devuelve el texto pegado o None."""
        cfg = self.cfg
        sr = cfg.audio.sample_rate
        self.last_outcome = "short"
        try:
            if len(audio) / sr < cfg.audio.min_duration_s:
                return None
            if cfg.audio.trim_silence:
                audio = trim_silence(
                    audio, sr, cfg.audio.silence_threshold_db, cfg.audio.silence_padding_ms
                )
            if len(audio) == 0:
                self.last_outcome = "silence"
                return None
            audio = normalize_rms(audio)

            # Compuerta VAD: sin voz detectada no se llama al STT. Whisper
            # alucina sobre silencio y ruido ("Gracias.", "Música") y sus
            # propios umbrales no lo detectan, así que este es el único filtro
            # que lo corta. Fail-open: si Silero no está, deja pasar.
            if not vad.has_speech(audio, sr):
                if self.debug:
                    print("  [vad] sin voz — descartado", flush=True)
                self.last_outcome = "silence"
                return None

            self.on_state("transcribing")
            from .stt import ENGINE_LOCK

            with ENGINE_LOCK:
                text = self.engine.transcribe(audio, sr)
            if not text:
                self.last_outcome = "empty"
                return None
            if self.debug:
                print(f"  [stt crudo]   {text!r}", flush=True)
            text = self.vocab.apply(text)

            if cfg.cleanup.enabled:
                self.on_state("cleaning")
                text = self.vocab.apply(cleanup_mod.clean(text, cfg.cleanup))
                if self.debug:
                    print(f"  [post-LLM]    {text!r}", flush=True)

            self.on_state("pasting")
            paste_text(text, cfg.inject)
            self.last_outcome = "pasted"
            self.last_text = text
            if t_release is not None:
                total_ms = (time.perf_counter() - t_release) * 1000
                print(f"  ▶ pegado en {total_ms:.0f} ms: {text!r}", flush=True)
            return text
        finally:
            self.on_state("idle")
