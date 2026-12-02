"""Captura de audio con sounddevice: 16 kHz mono, buffer en RAM.

El stream se crea una sola vez y se arranca/detiene por dictado: crear un
InputStream cuesta ~100 ms en macOS, arrancar uno existente es casi inmediato.
El indicador naranja de micrófono solo aparece mientras el stream está activo.
"""

from __future__ import annotations

import threading
import time
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

from .config import AudioConfig


def dbfs(block: np.ndarray) -> float:
    """RMS del bloque en dBFS (0 = máximo, -inf = silencio)."""
    rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64))))
    if rms <= 1e-10:
        return -120.0
    return 20.0 * np.log10(rms)


def trim_silence(
    audio: np.ndarray,
    sample_rate: int,
    threshold_db: float = -42.0,
    padding_ms: int = 150,
    frame_ms: int = 30,
) -> np.ndarray:
    """Recorta silencio inicial/final por energía de frames.

    No es un VAD real (no distingue voz de ruido constante); suficiente para
    quitar el aire antes/después de hablar, que es lo que alucina a los STT.
    """
    frame_len = max(1, int(sample_rate * frame_ms / 1000))
    n_frames = len(audio) // frame_len
    if n_frames == 0:
        return audio

    frames = audio[: n_frames * frame_len].reshape(n_frames, frame_len)
    levels = np.array([dbfs(f) for f in frames])
    voiced = np.flatnonzero(levels > threshold_db)
    if len(voiced) == 0:
        return audio[:0]  # todo silencio

    pad = int(sample_rate * padding_ms / 1000)
    start = max(0, voiced[0] * frame_len - pad)
    end = min(len(audio), (voiced[-1] + 1) * frame_len + pad)
    return audio[start:end]


def normalize_rms(
    audio: np.ndarray, target_db: float = -26.0, max_gain_db: float = 20.0
) -> np.ndarray:
    """Sube el nivel a ~target_db RMS (solo amplifica, nunca atenúa).

    Los micrófonos de laptop entregan típicamente -35/-45 dBFS RMS; los STT
    rinden mejor cerca de -26 dBFS. Tope de ganancia para no amplificar ruido.
    """
    level = dbfs(audio)
    if level <= -100.0:
        return audio
    gain_db = min(target_db - level, max_gain_db)
    if gain_db <= 0:
        return audio
    return np.clip(audio * (10.0 ** (gain_db / 20.0)), -1.0, 1.0)


def load_wav(path: Path | str) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        assert wf.getsampwidth() == 2 and wf.getnchannels() == 1
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
        return pcm.astype(np.float32) / 32768.0, wf.getframerate()


def save_wav(path: Path | str, audio: np.ndarray, sample_rate: int) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


class Recorder:
    """Grabador push-to-talk. start()/stop() son seguros desde cualquier hilo."""

    def __init__(self, cfg: AudioConfig):
        self.cfg = cfg
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self._recording = False
        self._blocks: list[np.ndarray] = []
        self._max_samples = int(cfg.max_duration_s * cfg.sample_rate)
        self._n_samples = 0
        self.truncated = False
        self.last_level_db = -120.0  # para el medidor en vivo
        # Recuperación de stream muerto (cambio de dispositivo por Continuity,
        # err -50): si un dictado no captura nada, se marca para reconstruir.
        self._suspect = False
        self._rec_started_at = 0.0
        self._peak_db = -120.0

    def prepare(self) -> None:
        """Crea el stream (sin activar el micrófono). Llamar una vez al inicio.

        La primera vez que se arranque el stream, macOS pedirá permiso de
        Micrófono para la app anfitriona (Terminal/iTerm).
        """
        if self._stream is not None:
            return
        self._stream = sd.InputStream(
            samplerate=self.cfg.sample_rate,
            channels=self.cfg.channels,
            dtype="float32",
            device=self.cfg.device,
            blocksize=0,  # deja que PortAudio elija (latencia mínima)
            callback=self._callback,
        )

    def _callback(self, indata, frames, time_info, status):
        # No bloquear ni alocar de más aquí: corre en el hilo de audio.
        if status:
            pass  # over/underflows no son fatales para dictado
        if not self._recording:
            return
        if self._n_samples >= self._max_samples:
            self.truncated = True
            return
        block = indata[:, 0].copy()
        self._blocks.append(block)
        self._n_samples += len(block)
        self.last_level_db = dbfs(block)
        if self.last_level_db > self._peak_db:
            self._peak_db = self.last_level_db

    def _reset(self) -> None:
        """Descarta el stream y reinicia PortAudio: cura el err -50 que deja
        un stream muerto cuando cambia el dispositivo por defecto (p. ej. el
        micrófono de iPhone por Continuity entrando y saliendo)."""
        try:
            if self._stream is not None:
                self._stream.close()
        except Exception:
            pass
        self._stream = None
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass

    def start(self) -> None:
        with self._lock:
            if self._recording:
                return
            # Un dictado anterior no capturó nada (el dispositivo por defecto
            # cambió bajo el stream —p. ej. el mic del iPhone por Continuity—
            # dejándolo vivo pero mudo): reconstruye antes de arrancar para no
            # perder también este. Normalmente el watchdog ya lo hizo en reposo.
            if self._suspect:
                self._reset()
                self._suspect = False
            try:
                self.prepare()
                if not self._stream.active:
                    self._stream.start()
            except Exception:
                self._reset()
                self.prepare()
                self._stream.start()  # si falla de nuevo, propaga: no hay mic
            self._blocks = []
            self._n_samples = 0
            self._peak_db = -120.0
            self.truncated = False
            self._rec_started_at = time.monotonic()
            # Solo tras un start() exitoso: si no, un fallo dejaba _recording
            # en True y todos los dictados siguientes se ignoraban en silencio.
            self._recording = True

    def stop(self) -> np.ndarray:
        """Detiene y devuelve el audio crudo (float32, mono, sample_rate cfg).

        Devuelve el audio de inmediato y detiene el stream en background:
        stream.stop() bloquea ~100 ms y no aporta nada al camino crítico.
        """
        with self._lock:
            if not self._recording:
                return np.zeros(0, dtype=np.float32)
            self._recording = False
            # Se mantuvo la tecla un rato pero no llegó ni una muestra, o solo
            # ceros exactos (≤ -100 dBFS; una sala en silencio ronda -50): el
            # stream está muerto. Marca para reconstruir en el próximo start /
            # en el watchdog. El umbral de 0.5 s evita falsos por toques cortos.
            held_s = time.monotonic() - self._rec_started_at
            if held_s >= 0.5 and (self._n_samples == 0 or self._peak_db <= -100.0):
                self._suspect = True
            audio = (
                np.concatenate(self._blocks)
                if self._blocks
                else np.zeros(0, dtype=np.float32)
            )
            self._blocks = []
        threading.Thread(target=self._deferred_stop, daemon=True).start()
        return audio

    def _deferred_stop(self) -> None:
        with self._lock:
            # Si hubo un start() antes de que corriéramos, el stream debe seguir.
            if not self._recording and self._stream is not None:
                self._stream.stop()

    @property
    def needs_resync(self) -> bool:
        """Un dictado anterior no capturó nada: el stream necesita reconstruirse."""
        return self._suspect

    def resync(self) -> None:
        """Reconstruye el stream (terminate/initialize de PortAudio + nuevo
        InputStream) si quedó marcado como muerto. Seguro de llamar desde el
        watchdog mientras el sistema está en reposo; no hace nada si graba."""
        with self._lock:
            if self._recording or not self._suspect:
                return
            self._reset()
            self._suspect = False
            self.prepare()

    def close(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
