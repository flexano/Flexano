"""Hilfsprozess: Spracherkennung mit faster-whisper auf diesem PC. Wird von hoeren.py mit einem Python gestartet, in dem das Paket schon liegt.
Lädt nie etwas herunter. Pro Zeile eine Anfrage {"id", "pcm": base64 (16 kHz, 16 Bit, mono), "lang", "hints"} → {"id", "ok", "text"}.
Nur Standardbibliothek und faster-whisper – keine Flexano-Module."""
import base64
import json
import os
import sys


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    out, sys.stdout = sys.stdout, sys.stderr
    import numpy as np
    from faster_whisper import WhisperModel
    model = WhisperModel(sys.argv[1], device="cpu", compute_type="int8", cpu_threads=max(2, min(4, (os.cpu_count() or 4) // 2)), local_files_only=True)
    print(json.dumps({"ready": True}), file=out, flush=True)
    for line in sys.stdin:
        req = {}
        try:
            req = json.loads(line)
            pcm = np.frombuffer(base64.b64decode(req["pcm"]), np.int16).astype(np.float32) / 32768.0
            text = ""
            if len(pcm) >= 3200:
                segs, _ = model.transcribe(pcm, language=req.get("lang") or "de", beam_size=1, temperature=0.0, hotwords=req.get("hints") or None,
                                           condition_on_previous_text=False, without_timestamps=True, max_new_tokens=128)  # Geräusche nicht endlos ausschreiben
                text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()
            ans = {"id": req.get("id"), "ok": True, "text": text}
        except Exception as e:
            ans = {"id": req.get("id"), "ok": False, "error": str(e)[:200]}
        print(json.dumps(ans), file=out, flush=True)


main()
