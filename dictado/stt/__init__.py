"""Motores STT intercambiables. Todos cargan una vez y quedan residentes."""

from __future__ import annotations

import threading

from ..config import SttConfig
from .base import SttEngine

# MLX no es thread-safe: dictado y transcripción de reunión comparten el motor
# serializando con este lock (los chunks de reunión duran ~1-2 s de GPU).
ENGINE_LOCK = threading.Lock()


def create_engine(cfg: SttConfig, boost_terms: list[str] | None = None) -> SttEngine:
    if cfg.engine == "parakeet":
        from .parakeet import ParakeetEngine

        return ParakeetEngine(cfg.models["parakeet"])
    if cfg.engine == "whisper":
        from .whisper_mlx import WhisperEngine

        language = None if cfg.language == "auto" else cfg.language
        return WhisperEngine(
            cfg.models["whisper"], language=language, boost_terms=boost_terms
        )
    if cfg.engine == "qwen_asr":
        raise NotImplementedError(
            "qwen_asr: instalar mlx-qwen3-asr y crear stt/qwen_asr.py (opcional)"
        )
    raise ValueError(f"Motor STT desconocido: {cfg.engine!r}")
