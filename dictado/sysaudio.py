"""Captura del audio del sistema vía el helper nativo bin/DictadoTap.app.

El helper (Swift, Core Audio process tap) se lanza vía LaunchServices
(`open -na`) — CRÍTICO: así es su propio proceso responsable ante TCC y el
permiso "Grabación de audio del sistema" se pide/aplica al bundle
<DICTADO_BUNDLE_ID>-tap, no a la terminal ni a Python. Como subproceso directo,
macOS deniega en silencio (entrega ceros, sin prompt) — medido en desarrollo.

El audio viaja por un FIFO: PCM int16 LE mono a la tasa pedida. Los logs del
helper van a `<log_path>` (flag --log).
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
import queue
from collections.abc import Callable
from pathlib import Path

import numpy as np

from .config import PROJECT_ROOT

APP_BUNDLE = PROJECT_ROOT / "bin" / "DictadoTap.app"
TAP_BINARY = APP_BUNDLE / "Contents" / "MacOS" / "dictado-tap"
CHUNK_SAMPLES = 3200  # 200 ms @ 16 kHz


class SystemAudioCapture:
    def __init__(
        self,
        sample_rate: int = 16000,
        on_warning: Callable[[str], None] = lambda m: None,
        log_path: Path | None = None,
    ):
        if not TAP_BINARY.exists():
            raise FileNotFoundError(f"Falta {APP_BUNDLE}. Compílalo con native/build.sh")
        self.sample_rate = sample_rate
        self.on_warning = on_warning
        self.log_path = log_path
        self.chunks: queue.Queue[np.ndarray] = queue.Queue()
        self._fifo = Path(f"/tmp/dictado-tap-{os.getpid()}.fifo")
        self._got_data = False
        self._stopping = False
        self.max_amp = 0.0  # pico absoluto visto; ~0 = tap sin permiso (ceros)
        # Un tap puede morir a mitad de reunión y seguir entregando ceros
        # exactos: pasó en una reunión real (murió al minuto 1, 35 min de ceros)
        # y no se avisó nada porque el pico del arranque valía 0.208. Se vigila
        # la racha de ceros, no el pico.
        self.dead_tap = False
        self._zero_run = 0        # muestras consecutivas exactamente en cero
        self.total_samples = 0
        self.zero_samples = 0

    def start(self) -> None:
        self._fifo.unlink(missing_ok=True)
        os.mkfifo(self._fifo)
        args = ["open", "-na", str(APP_BUNDLE), "--args",
                "--sample-rate", str(self.sample_rate), "--out", str(self._fifo)]
        if self.log_path:
            args += ["--log", str(self.log_path)]
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"open falló: {result.stderr.strip()}")
        threading.Thread(target=self._read_loop, daemon=True).start()
        threading.Thread(target=self._watchdog, daemon=True).start()

    def _read_loop(self) -> None:
        bytes_per_chunk = CHUNK_SAMPLES * 2
        try:
            # Abrir el FIFO bloquea hasta que el helper abra su lado de escritura.
            with open(self._fifo, "rb") as f:
                silent_samples = 0
                warned_silence = False
                while True:
                    data = f.read(bytes_per_chunk)
                    if not data:
                        if not self._stopping:
                            self.on_warning("El helper de audio del sistema terminó solo")
                        return
                    self._got_data = True
                    chunk = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                    self.chunks.put(chunk)
                    amp = float(np.max(np.abs(chunk)))
                    if amp > self.max_amp:
                        self.max_amp = amp

                    # Vigilancia de tap muerto: racha de ceros exactos. 60 s
                    # seguidos de silencio digital no es una pausa de la
                    # reunión, es el tap caído — y hay que decirlo AHORA, no
                    # al generar el acta.
                    n_zero = int(np.count_nonzero(chunk == 0.0))
                    self.total_samples += len(chunk)
                    self.zero_samples += n_zero
                    if n_zero == len(chunk):
                        self._zero_run += len(chunk)
                        if not self.dead_tap and self._zero_run >= self.sample_rate * 60:
                            self.dead_tap = True
                            self.on_warning(
                                "⚠️ El audio del sistema lleva 60 s en silencio "
                                "digital: el tap murió. Detén y reinicia la reunión "
                                "para recuperar el otro lado."
                            )
                    else:
                        self._zero_run = 0
                    # Permiso ausente = ceros sostenidos. Se cuenta el silencio
                    # acumulado (no continuo): un blip nonzero suelto no debe
                    # cancelar la detección si el resto son ceros.
                    if not warned_silence:
                        if amp == 0.0:
                            silent_samples += len(chunk)
                            if silent_samples >= self.sample_rate * 10:
                                warned_silence = True
                                self.on_warning(
                                    "Audio del sistema en silencio: revisa el permiso "
                                    "'Grabación de audio del sistema' de DictadoTap"
                                )
                        elif self.max_amp > 1e-4:
                            warned_silence = True  # llegó audio real: dejar de vigilar
        finally:
            self._fifo.unlink(missing_ok=True)

    def _watchdog(self) -> None:
        time.sleep(15)  # `open` + FIFO + arranque de CoreAudio pueden tomar ~5-8 s
        if not self._got_data and not self._stopping:
            hint = f" (ver {self.log_path})" if self.log_path else ""
            self.on_warning(f"El helper de audio del sistema no entregó datos{hint}")

    def stop(self) -> None:
        self._stopping = True
        subprocess.run(["pkill", "-f", "DictadoTap.app/Contents/MacOS/dictado-tap"],
                       capture_output=True)
