"""Grabador de reuniones: online (mic + audio del sistema) y presencial (mic).

Diseño a prueba de crashes: el audio se escribe a disco en streaming (WAV por
canal) y cada segmento transcrito se agrega de inmediato a transcript.jsonl.
Si la app muere a la hora y media, todo hasta ese momento está en disco.

Estructura de salida (meetings/AAAAMMDD-HHMM/):
  mic.wav, system.wav      audio crudo por canal
  transcript.jsonl         segmentos {t0, t1, channel, text} incrementales
  transcript.md            transcript legible mezclado por timestamp
  acta.md                  acta generada por el LLM al detener
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import unicodedata
import urllib.request
import wave
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import sounddevice as sd

from . import vad as vad_mod
from .config import PROJECT_ROOT, Config
from .sysaudio import SystemAudioCapture
from .vocab import Vocabulary


# Prompt del paso "map" del acta larga: condensa un tramo sin interpretarlo.
# Deliberadamente conservador — lo que se pierda aquí no lo recupera la síntesis.
_MAP_PROMPT = """Eres un tomador de notas. Recibes un TRAMO del transcript de una
reunión (con hablantes y timestamps). Extrae, sin redactar ni interpretar:
- Temas tratados en el tramo, con 1-2 frases cada uno.
- Decisiones tomadas, textuales en lo esencial.
- Compromisos y tareas: quién se comprometió a qué, y fecha si se dijo.
- Datos concretos mencionados: cifras, nombres propios, productos, plazos.
Conserva los nombres y los timestamps de lo importante. NO inventes nada que no
esté dicho. NO resumas el tramo en una sola frase: prefiere una lista completa.
Devuelve SOLO las notas en Markdown."""


@dataclass
class Segment:
    t0: float
    t1: float
    channel: str  # "yo" | "ellos"
    audio: np.ndarray


class ChannelSegmenter:
    """Acumula audio y corta segmentos en pausas (o al llegar al máximo).

    Decide qué es voz con el VAD de Silero, no con un umbral de energía en
    dBFS. El umbral fijo tenía dos defectos que se pagaban caros: un canal
    flojo no lo cruzaba nunca (y se perdía entero), y cualquier ruido por
    encima sí lo cruzaba, generando segmentos de casi-silencio que el STT
    alucina — 18-31% de los segmentos de las reuniones medidas eran basura de
    <=3 palabras ("Yeah.", "Okay.", "Oh yeah.").

    El VAD es independiente del nivel, así que resuelve los dos a la vez.
    Fail-open: si Silero no está disponible vuelve al criterio de energía.
    """

    def __init__(self, channel: str, sample_rate: int, cfg):
        self.channel = channel
        self.sr = sample_rate
        self.max_samples = int(cfg.chunk_max_s * sample_rate)
        self.silence_samples = int(cfg.chunk_silence_s * sample_rate)
        self.min_voiced_samples = int(cfg.chunk_min_voiced_s * sample_rate)
        self.threshold_db = cfg.silence_threshold_db  # solo fallback sin VAD
        self.vad_threshold = getattr(cfg, "vad_threshold", 0.5)
        self._vad = vad_mod.StreamVad(sample_rate)
        self._buf: list[np.ndarray] = []
        self._n = 0
        self._trailing_silence = 0
        self._has_voice = False
        self._voiced = 0  # muestras con voz acumuladas en el segmento actual
        self._t_start = 0.0  # segundos desde el primer chunk del canal
        self._total = 0      # muestras consumidas del canal
        self.voiced_total = 0  # muestras con voz en todo el canal (para el aviso)
        # El canal del sistema arranca varios segundos después del mic (launch
        # del helper): offset ancla los timestamps al reloj común de la reunión.
        self.offset: float | None = None

    def feed(self, chunk: np.ndarray) -> list[Segment]:
        """Consume audio y devuelve los segmentos que se hayan cerrado.

        El VAD trabaja en ventanas de 512 muestras; las que sobran quedan
        pendientes dentro de StreamVad y se procesan con la llamada siguiente,
        así que no se pierde ni se duplica audio entre chunks.
        """
        from .audio import dbfs

        out: list[Segment] = []
        frames, probs = self._vad.frame_probs(chunk)
        for frame, p in zip(frames, probs):
            # p es NaN cuando el VAD no está disponible: ahí manda la energía.
            voiced = (p >= self.vad_threshold) if p == p else (dbfs(frame) > self.threshold_db)
            n = len(frame)
            self._buf.append(frame)
            self._n += n
            self._total += n
            if voiced:
                self._trailing_silence = 0
                self._has_voice = True
                self._voiced += n
                self.voiced_total += n
            else:
                self._trailing_silence += n

            pause = self._has_voice and self._trailing_silence >= self.silence_samples
            if pause or self._n >= self.max_samples:
                seg = self._flush()
                if seg is not None:
                    out.append(seg)
        return out

    def _flush(self) -> Segment | None:
        if not self._buf:
            return None
        audio = np.concatenate(self._buf)
        offset = self.offset or 0.0
        t0, t1 = offset + self._t_start, offset + self._total / self.sr
        self._buf, self._n = [], 0
        self._trailing_silence = 0
        self._has_voice = False
        voiced, self._voiced = self._voiced, 0
        self._t_start = self._total / self.sr
        # Exigir un mínimo de voz acumulada: un blip corto (tos, tecla, ruido)
        # genera segmentos que el STT alucina sobre casi-silencio.
        if voiced < self.min_voiced_samples:
            return None
        return Segment(t0, t1, self.channel, audio)

    def finish(self) -> list[Segment]:
        rest = self._vad.flush()  # cola < 512 muestras que el VAD no llegó a ver
        if len(rest):
            self._buf.append(rest)
            self._n += len(rest)
            self._total += len(rest)
        seg = self._flush()
        return [seg] if seg is not None else []


def _fmt_ts(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:d}:{s:02d}"


def _norm_words(text: str) -> list[str]:
    s = "".join(
        c for c in unicodedata.normalize("NFD", text.lower())
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"[^a-z0-9 ]", " ", s).split()


def merge_adjacent(
    segs: list[dict], max_gap_s: float = 1.5, max_span_s: float = 90.0
) -> list[dict]:
    """Une intervenciones seguidas del mismo canal separadas por una pausa corta.

    El VAD corta en cada respiración, así que una intervención larga llega
    partida en trozos y el transcript se lee como una ametralladora de líneas
    de dos palabras. Unirlas devuelve el turno de habla completo, que es como
    se lee una conversación — y le da al LLM del acta frases enteras en vez de
    fragmentos sueltos.

    No cruza canales ni pausas largas: ahí hay un cambio real de turno.
    """
    if not segs:
        return []
    out = [dict(segs[0])]
    for s in segs[1:]:
        prev = out[-1]
        gap = s["t0"] - prev["t1"]
        span = s["t1"] - prev["t0"]
        if s["channel"] == prev["channel"] and 0 <= gap <= max_gap_s and span <= max_span_s:
            prev["text"] = f"{prev['text'].rstrip()} {s['text'].lstrip()}"
            prev["t1"] = s["t1"]
            if s.get("db") is not None:
                prev["db"] = max(prev.get("db", s["db"]), s["db"])
        else:
            out.append(dict(s))
    return out


def _relative_level(seg: dict, medians: dict[str, float]) -> float:
    """Nivel del segmento respecto al nivel típico de SU canal, en dB.

    Comparar dBFS crudos entre canales no sirve: el mic es una captura
    acústica y el canal del sistema es digital, con ganancias sin relación.
    Pero dentro de un mismo canal, quien realmente habló suena al nivel
    habitual de ese canal y el eco suena bastante por debajo. Normalizar
    contra la mediana del propio canal hace comparables las dos medidas.
    """
    db = seg.get("db")
    if db is None:
        return 0.0
    return db - medians.get(seg["channel"], db)


def dedup_crosstalk(
    segs: list[dict], similarity: float = 0.6, min_words: int = 3
) -> tuple[list[dict], int]:
    """Colapsa las frases que quedaron duplicadas en los dos canales.

    Sin audífonos el micrófono capta lo que suena por los parlantes, y el tap
    del sistema capta la mezcla completa de la app de videollamada. La misma
    frase acaba transcrita dos veces y atribuida a los dos lados a la vez.
    Medido en reuniones reales: 13-16% de los segmentos.

    Cuál de las dos copias se cae NO se decide por canal. Se probó la regla
    "el canal del sistema siempre gana" y fallaba en los dos sentidos: dejaba
    "Desde my later, the principal pregunta is in base to what I have visto"
    y tiraba la versión correcta del mic, y descartaba copias del mic que
    traían más contenido que la del sistema.

    Se decide por evidencia, en este orden:
      1. Nivel relativo al propio canal: el hablante real suena al nivel
         habitual de su canal, el eco llega atenuado (necesita `db`, que
         escribe el grabador; los transcripts viejos no lo tienen).
      2. Si los niveles empatan (o no hay `db`), gana el texto con más
         contenido: perder palabras es peor que una atribución dudosa.

    Devuelve (segmentos_limpios, n_descartados).
    """
    ordered = sorted(segs, key=lambda s: s["t0"])
    if len({s["channel"] for s in ordered}) < 2:
        return ordered, 0

    medians: dict[str, float] = {}
    for ch in {s["channel"] for s in ordered}:
        lv = sorted(s["db"] for s in ordered if s["channel"] == ch and s.get("db") is not None)
        if lv:
            medians[ch] = lv[len(lv) // 2]

    by_channel: dict[str, list[dict]] = {}
    for s in ordered:
        by_channel.setdefault(s["channel"], []).append(s)

    dropped: set[int] = set()
    for a in ordered:
        if id(a) in dropped:
            continue
        wa = _norm_words(a["text"])
        if len(wa) < min_words:
            continue
        for ch, group in by_channel.items():
            if ch == a["channel"]:
                continue
            for b in group:
                if b["t0"] >= a["t1"]:
                    break  # ordenado por t0: a partir de aquí ya no solapan
                if id(b) in dropped:
                    continue
                overlap = min(a["t1"], b["t1"]) - max(a["t0"], b["t0"])
                shorter = min(a["t1"] - a["t0"], b["t1"] - b["t0"])
                # Exigir solape real, no un roce de bordes.
                if overlap <= 0 or shorter <= 0 or overlap / shorter < 0.5:
                    continue
                wb = _norm_words(b["text"])
                if len(wb) < min_words:
                    continue
                if SequenceMatcher(None, " ".join(wa), " ".join(wb)).ratio() < similarity:
                    continue
                la, lb = _relative_level(a, medians), _relative_level(b, medians)
                if abs(la - lb) >= 3.0:          # 3 dB: diferencia audible real
                    loser = a if la < lb else b
                else:                            # empate → gana el más completo
                    loser = a if len(wa) < len(wb) else b
                dropped.add(id(loser))
                if loser is a:
                    break
            if id(a) in dropped:
                break

    clean = [s for s in ordered if id(s) not in dropped]
    return clean, len(dropped)


class MeetingRecorder:
    """start(mode) → ... → stop() devuelve la carpeta de la reunión."""

    def __init__(self, cfg: Config, engine, vocab: Vocabulary, on_status=lambda m: None):
        self.cfg = cfg
        self.engine = engine
        self.vocab = vocab
        self.on_status = on_status
        self.active = False
        self.mode: str | None = None
        self.dir: Path | None = None
        self._stream: sd.InputStream | None = None
        self._sys: SystemAudioCapture | None = None
        self._mic_chunks: queue.Queue[np.ndarray] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._voiced_s: dict[str, float] = {}

    # ---------- ciclo de vida ----------

    def start(self, mode: str) -> Path:
        assert mode in ("online", "presencial")
        if self.active:
            raise RuntimeError("ya hay una reunión en curso")
        sr = self.cfg.audio.sample_rate
        self.mode = mode
        self.dir = PROJECT_ROOT / self.cfg.meeting.dir / datetime.now().strftime("%Y%m%d-%H%M")
        self.dir.mkdir(parents=True, exist_ok=True)

        self._mic_chunks = queue.Queue()
        self._stop_evt.clear()

        # Mic: stream propio e independiente del Recorder de dictado.
        # CoreAudio a veces devuelve err -50 con estado PortAudio viejo (p. ej.
        # si cambió el dispositivo por defecto): un reset y reintento lo cura.
        def open_mic():
            return sd.InputStream(
                samplerate=sr,
                channels=1,
                dtype="float32",
                blocksize=3200,  # 200 ms
                callback=lambda indata, *_: self._mic_chunks.put(indata[:, 0].copy()),
            )

        try:
            self._stream = open_mic()
        except Exception:
            sd._terminate()
            sd._initialize()
            self._stream = open_mic()
        self._stream.start()

        if mode == "online":
            self._sys = SystemAudioCapture(
                sr, on_warning=self.on_status, log_path=self.dir / "tap.log"
            )
            self._sys.start()

        self.active = True
        self._t0_wall = time.monotonic()
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()
        return self.dir

    def stop(self) -> Path:
        """Detiene la captura, espera la transcripción pendiente y genera el acta."""
        if not self.active:
            raise RuntimeError("no hay reunión en curso")
        self.active = False
        self._stop_evt.set()
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        if self._sys is not None:
            self._sys.stop()
        self._worker.join(timeout=600)  # transcribir la cola pendiente puede tardar
        out_dir = self.dir
        self.on_status("Generando acta…")
        try:
            self._write_outputs()
            self.on_status("Acta lista")
        except Exception as e:
            self.on_status(f"Acta falló: {e} (transcript guardado)")
        # Tras el acta (y la diarización, que lee los WAV): comprimir a FLAC.
        if self.cfg.meeting.compress_audio:
            self._compress_audio()
        return out_dir

    # ---------- worker ----------

    def _run(self) -> None:
        from .audio import dbfs, normalize_rms
        from .stt import ENGINE_LOCK

        sr = self.cfg.audio.sample_rate
        seg_mic = ChannelSegmenter("yo", sr, self.cfg.meeting)
        seg_sys = ChannelSegmenter("ellos", sr, self.cfg.meeting)
        wav_mic = self._open_wav(self.dir / "mic.wav", sr)
        wav_sys = self._open_wav(self.dir / "system.wav", sr) if self.mode == "online" else None
        jsonl = open(self.dir / "transcript.jsonl", "a")

        def handle(seg: Segment) -> None:
            # Nivel del audio CRUDO, antes de normalizar: es lo que permite
            # distinguir al hablante real del eco atenuado (ver dedup_crosstalk).
            raw_db = round(dbfs(seg.audio), 1)
            audio = normalize_rms(seg.audio)
            with ENGINE_LOCK:
                text = self.engine.transcribe(audio, sr)
            text = self.vocab.apply(text.strip())
            if not text:
                return
            # El language-ID de Parakeet a veces alucina otro alfabeto con
            # vocalizaciones cortas ("hola hola" → cirílico). Las reuniones
            # del usuario son es/en: descartar segmentos mayormente no latinos.
            letters = [c for c in text if c.isalpha()]
            if letters:
                latin = sum(c.isascii() or c in "áéíóúüñÁÉÍÓÚÜÑ" for c in letters)
                if latin / len(letters) < 0.5:
                    return
            jsonl.write(
                json.dumps(
                    {"t0": round(seg.t0, 2), "t1": round(seg.t1, 2),
                     "channel": seg.channel, "db": raw_db, "text": text},
                    ensure_ascii=False,
                )
                + "\n"
            )
            jsonl.flush()

        def drain(q: queue.Queue, segmenter, wav) -> None:
            while True:
                try:
                    chunk = q.get_nowait()
                except queue.Empty:
                    return
                if segmenter.offset is None:
                    # Primer chunk del canal: anclar al reloj de la reunión.
                    segmenter.offset = max(0.0, time.monotonic() - self._t0_wall - 0.2)
                if wav is not None:
                    wav.writeframes((np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes())
                for seg in segmenter.feed(chunk):
                    handle(seg)

        try:
            while not self._stop_evt.is_set():
                drain(self._mic_chunks, seg_mic, wav_mic)
                if self._sys is not None:
                    drain(self._sys.chunks, seg_sys, wav_sys)
                time.sleep(0.1)
            # Vaciar lo que quedó al detener.
            drain(self._mic_chunks, seg_mic, wav_mic)
            if self._sys is not None:
                drain(self._sys.chunks, seg_sys, wav_sys)
            for seg in seg_mic.finish() + seg_sys.finish():
                handle(seg)
        finally:
            # Voz realmente detectada por canal: es lo que decide si se avisa
            # de un canal muerto (ver _banner).
            self._voiced_s = {
                "yo": seg_mic.voiced_total / sr,
                "ellos": seg_sys.voiced_total / sr,
            }
            wav_mic.close()
            if wav_sys is not None:
                wav_sys.close()
            jsonl.close()

    @staticmethod
    def _open_wav(path: Path, sr: int):
        wf = wave.open(str(path), "wb")
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        return wf

    def _compress_audio(self) -> None:
        """WAV → FLAC (lossless, PCM_16) en streaming; borra el WAV al terminar.
        Fail-open: ante cualquier error deja el WAV intacto y no borra nada."""
        try:
            import soundfile as sf
        except Exception:
            return
        for name in ("mic.wav", "system.wav"):
            wav = self.dir / name
            if not wav.exists():
                continue
            flac = wav.with_suffix(".flac")
            try:
                with sf.SoundFile(str(wav)) as src:
                    with sf.SoundFile(
                        str(flac), "w", samplerate=src.samplerate,
                        channels=src.channels, format="FLAC", subtype="PCM_16",
                    ) as dst:
                        for block in src.blocks(blocksize=1 << 16, dtype="int16"):
                            dst.write(block)
                wav.unlink()
            except Exception as e:
                flac.unlink(missing_ok=True)  # no dejar un FLAC a medias
                self.on_status(f"No se pudo comprimir {name}: {e}")

    # ---------- salidas ----------

    def _load_segments(self) -> list[dict]:
        segs = []
        with open(self.dir / "transcript.jsonl") as f:
            for line in f:
                if line.strip():
                    segs.append(json.loads(line))
        segs.sort(key=lambda s: s["t0"])
        return segs

    def _diarize(self) -> dict[str, list[dict]]:
        """canal → [{speaker, start, end}] vía Senko. Fail-open: {} si no se puede.

        Solo se usa cuando detecta >1 hablante en el canal: con uno solo, la
        etiqueta de canal ("Yo"/"Ellos") es más informativa que "Hablante 1".
        En presencial se diariza el mic (todos hablan ahí); en online, el canal
        del sistema (los participantes remotos).
        """
        if not self.cfg.meeting.diarize:
            return {}
        try:
            from senko import Diarizer
        except ImportError:
            return {}
        targets = (
            [("yo", self.dir / "mic.wav")]
            if self.mode == "presencial"
            else [("ellos", self.dir / "system.wav")]
        )
        out: dict[str, list[dict]] = {}
        try:
            diarizer = Diarizer()
            for channel, path in targets:
                # Canal vacío o casi vacío (p. ej. tap sin permiso): no diarizar.
                if not path.exists() or path.stat().st_size < 32000:
                    continue
                result = diarizer.diarize(str(path))
                if result and result.get("merged_speakers_detected", 1) > 1:
                    out[channel] = result["merged_segments"]
        except Exception as e:
            self.on_status(f"Diarización falló: {e}")
            return {}
        return out

    @staticmethod
    def _speaker_label(seg: dict, channel_diar: list[dict] | None, mode: str) -> str:
        base = {"yo": "Yo", "ellos": "Ellos"}[seg["channel"]]
        if not channel_diar:
            return base
        best, best_overlap = None, 0.0
        for d in channel_diar:
            overlap = min(seg["t1"], d["end"]) - max(seg["t0"], d["start"])
            if overlap > best_overlap:
                best_overlap, best = overlap, d["speaker"]
        if best is None:
            return base
        n = int(best.rsplit("_", 1)[-1])
        return f"Hablante {n}" if mode == "presencial" else f"Ellos {n}"

    def _write_outputs(self) -> None:
        segs = self._load_segments()
        n_echo = 0
        if self.cfg.meeting.dedup_crosstalk:
            segs, n_echo = dedup_crosstalk(segs)
            if n_echo:
                self.on_status(f"Eco de parlantes: {n_echo} segmentos descartados")
        diar = self._diarize()
        # Unir turnos ANTES de etiquetar: la diarización se aplica por solape
        # temporal, así que necesita los tiempos definitivos.
        if self.cfg.meeting.merge_turns:
            segs = merge_adjacent(segs, self.cfg.meeting.merge_gap_s)
        lines = [
            f"**[{_fmt_ts(s['t0'])}] {self._speaker_label(s, diar.get(s['channel']), self.mode)}:** {s['text']}"
            for s in segs
        ]
        transcript = "\n\n".join(lines)

        banner = self._banner(segs, n_echo)
        (self.dir / "transcript.md").write_text(
            f"# Transcript — {self.dir.name} ({self.mode})\n\n{banner}{transcript}\n"
        )
        if not segs:
            return
        acta = self._generate_acta(transcript)
        if acta:
            (self.dir / "acta.md").write_text(banner + acta + "\n")

    def _banner(self, segs: list[dict], n_echo: int) -> str:
        """Avisos que el usuario debe leer ANTES del contenido.

        El detector anterior miraba el pico de amplitud del canal del sistema
        (`max_amp <= 1e-4`). Un único blip lo desactivaba: en una reunión real
        el tap murió al minuto 1 y entregó ceros exactos el 99.88% del tiempo,
        pero el pico de 0.208 de ese arranque hizo que NO se avisara nada. El
        usuario se quedó con 35 minutos de reunión a media conversación sin
        enterarse. Ahora se mide la voz detectada por el VAD, que no se deja
        engañar por un pico suelto.
        """
        notes = []
        if self.mode == "online":
            n_ellos = sum(1 for s in segs if s["channel"] == "ellos")
            voiced_s = self._voiced_s.get("ellos", 0.0)
            dead = self._sys is not None and self._sys.dead_tap
            # El orden importa: "nunca capturó nada" y "capturó y luego se
            # murió" son fallos distintos y se arreglan distinto. Meter `dead`
            # en la primera condición dejaba el segundo mensaje inalcanzable y
            # le decía al usuario que revisara un permiso que sí tenía.
            if n_ellos == 0 or voiced_s < 5.0:
                notes.append(
                    "⚠️ El canal del sistema (participantes remotos) no capturó "
                    f"audio útil ({voiced_s:.0f}s de voz detectada). Revisa el "
                    "permiso 'Grabación de audio del sistema' de DictadoTap. "
                    "Este registro refleja solo tu micrófono."
                )
            elif dead:
                notes.append(
                    "⚠️ El helper de audio del sistema dejó de entregar audio a "
                    "mitad de la reunión: faltan intervenciones del otro lado. "
                    f"Se transcribieron {voiced_s / 60:.0f} min de voz suya antes "
                    "del corte."
                )
        if n_echo:
            notes.append(
                f"ℹ️ Se descartaron {n_echo} segmentos del micrófono que repetían "
                "lo dicho por el otro canal (eco de los parlantes). Con audífonos "
                "esto no ocurre."
            )
        return "".join(f"> {n}\n\n" for n in notes)

    def _ollama(self, system: str, prompt: str, num_predict: int) -> str:
        m = self.cfg.meeting
        c = self.cfg.cleanup
        payload = {
            "model": c.model,
            "system": system,
            "prompt": prompt,
            "think": False,
            "stream": False,
            "keep_alive": -1,
            "options": {
                "temperature": 0,
                "num_predict": num_predict,
                "num_ctx": m.acta_num_ctx,
            },
        }
        req = urllib.request.Request(
            f"{c.ollama_url}/api/generate",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=m.acta_timeout_s) as resp:
            return json.loads(resp.read()).get("response", "").strip()

    @staticmethod
    def _split_transcript(transcript: str, max_chars: int) -> list[str]:
        """Parte por intervenciones completas, nunca a mitad de una frase."""
        chunks, cur, n = [], [], 0
        for block in transcript.split("\n\n"):
            if cur and n + len(block) > max_chars:
                chunks.append("\n\n".join(cur))
                cur, n = [], 0
            cur.append(block)
            n += len(block) + 2
        if cur:
            chunks.append("\n\n".join(cur))
        return chunks

    def _generate_acta(self, transcript: str) -> str:
        """Acta en un paso, o en dos si la reunión es larga.

        Una reunión de 90 min ronda los 60k caracteres. Metida entera en una
        sola llamada, el modelo redacta bien el final y se le desdibuja el
        principio. En dos pasos —notas por tramo y luego síntesis— cada tramo
        se lee con atención completa y la síntesis trabaja sobre material ya
        condensado.
        """
        m = self.cfg.meeting
        if len(transcript) <= m.acta_chunk_chars:
            return self._ollama(m.acta_prompt, transcript, num_predict=2500)

        chunks = self._split_transcript(transcript, m.acta_chunk_chars)
        notes = []
        for i, chunk in enumerate(chunks, 1):
            self.on_status(f"Acta: leyendo tramo {i}/{len(chunks)}…")
            note = self._ollama(m.acta_map_prompt or _MAP_PROMPT, chunk, num_predict=1500)
            if note:
                notes.append(f"### Tramo {i} de {len(chunks)}\n{note}")
        if not notes:
            return ""
        self.on_status("Acta: redactando síntesis final…")
        return self._ollama(m.acta_prompt, "\n\n".join(notes), num_predict=2500)
