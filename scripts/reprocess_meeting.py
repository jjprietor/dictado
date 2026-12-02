#!/usr/bin/env python
"""Re-transcribe una reunión ya grabada con el pipeline actual.

Sirve para dos cosas:
  1. Recuperar reuniones viejas cuyo transcript salió mal (el motor anterior
     traducía el español al inglés y el segmentador por energía metía basura).
  2. Validar cambios del pipeline contra audio real en vez de suposiciones.

NO DESTRUCTIVO: escribe `transcript.v2.*` y `acta.v2.md` junto a los originales
y nunca toca los archivos existentes.

  .venv/bin/python scripts/reprocess_meeting.py meetings/<fecha>
  .venv/bin/python scripts/reprocess_meeting.py meetings/... --no-acta
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dictado.audio import dbfs, normalize_rms  # noqa: E402
from dictado.config import load_config  # noqa: E402
from dictado.meeting import (  # noqa: E402
    ChannelSegmenter,
    MeetingRecorder,
    _fmt_ts,
    dedup_crosstalk,
    merge_adjacent,
)
from dictado.stt import create_engine  # noqa: E402
from dictado.vocab import Vocabulary  # noqa: E402

CHUNK = 3200  # 200 ms @ 16 kHz — mismo tamaño que en captura en vivo


def _find(d: Path, stem: str) -> Path | None:
    """El audio puede estar comprimido a FLAC tras generar el acta."""
    for ext in (".wav", ".flac"):
        p = d / f"{stem}{ext}"
        if p.exists() and p.stat().st_size > 1024:
            return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("meeting_dir", type=Path)
    ap.add_argument("--no-acta", action="store_true", help="solo transcript")
    ap.add_argument("--mode", choices=["online", "presencial"], default=None)
    args = ap.parse_args()

    d: Path = args.meeting_dir
    mic_p, sys_p = _find(d, "mic"), _find(d, "system")
    if mic_p is None:
        print(f"No encuentro mic.wav/.flac en {d}", file=sys.stderr)
        return 1
    mode = args.mode or ("online" if sys_p is not None else "presencial")

    cfg = load_config()
    sr = cfg.audio.sample_rate
    vocab = Vocabulary.load(Path(cfg.vocabulary.path))

    channels: list[tuple[str, Path, float]] = []
    mic, mic_sr = sf.read(str(mic_p), dtype="float32")
    assert mic_sr == sr, f"{mic_p} está a {mic_sr} Hz, no {sr}"
    dur_mic = len(mic) / sr
    channels.append(("yo", mic_p, 0.0))
    if sys_p is not None:
        info = sf.info(str(sys_p))
        # Los dos canales se cierran a la vez, así que la diferencia de
        # duración ES el retraso con que arrancó el tap del sistema.
        channels.append(("ellos", sys_p, max(0.0, dur_mic - info.duration)))

    print(f"Reunión {d.name} ({mode}) — {dur_mic/60:.1f} min")
    print(f"Motor: {cfg.stt.engine} · idioma: {cfg.stt.language}")
    engine = create_engine(cfg.stt, vocab.boost_terms)
    t = time.perf_counter()
    engine.load()
    print(f"Modelo cargado en {time.perf_counter()-t:.1f}s\n")

    records: list[dict] = []
    t_all = time.perf_counter()
    for channel, path, offset in channels:
        audio, _ = sf.read(str(path), dtype="float32")
        seg = ChannelSegmenter(channel, sr, cfg.meeting)
        seg.offset = offset
        n_seg = n_drop = 0
        t0 = time.perf_counter()
        pending = []
        for i in range(0, len(audio), CHUNK):
            pending.extend(seg.feed(audio[i : i + CHUNK]))
        pending.extend(seg.finish())
        for s in pending:
            raw_db = round(float(dbfs(s.audio)), 1)
            text = vocab.apply(engine.transcribe(normalize_rms(s.audio), sr).strip())
            if not text:
                n_drop += 1
                continue
            n_seg += 1
            records.append(
                {"t0": round(s.t0, 2), "t1": round(s.t1, 2),
                 "channel": channel, "db": raw_db, "text": text}
            )
            if n_seg % 25 == 0:
                print(f"  {channel}: {n_seg} segmentos…", flush=True)
        el = time.perf_counter() - t0
        print(
            f"  {channel}: {n_seg} segmentos, {n_drop} vacíos/alucinados, "
            f"{seg.voiced_total/sr/60:.1f} min de voz, {el:.0f}s (RTF {el/(len(audio)/sr):.3f})"
        )

    records.sort(key=lambda r: r["t0"])
    clean, n_echo = (
        dedup_crosstalk(records) if cfg.meeting.dedup_crosstalk else (records, 0)
    )
    print(f"\nEco entre canales: {n_echo} segmentos colapsados")
    if cfg.meeting.merge_turns:
        before = len(clean)
        clean = merge_adjacent(clean, cfg.meeting.merge_gap_s)
        print(f"Turnos unidos: {before} → {len(clean)} intervenciones")
    print(f"Total: {len(clean)} segmentos en {time.perf_counter()-t_all:.0f}s")

    (d / "transcript.v2.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in clean)
    )
    lines = [
        f"**[{_fmt_ts(r['t0'])}] {'Yo' if r['channel']=='yo' else 'Ellos'}:** {r['text']}"
        for r in clean
    ]
    transcript = "\n\n".join(lines)
    (d / "transcript.v2.md").write_text(
        f"# Transcript v2 — {d.name} ({mode})\n\n{transcript}\n"
    )
    print(f"→ {d/'transcript.v2.md'}")

    if not args.no_acta and clean:
        print("\nGenerando acta…")
        rec = MeetingRecorder.__new__(MeetingRecorder)
        rec.cfg, rec.dir, rec.mode = cfg, d, mode
        rec.on_status = lambda m: print(f"  {m}", flush=True)
        t = time.perf_counter()
        acta = rec._generate_acta(transcript)
        if acta:
            (d / "acta.v2.md").write_text(acta + "\n")
            print(f"→ {d/'acta.v2.md'} ({time.perf_counter()-t:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
