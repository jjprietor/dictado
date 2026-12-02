"""Detección de voz (VAD) con Silero — el filtro que hace usable a Whisper.

Por qué existe este módulo: Whisper alucina sobre silencio y ruido. Medido en
este equipo con large-v3-turbo: silencio digital puro → "Gracias.", ruido a
-50 dBFS → "Gracias.", un clip de aire → "Música". Y sus propios filtros no
sirven — `no_speech_prob` devuelve 0.000 incluso sobre ceros exactos, así que
no hay umbral interno que los corte.

Silero sí los corta: en los mismos clips detecta 0 tramos de voz, y acierta en
los que sí tienen habla. Cuesta ~145 ms por 45 s de audio (RTF 0.003).

Además es independiente del nivel, a diferencia del umbral de energía en dBFS
que reemplaza: un canal flojo ya no se pierde por no cruzar un umbral fijo.

FAIL-OPEN en todo el módulo: si Silero no está disponible, `has_speech` deja
pasar el audio (mejor transcribir de más que perder un dictado) y el segmentador
de reuniones vuelve solo al criterio de energía.
"""

from __future__ import annotations

import threading

import numpy as np

# Silero corre sobre ventanas de exactamente 512 muestras a 16 kHz.
FRAME = 512
SAMPLE_RATE = 16000

_load_lock = threading.Lock()
_available: bool | None = None  # None = aún no se intentó cargar


def _load_model():
    """Devuelve una instancia NUEVA del modelo, o None si no se puede.

    Nueva a propósito: el modelo es una LSTM con estado interno. Dos canales
    (mic y sistema) llamándolo intercalado se corromperían el estado mutuamente,
    así que cada stream necesita el suyo. Pesa ~2 MB: sale barato.
    """
    global _available
    with _load_lock:
        if _available is False:
            return None
        try:
            from silero_vad import load_silero_vad

            model = load_silero_vad()
            _available = True
            return model
        except Exception:
            _available = False
            return None


def is_available() -> bool:
    """True si Silero se puede cargar (lo intenta una vez y cachea)."""
    if _available is None:
        _load_model()
    return bool(_available)


class StreamVad:
    """VAD con estado para un canal en streaming.

    Se alimenta con audio en trozos arbitrarios y entrega una probabilidad de
    voz por cada ventana de 512 muestras completada. Las muestras sobrantes
    quedan pendientes para la siguiente llamada, así que no se pierde ni se
    duplica audio entre trozos.
    """

    def __init__(self, sample_rate: int = SAMPLE_RATE):
        if sample_rate != SAMPLE_RATE:
            raise ValueError(f"Silero espera {SAMPLE_RATE} Hz, llegó {sample_rate}")
        self._model = _load_model()
        self._pending = np.zeros(0, dtype=np.float32)

    @property
    def ok(self) -> bool:
        return self._model is not None

    def frame_probs(self, chunk: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(frames, probs) — frames de 512 muestras y su probabilidad de voz.

        Si el VAD no está disponible devuelve los frames con probabilidad NaN:
        quien llama decide el criterio de reemplazo (energía).
        """
        import torch

        if len(self._pending):
            chunk = np.concatenate([self._pending, chunk])
        n = len(chunk) // FRAME
        if n == 0:
            self._pending = chunk
            return np.zeros((0, FRAME), dtype=np.float32), np.zeros(0, dtype=np.float32)
        frames = chunk[: n * FRAME].reshape(n, FRAME).astype(np.float32)
        self._pending = chunk[n * FRAME :].copy()

        if self._model is None:
            return frames, np.full(n, np.nan, dtype=np.float32)

        # Secuencial y nunca en batch: el batch trataría cada fila como un
        # stream independiente y rompería la continuidad temporal de la LSTM.
        probs = np.empty(n, dtype=np.float32)
        with torch.no_grad():
            for i, f in enumerate(frames):
                probs[i] = float(self._model(torch.from_numpy(f), SAMPLE_RATE).item())
        return frames, probs

    def flush(self) -> np.ndarray:
        """Devuelve las muestras pendientes (cola < 512) y limpia el buffer."""
        rest, self._pending = self._pending, np.zeros(0, dtype=np.float32)
        return rest

    def reset(self) -> None:
        self._pending = np.zeros(0, dtype=np.float32)
        if self._model is not None:
            try:
                self._model.reset_states()
            except Exception:
                pass


def speech_seconds(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> float:
    """Segundos de voz detectada. 0.0 si no hay voz; -1.0 si el VAD no está."""
    model = _load_model()
    if model is None:
        return -1.0
    if len(audio) < FRAME:
        return 0.0
    try:
        import torch
        from silero_vad import get_speech_timestamps

        stamps = get_speech_timestamps(
            torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32)),
            model,
            sampling_rate=sample_rate,
            return_seconds=True,
        )
        return float(sum(s["end"] - s["start"] for s in stamps))
    except Exception:
        return -1.0


def has_speech(
    audio: np.ndarray, sample_rate: int = SAMPLE_RATE, min_speech_s: float = 0.15
) -> bool:
    """¿Vale la pena mandar esto al STT?

    Fail-open: si el VAD no está disponible devuelve True — perder un dictado
    es mucho peor que dejar pasar un poco de ruido.
    """
    secs = speech_seconds(audio, sample_rate)
    if secs < 0:
        return True
    return secs >= min_speech_s
