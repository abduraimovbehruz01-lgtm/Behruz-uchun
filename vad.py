"""Personajlar gapirayotgan joylarni topish — Silero VAD (ONNX, MIT litsenziya, LICENSE-silero-vad.txt).
Alohida jarayonda ishga tushadi, shunda onnxruntime (~60 MB) bot xotirasida doimiy qolmaydi:

    python vad.py ovoz_16k_mono.wav  →  stdout: {"hop": 0.032, "p": [0.01, 0.97, ...]}

p — har 32 ms bo'lakda gap bo'lish ehtimoli (0..1). Bo'laklarni gap oraliqlariga birlashtirish video.py da."""
import json
import os
import sys
import wave

import numpy as np

MODEL = os.environ.get("VAD_MODEL") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "silero_vad.onnx")
SR = 16000
CHUNK = 512   # 32 ms
CTX = 64      # model oldingi bo'lakning oxirgi 64 namunasini ham ko'radi (rasmiy OnnxWrapper kabi)


def read_wav(path):
    with wave.open(path) as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("16 kHz mono 16-bit WAV kerak")
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def probs(x):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    opts.log_severity_level = 3
    sess = ort.InferenceSession(MODEL, sess_options=opts, providers=["CPUExecutionProvider"])
    state = np.zeros((2, 1, 128), np.float32)
    ctx = np.zeros((1, CTX), np.float32)
    sr = np.array(SR, dtype=np.int64)
    n = len(x) // CHUNK
    out = np.zeros(n, np.float32)
    for i in range(n):
        inp = np.concatenate([ctx, x[None, i * CHUNK:(i + 1) * CHUNK]], axis=1)
        p, state = sess.run(None, {"input": inp, "state": state, "sr": sr})
        out[i] = p[0, 0]
        ctx = inp[:, -CTX:]
    return out


def main():
    p = probs(read_wav(sys.argv[1]))
    json.dump({"hop": CHUNK / SR, "p": [round(float(v), 3) for v in p]}, sys.stdout)


if __name__ == "__main__":
    main()
