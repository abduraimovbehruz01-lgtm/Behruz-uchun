"""Kinoning haqiqiy syujetini Vikipediyadan topadi (bepul, kalitsiz). Bot kinoni faqat eshitib, voqealarni mavhum
tushunadi; syujet matn yozuvchiga «kim kim va aslida nima bo'lyapti» ni aniq bildiradi. Topilmasa — bo'sh."""
import asyncio
import logging
import re

import aiohttp

log = logging.getLogger("syujet")
UA = {"User-Agent": "KinoVideoBot/1.0 (Telegram bot; https://github.com/abduraimovbehruz01-lgtm/Behruz-uchun)"}
PLOT = re.compile(r"^==+\s*(?:Сюжет|Содержание|Синопсис|Plot|Synopsis|Premise|Plot summary|Story)\b[^\n]*==+\s*$", re.I | re.M)

Q_SCHEMA = {"type": "OBJECT", "properties": {"variantlar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"ru": {"type": "STRING"}, "en": {"type": "STRING"}, "yil": {"type": "STRING"}},
    "required": ["ru", "en"]}}}, "required": ["variantlar"]}
PICK_SCHEMA = {"type": "OBJECT", "properties": {"raqam": {"type": "INTEGER"}, "ishonch": {"type": "INTEGER"},
                                                "sabab": {"type": "STRING"}}, "required": ["raqam", "ishonch"]}


async def _api(session, lang, **p):
    async with session.get(f"https://{lang}.wikipedia.org/w/api.php", params={"format": "json", "action": "query", **p},
                           headers=UA, timeout=aiohttp.ClientTimeout(total=20)) as r:
        r.raise_for_status()
        return await r.json()


async def _search(session, lang, q, n=4):
    try:
        d = await _api(session, lang, list="search", srsearch=q, srlimit=n, srprop="")
        return [(lang, x["pageid"], x["title"]) for x in (d.get("query") or {}).get("search") or []]
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as e:
        log.info("vikipediya qidiruvi bo'lmadi (%s): %r", lang, e)
        return []


async def _page(session, lang, pid):
    """(kirish qismi, syujet bo'limi) — bo'lim yo'q bo'lsa ikkinchisi bo'sh."""
    try:
        d = await _api(session, lang, prop="extracts", explaintext=1, pageids=pid, exlimit=1)
        t = next(iter(d["query"]["pages"].values())).get("extract") or ""
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, StopIteration):
        return "", ""
    intro = t.split("\n==", 1)[0].strip()
    m = PLOT.search(t)
    plot = ""
    if m:
        level = len(re.match(r"=+", m.group(0).strip()).group(0))
        rest = t[m.end():]
        e = re.search(r"^={2,%d}[^=]" % level, rest, re.M)
        plot = rest[:e.start()] if e else rest
    return intro, re.sub(r"\n{2,}", "\n", plot).strip()


async def find(gem, session, name, duration, moments, summary, characters):
    """Qaytaradi {"nom", "matn"} yoki None. Har qanday xato matn yozishni to'xtatmaydi."""
    try:
        chars = "; ".join(f"{c['ism']} ({c['kim']})" for c in (characters or [])[:15])
        notes = f"Characters heard: {chars}\nNotes: {(summary or '')[:1800]}\nLength: {round(duration / 60)} min."
        d = await gem.generate_json(session, [{"text": (
            "Someone in Uzbekistan sent a movie, series episode or anime. The title may be in Uzbek or Russian written with "
            f"Latin letters, translated or shortened: «{name}».\n{notes}\nGive up to 4 most likely real works: \"ru\" — the "
            "Russian release title in Cyrillic, \"en\" — the original or English title, \"yil\" — the year if known. "
            "Always include the literal Russian and English reading of the given title.")}], Q_SCHEMA, temperature=0.2,
            timeout=60, max_wait=30, light=True)
        jobs, seen = [], set()
        for v in (d.get("variantlar") or [])[:4]:
            y = re.sub(r"\D", "", str(v.get("yil") or ""))[:4]
            for lang, t, w in (("ru", v.get("ru"), "фильм"), ("en", v.get("en"), "film")):
                t = str(t or "").strip()
                for q in ((f"{t} {w} {y}".strip(), f"{t} {w}") if t else ()):
                    if (lang, q.lower()) not in seen:
                        seen.add((lang, q.lower()))
                        jobs.append(_search(session, lang, q))
        found, ids = [], set()
        for res in await asyncio.gather(*jobs[:14]):
            for x in res[:3]:
                if x[:2] not in ids:
                    ids.add(x[:2])
                    found.append(x)
        found = found[:14]
        pages = await asyncio.gather(*[_page(session, lang, pid) for lang, pid, _ in found])
        cands = [(t, i, p) for (_, _, t), (i, p) in zip(found, pages) if len(p) > 250]
        if not cands:
            log.info("syujet topilmadi: «%s» (%d sahifa)", name, len(found))
            return None
        lst = "\n\n".join(f"{n + 1}) {t}\n{i[:350]}\nPlot: {p[:900]}" for n, (t, i, p) in enumerate(cands))
        ev = "\n".join(f"- {m['voqea']}" for m in moments[:: max(1, len(moments) // 25)])
        r = await gem.generate_json(session, [{"text": (
            f"A video titled «{name}».\n{notes}\nEvents heard in it:\n{ev}\n\nWhich of these encyclopedia articles is about "
            "the same movie or series? Compare character names (they may be transliterated or dubbed differently) and events. "
            f"\"raqam\" — its number, or 0 if none fits; \"ishonch\" — certainty 0–10.\n\n{lst}")}], PICK_SCHEMA,
            temperature=0.0, timeout=60, max_wait=30, light=True)
        k, sure = int(r.get("raqam") or 0), int(r.get("ishonch") or 0)
        if not 1 <= k <= len(cands) or sure < 7:
            log.info("syujet: mos maqola yo'q (%s, ishonch %s) — %s", k, sure, [c[0] for c in cands])
            return None
        t, i, p = cands[k - 1]
        log.info("syujet topildi: «%s» → %s (ishonch %d, %d belgi) %s", name, t, sure, len(p), str(r.get("sabab") or "")[:200])
        return {"nom": t, "matn": f"{i[:700]}\n{p[:7000]}"}
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("syujet qidirilmadi: %r", e)
        return None
