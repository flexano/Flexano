"""Hilfsprozess für Hören und Sprechen auf diesem PC. hoeren.py startet ihn mit einem Python, in dem die Pakete schon liegen. Lädt nie etwas herunter.
Aufruf: hoeren_helfer.py whisper <Modellordner> | parakeet <Modellordner> <Paketordner> | stimme <Piper-Stimme oder leer> | wer <Modelldatei>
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


def wer(file):
    """Stimm-Fingerabdruck: 256 Zahlen, die bei derselben Person ähnlich sind (WeSpeaker ResNet34)."""
    import numpy as np
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.intra_op_num_threads = 2
    net = ort.InferenceSession(file, o, providers=["CPUExecutionProvider"])
    win, hop, nfft, nmel, sr = 400, 160, 512, 80, 16000

    def mel(f):
        return 1127.0 * np.log(1 + f / 700.0)
    pts, bins = np.linspace(mel(20.0), mel(sr / 2), nmel + 2), mel(np.arange(nfft // 2 + 1) * sr / nfft)
    fb = np.stack([np.maximum(0, np.minimum((bins - a) / (b - a), (c - bins) / (c - b))) for a, b, c in zip(pts, pts[1:], pts[2:])]).astype(np.float32)
    fenster = np.power(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(win) / (win - 1)), 0.85)

    def fbank(pcm):
        """Merkmale wie bei Kaldi: 80 Bänder, nur Stellen mit Sprache, Mittelwert abgezogen"""
        if len(pcm) < win:
            return None
        n = 1 + (len(pcm) - win) // hop
        fr = (pcm * 32768.0)[np.arange(win)[None, :] + hop * np.arange(n)[:, None]]
        fr = fr - fr.mean(axis=1, keepdims=True)
        fr = np.concatenate([fr[:, :1] - 0.97 * fr[:, :1], fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1) * fenster[None, :]
        feats = np.log(np.maximum((np.abs(np.fft.rfft(fr, nfft)) ** 2) @ fb.T, 1.1920929e-07))
        laut = np.log(np.maximum((fr ** 2).sum(axis=1), 1e-10))
        da = laut > laut.max() - 9.0
        if da.sum() > 50:
            feats = feats[da]
        return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)

    def kennung(req, pcm):
        f = fbank(pcm)
        if f is None or len(f) < 60:  # unter etwa 0,6 Sekunden Sprache: zu kurz
            return {"zahlen": None}
        e = net.run(None, {"feats": f[None]})[0][0]
        return {"zahlen": [round(float(x), 6) for x in e / (np.linalg.norm(e) + 1e-9)]}
    return {"wer": kennung}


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
    ops = {"whisper": whisper, "parakeet": parakeet, "stimme": stimme, "wer": wer}[sys.argv[1]](*sys.argv[2:])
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
