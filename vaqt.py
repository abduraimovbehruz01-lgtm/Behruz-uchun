"""/vaqt: bot qaysi bosqichda qancha vaqt sarflayotganini ko'rsatadi (egasi uchun, 2027-01-02).

Bosqichlar holat xabari (Status) matnidan, Gemini javob va xatolari logdan olinadi. Faqat xotirada turadi:
bot qayta yonsa — noldan. Hech bir xato botning ishiga ta'sir qilmaydi."""
import logging
import re
import time
from collections import deque

STAGES = deque(maxlen=60)      # (chat, tugagan vaqti, nomi, soniya)
OPEN = {}                      # (chat, xabar) → (nomi, boshlangan vaqti)
GEM = deque(maxlen=200)        # (vaqt, turi, model, soniya yoki xato kodi)
_OK = re.compile(r"^(?:gemini|tts) ok: ([^ ,]+).*?(\d+)s$")
_ERR = re.compile(r"^gemini (\S+) xato: (\d+)")
_SLOW = re.compile(r"^gemini (\S+): (?:Timeout|asyncio\.Timeout|TimeoutError)")
_WAIT = re.compile(r"band — (\d+)s kutamiz")


def name_of(text):
    """Holat matnidan bosqich nomi: sonlar, foizlar va izohlar olib tashlanadi."""
    t = re.sub(r"<[^>]+>", "", text or "").split("\n")[0]
    t = re.split(r"[(:…]|\.\.\.", t)[0]
    return re.sub(r"\s+", " ", re.sub(r"\d+[/%]?\d*", "", t)).strip(" .,—")[:60]


def stage(chat, msg, text):
    """Holat xabari o'zgardi: oldingi bosqich yopiladi. text=None yoki ✅/❌/⏹ — ish tugadi."""
    try:
        now, k = time.time(), (chat, msg)
        new = None if not text or text[0] in "✅❌⏹" else name_of(text)
        if new and new.startswith("⏳ Gemini") and k in OPEN:
            return                                    # Gemini'ni kutish alohida sanaladi, bosqich davom etadi
        old = OPEN.get(k)
        if old and old[0] == new:
            return
        if old:
            STAGES.append((chat, now, old[0], now - old[1]))
            OPEN.pop(k, None)
        if new:
            OPEN[k] = (new, now)
            while len(OPEN) > 50:
                OPEN.pop(next(iter(OPEN)))
    except Exception:
        pass


class Catch(logging.Handler):
    def emit(self, r):
        try:
            s, now = r.getMessage(), time.time()
            if m := _OK.match(s):
                GEM.append((now, "ok", m[1], int(m[2])))
            elif m := _ERR.match(s):
                GEM.append((now, "xato", m[1], int(m[2])))
            elif m := _SLOW.match(s):
                GEM.append((now, "xato", m[1], 408))
            elif m := _WAIT.search(s):
                GEM.append((now, "kutish", "", int(m[1])))
        except Exception:
            pass


def install():
    h = Catch()
    for n in ("gemini", "ovoz"):
        logging.getLogger(n).addHandler(h)


def fmt(s):
    s = int(round(s))
    return f"{s // 60} daq {s % 60:02d} s" if s >= 60 else f"{s} s"


def report(chat, hours=6):
    now = time.time()
    rows = [x for x in STAGES if x[0] == chat and now - x[1] < hours * 3600 and x[3] >= 1][-18:]
    live = [(n, now - t) for (c, _), (n, t) in OPEN.items() if c == chat and now - t < hours * 3600]
    if not rows and not live:
        return "⏱ Hali o‘lchov yo‘q. Bitta kino yuboring, video tayyor bo‘lgach /vaqt ni qayta bosing."
    out = ["⏱ Bosqichlar (oxirgilari):"]
    top = max((x[3] for x in rows), default=0)
    out += [f"{time.strftime('%H:%M', time.gmtime(t + 5 * 3600))}  {n} — {fmt(d)}{' 🐢' if d == top and d > 30 else ''}"
            for _, t, n, d in rows]
    out += [f"▶️ hozir: {n} — {fmt(d)}" for n, d in live]
    g = [x for x in GEM if now - x[0] < hours * 3600]
    ok = [x for x in g if x[1] == "ok"]
    if g:
        out.append(f"\n🤖 Gemini: {len(ok)} ta javob, jami {fmt(sum(x[3] for x in ok))}")
        by = {}
        for x in ok:
            by.setdefault(x[2], []).append(x[3])
        out += [f"• {m}: {len(v)} ta, o‘rtacha {fmt(sum(v) / len(v))}" for m, v in by.items()]
        err = {}
        for x in g:
            if x[1] == "xato":
                err[x[3]] = err.get(x[3], 0) + 1
        why = {429: "limit tugagan", 503: "Google band", 408: "javob kechikdi"}
        out += [f"⚠️ {why.get(c, f'xato {c}')}: {n} marta" for c, n in err.items()]
        w = [x[3] for x in g if x[1] == "kutish"]
        if w:
            out.append(f"⏳ Gemini bo‘shashini kutish: {len(w)} marta, jami {fmt(sum(w))}")
    return "\n".join(out)[:3900]
