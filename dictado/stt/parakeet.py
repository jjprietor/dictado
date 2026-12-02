"""Parakeet-TDT v3 (multilingüe) vía parakeet-mlx.

model.transcribe() solo acepta rutas de archivo (shell-out a ffmpeg), así que
usamos la vía directa con numpy: get_logmel + model.generate. Cero I/O.
"""

from __future__ import annotations

import numpy as np


class ParakeetEngine:
    name = "parakeet"

    def __init__(self, model_id: str):
        self.model_id = model_id
        self._model = None

    def load(self) -> None:
        import mlx.core as mx
        from parakeet_mlx import from_pretrained

        self._model = from_pretrained(self.model_id, dtype=mx.bfloat16)
        expected_sr = self._model.preprocessor_config.sample_rate
        if expected_sr != 16000:
            raise RuntimeError(f"El modelo espera {expected_sr} Hz, no 16000")
        # Warmup: el primer generate paga compilación de kernels Metal.
        self.transcribe(np.zeros(8000, dtype=np.float32), 16000)

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        import mlx.core as mx
        from parakeet_mlx.audio import get_logmel

        if self._model is None:
            raise RuntimeError("Llama a load() primero")
        if sample_rate != 16000:
            raise ValueError(f"Se esperaba 16 kHz, llegó {sample_rate}")
        if len(audio) == 0:
            return ""
        mel = get_logmel(mx.array(audio), self._model.preprocessor_config)
        results = self._model.generate(mel)
        return results[0].text.strip() if results else ""
