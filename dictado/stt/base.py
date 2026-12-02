from __future__ import annotations

from typing import Protocol

import numpy as np


class SttEngine(Protocol):
    """Contrato: load() una vez al inicio (descarga+carga+warmup), luego
    transcribe() tantas veces como se quiera sobre float32 mono."""

    name: str

    def load(self) -> None: ...

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str: ...
