"""Hilfsprozess für Hören und Sprechen auf diesem PC. hoeren.py startet ihn mit einem Python, in dem die Pakete schon liegen. Lädt nie etwas herunter.
Aufruf: hoeren_helfer.py whisper <Modellordner> | parakeet <Modellordner> <Paketordner> | stimme <Piper-Stimme oder leer>
Pro Zeile eine Anfrage {"id", "op", "pcm": base64 (16 kHz, 16 Bit, mono), …} → {"id", "ok", …}. Keine Flexano-Module."""
import base64
import io
import json
import os
import sys
import wave

THREADS = max(2, min(4, (os.cpu_count() or 4) // 2))


def whisper(folder):
    from faster_whisper import WhisperModel
    model = WhisperModel(folder, device="cpu", compute_type="int8", cpu_threads=THREADS, local_files_only=True)

    def hear(req, pcm):
        if len(pcm) < 3200:
            return {"text": ""}
        segs, _ = model.transcribe(pcm, language=req.get("lang") or "de", beam_size=1, temperature=0.0, hotwords=req.get("hints") or None,
                                   condition_on_previous_text=False, without_timestamps=True, max_new_tokens=128)  # Geräusche nicht endlos ausschreiben
        return {"text": " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()}
    return {"hear": hear}


def parakeet(folder, package):
    sys.path.insert(0, package)
    import onnx_asr
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.intra_op_num_threads = THREADS
    model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", folder, quantization="int8", sess_options=o, providers=["CPUExecutionProvider"])
    return {"hear": lambda req, pcm: {"text": str(model.recognize(pcm, sample_rate=16000)).strip() if len(pcm) >= 3200 else ""}}


def stimme(voice=""):
    import numpy as np
    from faster_whisper.vad import get_vad_model
    vad = get_vad_model()

    def is_voice(req, pcm):
        """Wie viele Sekunden davon sind wirklich eine Stimme (kein Ton, Klopfen, Rauschen)?"""
        pcm = np.pad(pcm, (0, -len(pcm) % 512))
        p = np.asarray(vad(pcm)).reshape(-1) if len(pcm) else np.zeros(1)
        return {"secs": round(float((p >= 0.5).sum()) * 0.032, 2), "top": round(float(p.max()), 2)}
    ops = {"voice": is_voice}
    if voice:
        from piper import PiperVoice
        speaker = PiperVoice.load(voice)

        def say(req, pcm):
            b = io.BytesIO()
            with wave.open(b, "wb") as w:
                speaker.synthesize_wav(req["text"], w)
            return {"wav": base64.b64encode(b.getvalue()).decode()}
        ops["say"] = say
    return ops


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    out, sys.stdout = sys.stdout, sys.stderr
    import numpy as np
    ops = {"whisper": whisper, "parakeet": parakeet, "stimme": stimme}[sys.argv[1]](*sys.argv[2:])
    print(json.dumps({"ready": True}), file=out, flush=True)
    for line in sys.stdin:
        req = {}
        try:
            req = json.loads(line)
            pcm = np.frombuffer(base64.b64decode(req.get("pcm") or ""), np.int16).astype(np.float32) / 32768.0
            ans = {"id": req.get("id"), "ok": True, **ops[req.get("op") or "hear"](req, pcm)}
        except Exception as e:
            ans = {"id": req.get("id"), "ok": False, "error": str(e)[:200]}
        print(json.dumps(ans), file=out, flush=True)


main()
