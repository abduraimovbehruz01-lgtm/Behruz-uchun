"""Oddiy video uchun: kinodan faqat o'zbekcha dublaj ovozini qoldirish (egasi, 2026-12-28: «orqa fondagi inglizcha
dublaj eshitilmasin»).

O'zbekcha dublajda kinoning asl (inglizcha yoki ruscha) gapi past ovozda ostida qoladi: dublajdan yarim soniya oldin
boshlanadi va gap orasida eshitilib turadi. Ikki usul:
1) subtract — kino faylida boshqa tildagi yo'lak ham bo'lsa («3 tilda»): o'sha yo'lak vaqt va balandlik bo'yicha
   moslanib, o'zbekcha yo'lakdan ayiriladi. Asl gap ham, kinoning orqa foni ham dublaj ostida ham yo'qoladi;
2) dub_spans — faqat bitta yo'lak bo'lsa: dublaj baland, asl gap undan ancha past — faqat baland gap ochiq qoladi.

Alohida jarayon: python toza.py '<json>' (xotirasi botda qolmaydi); javobi — bitta JSON qator."""
import json
import os
import sys
import wave

import numpy as np

SR = 22050                      # gap uchun yetadi: videoda ovoz baribir 8 kHz gacha qoldiriladi
N, H = 1024, 256
WIN = np.hanning(N + 1)[:N].astype(np.float32)


def read(path):
    with wave.open(path, "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        return (x.reshape(-1, w.getnchannels()).mean(1) if w.getnchannels() > 1 else x), w.getframerate()


def write(path, x, sr):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.round(np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def avg(a, r):
    """0-o'q bo'yicha ±r o'rtacha."""
    p = np.concatenate([np.repeat(a[:1], r + 1, 0), a, np.repeat(a[-1:], r, 0)])
    c = np.cumsum(p, axis=0, dtype=np.complex128 if np.iscomplexobj(a) else np.float64)
    return ((c[2 * r + 1:] - c[:-2 * r - 1]) / (2 * r + 1)).astype(a.dtype)


def peak(a, r):
    p = np.pad(a, (r, r), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(p, 2 * r + 1).max(-1)


# ---------------------------------------------------------------- 1) boshqa tildagi yo'lakni ayirish

def stft(x):
    y = np.concatenate([np.zeros(N, np.float32), x, np.zeros(N + H, np.float32)])
    return np.fft.rfft(np.lib.stride_tricks.sliding_window_view(y, N)[::H] * WIN, axis=1).astype(np.complex64)


def istft(X, n):
    F = np.fft.irfft(X, N, axis=1).astype(np.float32) * WIN
    y, s = np.zeros(H * (len(F) - 1) + N, np.float32), np.zeros(H * (len(F) - 1) + N, np.float32)
    for i in range(len(F)):
        y[i * H:i * H + N] += F[i]
        s[i * H:i * H + N] += WIN * WIN
    return (y / np.maximum(s, 1e-3))[N:N + n]


def lag(d, e, limit=1.0):
    """e yo'lagi d ga nisbatan necha namunaga siljigan (GCC-PHAT) va cho'qqi qanchalik aniq."""
    n = 1 << int(np.ceil(np.log2(len(d) + len(e))))
    g = np.fft.rfft(d, n) * np.conj(np.fft.rfft(e, n))
    f = np.fft.rfftfreq(n, 1 / SR)
    g = np.where((f > 120) & (f < 6000), g / (np.abs(g) + 1e-9), 0)
    r = np.fft.irfft(g, n)
    m = int(limit * SR)
    r = np.concatenate([r[-m:], r[:m + 1]])
    k = int(np.argmax(r))
    return k - m, float(r[k] / (r.std() + 1e-12))


def subtract(d, refs):
    """d — o'zbekcha yo'lak, refs — boshqa tildagi yo'laklar (hammasi SR da). Mosi bo'lsa — tozalangan ovoz va izoh."""
    found = sorted(((*lag(d, e)[::-1], i) for i, e in enumerate(refs)), reverse=True)      # (aniqlik, siljish, raqami)
    D = None
    for sharp, k, i in found:
        if sharp < 25:
            break
        e = refs[i]
        e = np.concatenate([np.zeros(k, np.float32), e]) if k > 0 else e[-k:]
        e = np.concatenate([e, np.zeros(max(0, len(d) - len(e)), np.float32)])[:len(d)]
        D, E = stft(d) if D is None else D, stft(e)
        P = np.abs(E) ** 2 + 1e-9
        # G — asl yo'lak o'zbekchasiga qanday balandlikda qo'shilgani (vaqt va chastota bo'yicha asta o'zgaradi)
        X, G = D * np.conj(E), None
        for r in (60, 14):                          # avval ±0,7 s, keyin ±0,16 s: gap boshlanganda fon tez pasayadi
            a, b = avg(avg(X, r).T, 3).T, avg(avg(P, r).T, 3).T
            g = a / b
            G = g if G is None else np.where(np.abs(g) < 1.6 * np.abs(G) + 0.05, g, G)
        V = G * E
        R = D - V
        # ayirishdan qolgan izi (siqish xatosi): asl yo'lak kuchli, qoldiq esa undan ancha past joylar so'ndiriladi
        rr, vv = avg(avg((np.abs(R) ** 2).T, 1).T, 1), avg(avg((np.abs(V) ** 2).T, 1).T, 1)
        R = R * np.clip(1 - 0.16 * vv / (rr + 1e-9), 0.06, 1) ** 0.5
        # qoldiqda dublaj ovozi bormi: yo'q bo'lsa, bu yo'lak o'sha dublajning o'zi (masalan, 5.1 nusxasi) — ayirib bo'lmaydi
        lo, hi = int(200 * N / SR), int(4000 * N / SR)
        dd, yy = (avg((np.abs(Z[:, lo:hi]) ** 2).sum(1), 8) for Z in (D, R))
        loud = dd > np.percentile(dd, 95) * 10 ** -2.5
        voice = loud & (yy > 0.4 * dd)
        if voice.sum() * H / SR < 0.8 or voice.sum() < 0.04 * loud.sum():
            continue
        return istft(R, len(d)), f"yo'lak {i + 2}, siljish {k / SR * 1000:.0f} ms, aniqlik {sharp:.0f}"
    return None, "mos yo'lak yo'q (" + ", ".join(f"{q[0]:.0f}" for q in found) + ")"


# ---------------------------------------------------------------- 2) faqat baland (dublaj) gap

def _lg(x, m, s):
    return -0.5 * ((x - m) / s) ** 2 - np.log(s)


def _runs(on, join):
    """True joylar: [[boshi, oxiri], ...] (kadr raqami), join dan yaqinlari birlashtiriladi."""
    out = []
    for k in np.flatnonzero(on):
        if out and k - out[-1][1] <= join + 1:
            out[-1][1] = int(k)
        else:
            out.append([int(k), int(k)])
    return out


def voice_over(L, m, ref):
    """Iboralarning qanchasi oldida past ovozli gap bor (asl til ostida qolgan dublajda 0,3–0,9, to'liq dublajda 0–0,12)
    va o'sha past gapning darajasi (dublajga nisbatan, dB)."""
    ph = [q for q in _runs(m & (L > ref - 10), 29) if q[1] - q[0] >= 8]
    if len(ph) < 5:
        return 0.0, -40.0
    low = m & (L > ref - 34) & (L < ref - 8.5)
    w = [(max(0, s - 90, (ph[j - 1][1] + 18) if j else 0), max(0, s - 6)) for j, (s, _) in enumerate(ph)]
    v = np.concatenate([L[a:b][low[a:b]] for a, b in w]) - ref
    return float(np.mean([low[a:b].sum() >= 15 for a, b in w])), float(np.percentile(v, 60)) if len(v) else -40.0


def quiet_head(y, near):
    """Ibora boshidagi past (asl) gap uzunligi: undan keyin daraja keskin (≥5 dB) ko'tariladi. Topilmasa — 0."""
    best = score = 0
    for k in range(15, min(130, len(y) - 20)):
        lo, hi = np.percentile(y[:k], 70), np.percentile(y[k:k + 32], 60)
        if hi - lo >= 5 and lo <= near - 5 and y[:k].max() <= np.percentile(y[k:k + 32], 90) - 3.5:
            s = hi - lo + 4 * (y[k:k + 6].mean() - y[k - 6:k].mean()) / 6
            if s > score:
                score, best = s, k
    return best


def dub_spans(x, segs, sr, pre=0.06, post=0.10):
    """Gap oraliqlari ichidan dublaj ovozi (baland) joylari: [(boshi, oxiri), ...] va asl til ulushi (voice_over).
    Asl gap dublajdan 12 dB va undan ko'proq past bo'ladi. Viterbi: har 10 ms «dublaj» yoki «past gap», holat tez-tez
    almashmaydi — so'z o'rtasidan kesilmaydi. Asl til ostida qolgani aniq bo'lsa, ibora boshi va oxiridagi past gap ham
    qirqiladi. Sinovda o'zbekcha gapning 96–98% i qoladi, yolg'iz inglizcha gapning ~70–80% i yo'qoladi."""
    h = int(sr * 0.01)
    n = len(x) // h
    m = np.zeros(n, bool)
    for a, b in segs:
        m[int(a * 100):int(b * 100) + 1] = True
    if m.sum() < 30:
        return [list(s) for s in segs], 0.0
    L = 10 * np.log10((x[:n * h].reshape(n, h) ** 2).mean(1) + 1e-12)
    L = avg(peak(L, 1), 1)
    ref = np.percentile(L[m], 88)
    near = np.clip(avg(peak(np.where(m, L, -99.0), 200), 40) - 2.5, ref - 9, ref + 3)   # atrofdagi (±2 s) dublaj
    r = np.clip(L - near, -40, 4)
    dub = np.logaddexp(np.log(0.78) + _lg(r, -6.5, 4.5), np.log(0.22) + _lg(r, -17.0, 7.0))
    low = np.logaddexp(np.log(0.6) + _lg(r, -16.0, 4.5), np.log(0.4) + _lg(r, -26.0, 6.0))
    d = np.where(m, (dub - low) * 0.25, -0.05)
    cost, back, s0, s1 = 4.5, np.zeros((n, 2), np.int8), 0.0, -4.5
    for i in range(n):
        a, b = s1 - cost > s0, s0 - cost > s1
        back[i] = (1 if a else 0, 0 if b else 1)
        s0, s1 = (s1 - cost if a else s0), (s0 - cost if b else s1) + d[i]
    q, k = np.zeros(n, bool), int(s1 > s0)
    for i in range(n - 1, -1, -1):
        q[i] = k
        k = back[i, k]
    over, under = voice_over(L, m, ref)
    trim = over >= 0.25 and under > -17.5        # asl gap ancha baland: Viterbi uni dublajdan yaxshi ajratolmaydi
    out = []
    for i, j in _runs(q, 0) if not q.all() else [[0, n - 1]]:
        j += 1
        if trim and j - i >= 45:
            top = near[i:j].max()
            i += quiet_head(L[i:j], top)
            if j - i >= 45:
                j -= quiet_head(L[i:j][::-1], top)
        a, b = max(0.0, i / 100 - pre), j / 100 + post
        if out and a <= out[-1][1]:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [[round(float(a), 3), round(float(b), 3)] for a, b in out], round(over, 2)


# ---------------------------------------------------------------- 3) fon: aralashmadan gapni olib tashlash

def background(mix, speech, voice, segs, sr, block=20.0):
    """mix (n, 2) dan hamma gapni (speech — undan ajratilgan odam ovozi) olib tashlaydi: musiqa va shovqin qoladi.
    Ohangi o'zgartirilgan ovoz shu fon ustiga qo'yiladi — ostida asl ovoz ikkilanib eshitilmaydi.
    Qaytaradi: (fon, voice ni asl balandligiga keltiradigan koeffitsiyent)."""
    n = min(len(mix), len(speech), len(voice))
    n2, h2 = 2048, 512
    win = np.hanning(n2 + 1)[:n2].astype(np.float32)
    out = np.zeros((n, 2), np.float32)
    step, edge = int(block * sr) // h2 * h2, 4 * n2

    def tf(x):
        return np.fft.rfft(np.lib.stride_tricks.sliding_window_view(x, n2)[::h2] * win, axis=1).astype(np.complex64)
    for a in range(0, n, step):                     # bo'laklab: uzun videoda ham xotira oshmaydi
        i, j = max(0, a - edge), min(n, a + step + edge)
        pad = (n2, n2 + (-(j - i)) % h2 + h2)
        cut = [np.pad(x[i:j], pad) for x in (mix[:, 0], mix[:, 1], speech)]
        L, R, S = (tf(x) for x in cut)
        p = np.abs(S) ** 2 / (np.abs(0.5 * (L + R)) ** 2 + 1e-9)
        p = np.maximum(p, avg(avg(p.T, 1).T, 1))
        g = np.sqrt(np.clip(1 - 1.2 * p, 0, 1))
        g = avg(avg(g.T, 1).T, 1)
        for c, X in enumerate((L, R)):
            F = np.fft.irfft(X * g, n2, axis=1).astype(np.float32) * win
            y, w = np.zeros(h2 * (len(F) - 1) + n2, np.float32), np.zeros(h2 * (len(F) - 1) + n2, np.float32)
            for k in range(len(F)):
                y[k * h2:k * h2 + n2] += F[k]
                w[k * h2:k * h2 + n2] += win * win
            y = (y / np.maximum(w, 1e-3))[n2:n2 + j - i]
            out[a:min(n, a + step), c] = y[a - i:min(n, a + step) - i]
    m = np.zeros(n, bool)
    for a, b in segs:
        m[int(a * sr):int(b * sr)] = True
    gain = float(np.sqrt((speech[:n][m] ** 2).mean() / ((voice[:n][m] ** 2).mean() + 1e-12))) if m.any() else 1.0
    return out, min(4.0, max(0.25, gain))


def main(spec):
    res = {}
    if spec.get("mix"):
        with wave.open(spec["mix"], "rb") as w:
            sr = w.getframerate()
            x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32).reshape(-1, w.getnchannels())
        y, res["gain"] = background(x[:, [0, -1]] / 32768, read(spec["speech"])[0], read(spec["voice"])[0], spec["segs"], sr)
        with wave.open(spec["out"], "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(np.round(np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes())
    elif spec.get("refs"):
        d, sr = read(spec["voice"])
        y, res["izoh"] = subtract(d, [read(p)[0] for p in spec["refs"]])
        res["ok"] = y is not None
        if y is not None:
            write(spec["out"], y, sr)
    else:
        x, sr = read(spec["voice"])
        res["spans"], res["over"] = dub_spans(x, spec["segs"], sr)
    print(json.dumps(res))


if __name__ == "__main__":
    try:
        os.nice(5)
    except OSError:
        pass
    main(json.loads(sys.argv[1]))
