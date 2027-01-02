"""Kadrlarni tiniqlashtirish: donadorlik (grain) kamayadi, konturlar o'tkirlashadi (egasi tanlagan ko'rinish, 2026-12-27).

Oddiy sharpen (unsharp, 3x3 yadro) konturga qo'shib donani ham 45–50% kuchaytirardi. Bu yerda:
1) tozalash: har kadr harakati tenglashtirilgan qo'shni kadrlar bilan o'rtachalanadi. Haqiqiy detal (teri, soch, mato)
   hamma kadrda bir xil — qoladi, dona esa tasodifiy — yo'qoladi;
2) tiniqlashtirish: kattalashtirilgach faqat haqiqiy detal bor joy (kontur, soch, yozuv) o'tkirlashadi, tekis joylar
   (devor, osmon, teri) tegilmaydi;
3) konturdagi oq va qora chiziqlar (halo) qirqiladi.

Alohida jarayon: python tiniq.py '<json>' — ffmpeg kadrlarni o'qiydi → shu yerda ishlanadi → ikkinchi ffmpeg kodlaydi.
Botning xotirasi va hodisalar aylanasi band bo'lmaydi; jarayon o'chirilsa, ikkala ffmpeg ham birga o'chadi.
Ranglar o'zgarmaydi: Y, U, V tekisliklari RGB ga o'girilmasdan ishlanadi."""
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

cv2.setNumThreads(1)             # parallellik kadrlar bo'yicha (oqimlar), bitta kadr ichida emas

LEAD = 3                         # har ikki tomondan nechta qo'shni kadr
NEAR = 2                         # donasi kam kinoda har tomondan 2 ta qo'shni kifoya: ~1/3 tezroq, farqi ko'zga ko'rinmaydi
GRAINY = float(os.environ.get("TINIQ_GRAINY", "0.9"))    # shovqin shundan ko'p bo'lsa — LEAD ta qo'shni (0 — doim)
KEEP = 0.05                      # asl kadrdan qoladigan ulush
K_NOISE = 2.0                    # qo'shni kadr shovqindan shuncha barobar ko'p farq qilsa — og'irligi keskin tushadi
A_FINE, A_MID = 3.0, 1.15        # mayda va o'rta detal kuchaytirilishi (2,2 barobar kattalashtirilganda)
LO, HI = 2.1, 6.2                # detal niqobi: LO dan pastda — tegilmaydi, HI dan yuqorida — to'liq
CORE = 0.35                      # shundan kichik tebranishlar kuchaytirilmaydi
UNDER, OVER = 7.0, 2.5           # konturda qo'shni piksellar chegarasidan chiqish (oq chiziq ko'proq bilinadi)
MIN_FPS = float(os.environ.get("TINIQ_MIN_FPS", "1.0"))   # bundan sekin bo'lsa (kuchsiz server) — eski usulga qaytiladi
BOX = np.ones((3, 3), np.uint8)
_local = threading.local()


def _dis():
    if not hasattr(_local, "dis"):
        _local.dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
    return _local.dis


class Tiniq:
    def __init__(self, w, h, out_w, out_h):
        self.w, self.h, self.W, self.H = w, h, out_w, out_h
        self.f = 2 if h > 800 else 1            # katta kadrda harakat yarim o'lchamda qidiriladi (4 barobar arzon)
        self.fw, self.fh = w // self.f, h // self.f
        self.cw, self.ch = w // 2, h // 2
        self.grid_f = self._grid(self.fw, self.fh)
        self.grid = self.grid_f if self.f == 1 else self._grid(w, h)
        self.grid_c = self._grid(self.cw, self.ch)
        s = out_h / h                           # kattalashtirish: tasvir shuncha xiralashadi, radius ham shunga mos
        self.s1 = min(1.9, max(0.8, 0.52 * s))
        self.s2 = min(3.2, max(1.3, 0.91 * s))
        k = min(1.0, max(0.0, (s - 1.0) / 1.2))
        self.a_f, self.a_m = A_FINE * (0.62 + 0.38 * k), A_MID * (0.62 + 0.38 * k)

    @staticmethod
    def _grid(w, h):
        x, y = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        return cv2.merge([x, y])

    def frame(self, buf):
        """Xom yuv420p kadr → (Y, U, V, harakat qidirish uchun yumshoq nusxa)."""
        a = np.frombuffer(buf, np.uint8)
        n, c = self.w * self.h, self.cw * self.ch
        y = a[:n].reshape(self.h, self.w)
        s = cv2.GaussianBlur(y, (0, 0), 1.1)
        if self.f > 1:
            s = cv2.resize(s, (self.fw, self.fh), interpolation=cv2.INTER_AREA)
        return y, a[n:n + c].reshape(self.ch, self.cw), a[n + c:n + 2 * c].reshape(self.ch, self.cw), s

    def motion(self, a, b):
        """a kadrning har nuqtasi b da qayerda (oqim) va shu joyda qancha farq bor."""
        flow = _dis().calc(a[3], b[3], None)
        warp = cv2.remap(b[3], cv2.add(self.grid_f, flow), None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        diff = cv2.blur(cv2.absdiff(a[3], warp).astype(np.float32), (5, 5))
        return flow, diff

    def pair(self, a, b):
        flow, diff = self.motion(a, b)
        return flow, diff, float(np.median(diff[::3, ::3]))

    @staticmethod
    def noise(meds):
        """Atrofdagi juft kadrlar farqidan shovqin darajasi (takror kadrlar — farqi nol — hisobga olinmaydi)."""
        v = [m for m in meds if m > 0.15]
        return min(2.5, max(0.3, min(v))) if v else 0.3

    def clean(self, frames, t, nxt, noise):
        """frames[t] ni qo'shnilari bilan tozalaydi. nxt — t → t+1 oqimi (oldindan hisoblangan)."""
        cur = frames[t]
        y, u, v = (p.astype(np.float32) for p in cur[:3])
        wy, wc = np.ones((self.h, self.w), np.float32), np.ones((self.ch, self.cw), np.float32)
        lim = -0.5 / (K_NOISE * noise) ** 2
        for q in range(len(frames)):
            if q == t:
                continue
            flow, diff = nxt[:2] if q == t + 1 and nxt else self.motion(cur, frames[q])
            w = cv2.exp(cv2.multiply(diff, diff, scale=lim))
            if self.f > 1:
                full = cv2.resize(flow, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
                w_y = cv2.resize(w, (self.w, self.h), interpolation=cv2.INTER_LINEAR)
                at, at_c = cv2.scaleAdd(full, float(self.f), self.grid), None
            else:
                w_y, at = w, cv2.add(self.grid, flow)
            if (self.fw, self.fh) == (self.cw, self.ch):
                at_c, w_c = cv2.add(self.grid_c, flow), w
            else:
                at_c = cv2.scaleAdd(cv2.resize(flow, (self.cw, self.ch), interpolation=cv2.INTER_AREA),
                                    self.cw / self.fw, self.grid_c)
                w_c = cv2.resize(w, (self.cw, self.ch), interpolation=cv2.INTER_AREA)
            other = frames[q]
            for src, acc, m, ww, how in ((other[0], y, at, w_y, cv2.INTER_CUBIC), (other[1], u, at_c, w_c, cv2.INTER_LINEAR),
                                         (other[2], v, at_c, w_c, cv2.INTER_LINEAR)):
                p = cv2.remap(src, m, None, how, borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
                cv2.accumulateProduct(p, ww, acc)
            cv2.accumulate(w_y, wy)
            cv2.accumulate(w_c, wc)
        y = cv2.addWeighted(cv2.divide(y, wy), 1.0 - KEEP, cur[0].astype(np.float32), KEEP, 0.0)
        return y, cv2.divide(u, wc), cv2.divide(v, wc)      # float: kattalashtirishdan oldin yaxlitlanmaydi

    def sharpen(self, y):
        """Yorqinlik (float) → chiqish o'lchamidagi tiniq uint8."""
        if (self.w, self.h) != (self.W, self.H):
            y = cv2.resize(y, (self.W, self.H), interpolation=cv2.INTER_LANCZOS4)
        b1 = cv2.GaussianBlur(y, (0, 0), self.s1)
        b2 = cv2.GaussianBlur(b1, (0, 0), self.s2)
        fine, mid = cv2.subtract(y, b1), cv2.subtract(b1, b2)
        # detal niqobi: yumshoq o'tishlar (soya, fokusdan chiqqan fon) va shovqin — 0, haqiqiy detal — 1
        # (niqob silliq, shuning uchun yarim o'lchamda hisoblanadi — natija o'sha-o'sha, ancha tez)
        m = cv2.resize(cv2.absdiff(y, b2), (self.W // 2, self.H // 2), interpolation=cv2.INTER_AREA)
        m = cv2.GaussianBlur(m, (0, 0), 1.3)
        m = np.clip((m - LO) * (1.0 / (HI - LO)), 0.0, 1.0, dtype=np.float32)
        m = cv2.resize(m * m * (3.0 - 2.0 * m), (self.W, self.H), interpolation=cv2.INTER_LINEAR)
        fine -= np.clip(fine, -CORE, CORE)
        s = cv2.add(y, cv2.multiply(m, cv2.addWeighted(fine, self.a_f, mid, self.a_m, 0.0)))
        s = cv2.max(s, cv2.subtract(cv2.erode(y, BOX), UNDER))
        s = cv2.min(s, cv2.add(cv2.dilate(y, BOX), OVER))
        return cv2.convertScaleAbs(cv2.max(s, 0.0))

    def chroma(self, c):
        if (self.cw, self.ch) != (self.W // 2, self.H // 2):
            c = cv2.resize(c, (self.W // 2, self.H // 2), interpolation=cv2.INTER_CUBIC)
        return cv2.convertScaleAbs(cv2.max(c, 0.0))

    def work(self, frames, t, pairs, at):
        """Bitta tayyor kadr: baytlar. pairs — atrofdagi juftlar (future), at — t → t+1 juftining o'rni."""
        got = [p.result() for p in pairs]
        nxt, noise = got[at] if 0 <= at < len(got) else None, self.noise([g[2] for g in got])
        if noise <= GRAINY:
            a = max(0, t - NEAR)
            frames, t = frames[a:t + NEAR + 1], t - a
        y, u, v = self.clean(frames, t, nxt, noise)
        return self.sharpen(y).tobytes(), self.chroma(u).tobytes(), self.chroma(v).tobytes()


def _child():
    """Shu jarayon o'chirilsa (bekor qilish, vaqt tugashi) — ffmpeg ham o'chsin."""
    try:
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGKILL)
    except Exception:
        pass


def main(spec):
    w, h, n, lead, fps = spec["w"], spec["h"], spec["frames"], spec["lead"], spec["fps"]
    tq = Tiniq(w, h, spec["W"], spec["H"])
    size = w * h + 2 * (w // 2) * (h // 2)
    workers = max(1, int(spec.get("threads") or 1))
    dec = subprocess.Popen(spec["dec"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0, preexec_fn=_child)
    enc = subprocess.Popen(spec["enc"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0, preexec_fn=_child)
    src = os.fdopen(os.dup(dec.stdout.fileno()), "rb", buffering=max(size, 1 << 20))
    dec.stdout.close()
    win, pairs, first = [], [], 0          # win[i] — first+i kadr; pairs[i] — (first+i) → (first+i+1) harakati
    out, done, t0, last = deque(), 0, None, None

    def flush(limit):
        nonlocal done, t0, last
        while len(out) > limit:
            last = out.popleft().result()
            for part in last:
                view = memoryview(part)
                while view:
                    view = view[enc.stdin.write(view):]
            done += 1
            if t0 is None:
                t0 = time.time()
            if spec.get("progress") and done % 6 == 0:
                print(f"out_time_us={int(done / fps * 1e6)}", flush=True)
            if done == 1 + max(12, 2 * workers) and (done - 1) / max(1e-6, time.time() - t0) < MIN_FPS:
                sys.exit("tiniq: server sekin")

    with ThreadPoolExecutor(workers) as pool:
        try:
            nxt, end = lead, False          # nxt — navbatdagi chiqadigan kadr (kirishdagi raqami)
            while nxt < lead + n:
                while not end and first + len(win) <= nxt + LEAD:
                    buf = src.read(size)
                    if len(buf) < size:
                        end = True
                        break
                    win.append(tq.frame(buf))
                    if len(win) > 1:
                        pairs.append(pool.submit(tq.pair, win[-2], win[-1]))
                if nxt >= first + len(win):   # kino tugadi
                    break
                a, b = max(first, nxt - LEAD), min(first + len(win), nxt + LEAD + 1)
                out.append(pool.submit(tq.work, win[a - first:b - first], nxt - a, pairs[a - first:b - first - 1], nxt - a))
                nxt += 1
                drop = max(0, nxt - LEAD - first)
                del win[:drop], pairs[:drop]
                first += drop
                flush(workers + 1)
            flush(0)
            while src.read(1 << 20):          # qolgani (bo'lsa) o'qib tashlanadi: ovoz va kichik kadrlar ham yozib bo'linsin
                pass
            if not last:
                sys.exit("tiniq: kadr o'qilmadi")
            while done < n:                   # kino oxirida kadr yetmasa — oxirgi kadr turadi (ovoz bilan siljimasin)
                for part in last:
                    view = memoryview(part)
                    while view:
                        view = view[enc.stdin.write(view):]
                done += 1
        except BaseException:
            for f in out:
                f.cancel()
            raise
    enc.stdin.close()
    if dec.wait() or enc.wait():
        sys.exit(f"tiniq: ffmpeg xato ({dec.returncode}/{enc.returncode})")


if __name__ == "__main__":
    try:
        os.nice(5)                            # bot javob berib tursin
    except OSError:
        pass
    main(json.loads(sys.argv[1]))
