"""Gemini: kinoning ovozini «eshitib» muhim lahzalarni topish va o'zbekcha hikoya matnini yozish."""
import asyncio
import contextvars
import json
import logging
import os
import re
import time

import aiohttp

import kalit

import syujet

log = logging.getLogger("gemini")
# Bot ish holati xabariga yozish uchun (masalan «Gemini band, kutyapman…»): bot vazifa ichida o'rnatadi
NOTIFY = contextvars.ContextVar("gemini_notify", default=None)
WAIT_MAX = float(os.environ.get("GEMINI_WAIT_MAX", "600"))  # hamma modellar band bo'lsa, jami shuncha kutib turamiz

BASE = os.environ.get("GEMINI_BASE", "https://generativelanguage.googleapis.com").rstrip("/")
DEFAULT_MODELS = "gemini-3.8-flash,gemini-flash-latest,gemini-3.5-flash,gemini-4-hydrogen,gemini-3.5-flash-lite,gemini-flash-lite-latest"
# Kino janrlari (qo'shiq tanlash uchun) — qo'shiqlarning «mos» janrlari ham shu ro'yxatdan
GENRES = ["ujas", "triller", "drama", "jangari", "fantastika", "komediya", "romantik", "detektiv", "sarguzasht",
          "multfilm", "tarixiy"]
SAFETY = [{"category": c, "threshold": "BLOCK_NONE"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]


class GeminiError(Exception):
    def __init__(self, status, msg, retry_after=None, per_day=False, retryable=None):
        super().__init__(msg)
        self.status = status
        self.retry_after = retry_after    # Google aytgan kutish vaqti (soniya), bo'lsa
        self.per_day = per_day            # kunlik bepul limit tugagan
        self.retryable = status in (429, 500, 502, 503, 504) if retryable is None else retryable


def _err_details(txt):
    """Google xato javobidan: necha soniya kutish kerakligi va kunlik limit tugaganmi."""
    retry, per_day = None, False
    try:
        err = (json.loads(txt) or {}).get("error") or {}
        for d in err.get("details") or []:
            rd = d.get("retryDelay")
            if rd:
                try:
                    retry = float(str(rd).rstrip("s"))
                except ValueError:
                    pass
            for v in d.get("violations") or []:
                if "PerDay" in str(v.get("quotaId") or ""):
                    per_day = True
    except (ValueError, AttributeError, TypeError):
        pass
    return retry, per_day


def fmt_ts(sec):
    sec = max(0, int(round(sec)))
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def parse_ts(v, default=None):
    """'1:02:03', '62:03', '00:05:10.5', 75 → soniya."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    nums = re.findall(r"\d+(?:[.,]\d+)?", str(v))
    if not nums:
        return default
    p = [float(x.replace(",", ".")) for x in nums[:3]]
    if len(p) == 3:
        return p[0] * 3600 + p[1] * 60 + p[2]
    if len(p) == 2:
        return p[0] * 60 + p[1]
    return p[0]


def _parse_json(text):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except ValueError:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            return json.loads(t[a:b + 1])
        raise


SCENE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "qisqacha": {"type": "STRING"},
        "qahramonlar": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"ism": {"type": "STRING"}, "kim": {"type": "STRING"}},
                "required": ["ism", "kim"],
            },
        },
        "lahzalar": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "vaqt": {"type": "STRING"},
                    "voqea": {"type": "STRING"},
                    "kuchli": {"type": "BOOLEAN"},
                    "ball": {"type": "INTEGER"},
                },
                "required": ["vaqt", "voqea", "ball"],
            },
        }
    },
    "required": ["qisqacha", "qahramonlar", "lahzalar"],
}

GENRE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "janr": {"type": "ARRAY", "items": {"type": "STRING", "enum": GENRES}},
        "kayfiyat": {"type": "STRING"},
    },
    "required": ["janr", "kayfiyat"],
}

GENRE_RULES = (
    "- \"janr\": 1–3 genres of this story from the list, the main genre first: " + ", ".join(GENRES) + ". "
    "(ujas = horror, triller = thriller/suspense, jangari = action, fantastika = sci-fi/fantasy, "
    "detektiv = crime/mystery, sarguzasht = adventure, multfilm = animation for kids/family, tarixiy = historical/war);\n"
    "- \"kayfiyat\": the mood the background music of this video should have, 2–4 Uzbek words "
    "(e.g. «qo‘rqinchli, sirli», «tarang, qorong‘i», «epik, jo‘shqin», «g‘amgin, iliq», «quvnoq, yengil»)."
)


def moment_lines(moments):
    """Lahzalar ro'yxati: vaqti, voqea va qiziqlik bahosi (eskilarida baho yo'q — faqat [KUCHLI])."""
    return "\n".join(
        f"{fmt_ts(m['t'])} — {m['voqea']}" + (f" [{m['ball']}/10]" if m.get("ball") else "")
        + (" [KUCHLI]" if m.get("kuchli") else "") for m in moments)


def scene_prompt(name, k, n, start, length):
    n_lo = int(max(3, min(45, length / (45 if length > 600 else 25))))    # juda kam voqea topilsa, matn ham qisqa chiqadi
    part = f"part {k + 1} of {n} of the" if n > 1 else "the full"
    return (
        f"This audio is {part} soundtrack of the movie «{name}». "
        f"It covers movie time {fmt_ts(start)} – {fmt_ts(start + length)}.\n"
        "Listen carefully to the dialogue, sound effects and music. Answer in Uzbek (Latin script):\n"
        "- \"qisqacha\": 3–5 sentences: what happens in this part — where, who, what the conflict is and how it develops;\n"
        "- \"qahramonlar\": the main characters who appear: \"ism\" (name as said in the movie) and \"kim\" "
        "(who they are, 3–8 words: role, job, relation to others, e.g. «bosh qahramon, yosh qiz», «Rubining asrab olgan onasi»);\n"
        "- \"lahzalar\": the plot moments in chronological order, spread over the WHOLE audio from start to end: "
        f"AT LEAST {n_lo} different moments, more where the action is dense. For each: \"vaqt\" — timestamp FROM THE START OF THIS AUDIO FILE (H:MM:SS); \"voqea\" — "
        "2–3 clear sentences: who does what, why, what changes, plus one concrete detail (what is said, an object, a "
        "feeling). Be specific: never write «important news», «a serious conversation» or «discuss plans» — say WHAT the news, the quarrel or the plan is, or skip the moment; \"ball\" — how gripping this moment is for a viewer who has never seen the movie, 1–10 (9–10 only "
        "for shocks, reveals, fights, chases, deadly danger, betrayal, very funny or heart-breaking scenes; 1–4 for "
        "calm talk and transitions; be strict and use the whole scale); \"kuchli\" — true if especially dramatic, scary, "
        "emotional or action-packed.\n"
        "Skip the opening logos and the end credits. Do not invent anything that is not in the audio; if speech is "
        "unclear, describe by sounds and tone."
    )


WORDS_PER_SEC = 1.95   # diktor tezligi (o'lchangan: 220 so'z — 107 s, «Jurnalist» ohangida ~370 so'z — 188 s)


# ---------------- Ovozli video matni: reja → matn → muharrir → kadrlar ----------------
# Bitta katta so'rovda kuchsiz (lite) model hamma lahzani bittadan gapga aylantirib, «ro'yxat» yozib qo'yardi. Endi
# har qadam kichik va aniq: yozuvchi model kinoning hamma lahzasini emas, faqat tanlangan rejani ko'radi.

PLAN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "nomi": {"type": "STRING"},
        "qahramon": {"type": "STRING"},
        "oldingi_hayoti": {"type": "STRING"},
        "burilish": {"type": "STRING"},
        "istagi": {"type": "STRING"},
        "tosiq": {"type": "STRING"},
        "xavf": {"type": "STRING"},
        "sir": {"type": "STRING"},
        "zarbalar": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "vaqt": {"type": "STRING"}, "voqea": {"type": "STRING"}, "uzilish": {"type": "STRING"}},
            "required": ["vaqt", "voqea", "uzilish"]}},
        "savol": {"type": "STRING"},
        "izoh": {"type": "STRING"},
        "heshteglar": {"type": "ARRAY", "items": {"type": "STRING"}},
        "turi": {"type": "STRING", "enum": ["kino", "anime"]},
        "janr": {"type": "ARRAY", "items": {"type": "STRING", "enum": GENRES}},
        "kayfiyat": {"type": "STRING"},
    },
    "required": ["nomi", "qahramon", "oldingi_hayoti", "burilish", "istagi", "tosiq", "xavf", "sir", "zarbalar", "savol",
                 "izoh", "heshteglar", "turi", "janr", "kayfiyat"],
}

STORY_SCHEMA = {"type": "OBJECT", "properties": {"jumlalar": {"type": "ARRAY", "items": {"type": "STRING"}}},
                "required": ["jumlalar"]}

EDIT_SCHEMA = {"type": "OBJECT", "properties": {
    "kamchiliklar": {"type": "ARRAY", "items": {"type": "STRING"}}, "ball": {"type": "INTEGER"},
    "jumlalar": {"type": "ARRAY", "items": {"type": "STRING"}}}, "required": ["kamchiliklar", "ball", "jumlalar"]}

VISUAL_SCHEMA = {"type": "OBJECT", "properties": {"kadrlar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "boshlanish": {"type": "STRING"},
                                     "tugash": {"type": "STRING"}},
    "required": ["n", "boshlanish", "tugash"]}}}, "required": ["kadrlar"]}

# Uslub namunasi (o'ylab topilgan hikoya, hech qaysi kinodan emas)
GOOD_EXAMPLE = (
    "Bu yigit bir kechada butun shahar qidirayotgan odamga aylandi.\n"
    "Sardor — oddiy taksi haydovchisi.\n"
    "Uning bitta orzusi bor: kasal singlisini davolatish uchun pul yig‘ish.\n"
    "Bir kecha mashinasiga jim-jit bir ayol o‘tiradi va orqa o‘rindiqda sumka qoldirib ketadi.\n"
    "Sardor sumkani ochadi-yu, qo‘llari titrab ketadi.\n"
    "Ichida singlisini o‘n marta davolatishga yetadigan pul bor.\n"
    "Pulning ustida esa bitta surat: unda Sardorning o‘zi turibdi.\n"
    "Demak, ayol bu mashinaga tasodifan o‘tirmagan.\n"
    "Ertalab Sardorning eshigini notanish odamlar taqillatadi.\n"
    "Ular pulni emas, ayolning qayerdaligini so‘rashadi.\n"
    "Sardor rostini aytsa, ayol o‘ladi, yolg‘on gapirsa, singlisi.\n"
    "U o‘ylashga bir daqiqa so‘raydi.\n"
    "Shu payt telefoni jiringlaydi va go‘shakdan o‘sha ayolning ovozi keladi.\n"
    "U atigi bitta gap aytadi, va Sardor singlisi haqida hech narsa bilmaganini tushunadi.")

# Egasi tasdiqlagan namuna (2026-12-25)
GOOD_EXAMPLE_2 = (
    "Bu odamni butun shahar kuzatadi, faqat uning o‘zi bilmaydi.\n"
    "Truman kichkina orol shaharchasida yashaydi, sug‘urta sotadi.\n"
    "Uyi bor, xotini bor, har kuni bir xil qo‘shnilar bilan salomlashadi.\n"
    "U shahardan biror marta ham chiqmagan.\n"
    "Bolaligida otasi ko‘z o‘ngida dengizga g‘arq bo‘lgan, o‘shandan beri u suvdan qo‘rqadi.\n"
    "Bir kuni ertalab tiniq osmondan oyog‘i ostiga katta chiroq tushadi.\n"
    "Radio buni samolyotdan tushgan deb tushuntiradi.\n"
    "Keyin Truman ko‘chada bir daydini ko‘rib, qotib qoladi.\n"
    "Bu uning o‘lgan otasi.\n"
    "U og‘iz ochishga ulgurmay, notanish odamlar otani avtobusga tiqib, olib ketishadi.\n"
    "Ertasi kuni mashinasidagi radio birdan uning qaysi ko‘chaga burilganini aytib bera boshlaydi.\n"
    "Truman mashinadan tushib, duch kelgan binoga kiradi va lift tugmasini bosadi.\n"
    "Eshik ochiladi.\n"
    "Ammo liftning orqa devori yo‘q.\n"
    "Devor o‘rnida esa bir guruh odam choy ichib o‘tiribdi, va ular Trumanni ko‘rib…")

FACT_SCHEMA = {"type": "OBJECT", "properties": {"xatolar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "sabab": {"type": "STRING"},
                                     "tuzatish": {"type": "STRING"}},
    "required": ["n", "sabab", "tuzatish"]}}}, "required": ["xatolar"]}

BAD_EXAMPLE = ("«Talaba yigit va qiz kelajak rejalari haqida o‘ylashadi. Klubda yoshlar vaqtni chog‘ qilishmoqda. Qiz telefon "
               "orqali muhim xabarni yetkazadi. Do‘stlar uyda yig‘ilishadi.»")


def script_words(target_sec):
    """Matnda necha so'z bo'lsin (kami, ko'pi): oxiridagi «kod» gapi va pauzalarga 12 soniya qoldiriladi."""
    w = max(40, target_sec - 12) * WORDS_PER_SEC
    return int(w * 0.7), int(w)


def teaser_moments(moments, duration):
    """Kinoning oxirgi 20 foizidagi lahzalar matnga ham, kadrlarga ham berilmaydi — tugashi ochilib qolmasin."""
    early = [m for m in moments if m["t"] <= duration * 0.8]
    return early if len(early) >= 5 else moments


def plan_prompt(name, duration, moments, variant=0, summary="", characters=None, plot=None, style=""):
    chars = "\n".join(f"- {c['ism']}: {c['kim']}" for c in (characters or [])[:25])
    return (
        "You are the head writer of an Uzbek Instagram channel that makes movie teasers. Prepare the story PLAN for a "
        "teaser voice-over. Do not write the voice-over yet.\n"
        f"Movie title or file name given by the user: «{name}», length {fmt_ts(duration)}.\n"
        + (f"Notes about the movie made by listening to its sound (may be vague or partly wrong):\n{summary}\n" if summary else "")
        + (f"Characters heard:\n{chars}\n" if chars else "")
        + "Moments with timestamps:\n" + moment_lines(teaser_moments(moments, duration)) + "\n\n"
        + (("THE REAL PLOT of this work from an encyclopedia (this is the truth; the notes above are only a rough guess by "
            f"ear):\n{plot['matn']}\n\nTake the hero, the conflict, the secret and the moments from the real plot, and use the "
            "moments above only to find the timestamps. If the article describes a whole series and the video is one episode, use "
            "the article to understand who is who, and take the events from the moments. The article tells the ending: you must "
            "not reveal it, nor anything from the last third of the plot.\n") if plot else
           "First work out which movie this is: compare the title (it may be a translated title) with the character names "
        "and events. If you recognise it with certainty, use what you know about its real plot to understand who is who, "
        "what the main conflict is and what the vague notes really mean. If you are not certain, rely only on the notes.\n")
        + "Fill in, in Uzbek (Latin script), concretely, never with general words:\n"
        "- \"qahramon\": the ONE main hero: name, who he/she is (one short phrase);\n"
        "- \"oldingi_hayoti\": what his/her life was like before the story starts, one sentence with a concrete detail;\n"
        "- \"burilish\": the exact event that turns this life upside down;\n"
        "- \"istagi\": what the hero wants more than anything after that;\n"
        "- \"tosiq\": who or what stands in the way;\n"
        "- \"xavf\": what exactly the hero will lose if he/she fails;\n"
        "- \"sir\": the secret or discovery that makes the story unusual. It must be hinted at, not told;\n"
        "- \"zarbalar\": exactly 3–4 of the most gripping moments that belong to this ONE storyline, in chronological "
        "order, each more tense than the previous: \"vaqt\" — timestamp from the list above, \"voqea\" — what happens "
        "(who does what to whom, with a concrete detail; if there is news, a secret or a plan, say exactly WHAT it is), \"uzilish\" — at which point we stop telling so that the viewer "
        "wants to know the rest: a concrete picture broken off half-way (good: «Eshik ochiladi, ostonada esa … turibdi»; bad: «endi u nima qilishini bilmaydi»), and it must be a real event of the movie, never an invented one. No party, walk or conversation scenes unless something decisive happens in them;\n"
        "- \"savol\": the biggest question of the story that the viewer must be left with. Never reveal the ending;\n"
        "- \"nomi\": the movie title as Uzbek viewers know it (internal use only);\n"
        "- \"izoh\": an Instagram caption in Uzbek, 2–3 short intriguing sentences about the hero's situation, 1–2 emojis. "
        "No movie title, year, actor names, no hashtags, do not reveal the ending;\n"
        "- \"heshteglar\": exactly 5 popular hashtags that fit (genre, mood, theme; Uzbek and English), no title or actors;\n"
        "- \"turi\": \"anime\" if this is a Japanese anime, otherwise \"kino\";\n"
        + GENRE_RULES
        + ("\nThis is another version: choose a different angle and different moments than the obvious ones." if variant else "")
        + (MEN_PLAN if style == "men" else "")
    )


def plan_text(plan, style=""):
    if style == "men":
        steps = "\n".join(f"  {i + 1}) {x.get('voqea', '')}" for i, x in enumerate(plan.get("zarbalar") or []))
        return (f"Hikoyachi («men»): {plan.get('qahramon', '')}\nIstagi: {plan.get('istagi', '')}\n"
                f"Voqea bosqichlari:\n{steps}\nKutilmagan sabab (oxirida aytiladi): {plan.get('sir', '')}")
    z = "\n".join(f"  {i + 1}) {x.get('voqea', '')} — SHU YERDA UZILADI: {x.get('uzilish', '')}"
                  for i, x in enumerate(plan.get("zarbalar") or []))
    return (f"Qahramon: {plan.get('qahramon', '')}\nOldingi hayoti: {plan.get('oldingi_hayoti', '')}\n"
            f"Burilish: {plan.get('burilish', '')}\nIstagi: {plan.get('istagi', '')}\nTo‘siq: {plan.get('tosiq', '')}\n"
            f"Xavf: {plan.get('xavf', '')}\nSir (faqat shama qilinadi): {plan.get('sir', '')}\nZarbalar:\n{z}\n"
            f"Oxirgi savol: {plan.get('savol', '')}")


STORY_RULES = (
    "- It is ONE continuous story about ONE hero. Every sentence must follow from the previous one (cause, consequence, "
    "contrast, or a sudden discovery). If two neighbouring sentences could be swapped, the text is bad.\n"
    "- Sentence 1 (at most 12 words) is a hook: the strangest or most dangerous thing in the hero's situation. Never a "
    "description of a place, never «Bu kinoda», «Bir bor ekan».\n"
    "- Then 2–3 short sentences: who the hero is (name and who he is), how he lived, what he wants.\n"
    "- Then the turning point, then the gripping moments one after another. Tell each through a concrete action or detail "
    "and break it off before the outcome.\n"
    "- The last 1–2 sentences are the cliffhanger: the viewer must want to open the movie right now. Never reveal the ending.\n"
    "- Forbidden: general sentences without an event («kelajak haqida o‘ylashadi», «vaqtni chog‘ qilishadi», «muhim xabarni "
    "yetkazadi», «jiddiy mavzuda gaplashishadi», «hayratda qoladi»). If something is important, SAY what it is.\n"
    "- Forbidden: listing scenes, introducing people who do not matter for this story, more than 3 names.\n"
    "- Forbidden: empty mystery words instead of facts («sirli», «xavfli rejalar», «hayotini ostin-ustun qiladigan xabar», "
    "«qo‘rqinchli sirlar», «shafqatsiz sinovlar»). Give the fact itself, hide only the outcome.\n"
    "- The last sentence is not a general question («yengib o‘ta oladimi?»), but a concrete event broken off half-way.\n"
    "- If the plot touches adult topics, name them tactfully in one neutral word, without details; never mention nudity or anything sexual about school-age characters.\n"
    "- Natural spoken Uzbek as a good storyteller would say it to a friend; present tense; -moqda forms are too bookish. "
    "Write o‘ and g‘ with the ‘ sign. No greetings, no emojis, no advertising («albatta ko‘ring»).\n"
    "- Do not mention any movie title.\n")


# «Men uslubi» (egasi yuborgan bankomat haqidagi namuna, 2026-12-30): qahramon o'zi aytib beradi, bitta tugal voqea
MEN_SEC = 80   # shu uslubdagi matn uzunligi (soniya): namuna 66 s, ~125 so'z

MEN_PLAN = (
    "\nIMPORTANT: this teaser is told by the hero in the first person («men») and covers only ONE complete episode of the movie, "
    "not the whole plot. Choose the most unusual episode that a stranger understands without knowing the movie: something "
    "strange happens to the hero, it grows step by step, more and more people or trouble get involved, and it has a concrete, "
    "surprising cause or twist. So here \"zarbalar\" is 5–7 consecutive steps of this one episode, each the result of the "
    "previous one, and \"sir\" is the exact cause or twist of the episode (in this style it IS told at the end). The episode must "
    "not be the ending of the movie.\n")

MEN_RULES = (
    "- The hero tells it himself, in the first person: «men», «menga», «do‘stim»; never call the hero by name or «u». Other people "
    "are named by who they are («do‘stim», «ikki nafar texnik»), not by names.\n"
    "- Past tense: «ketmoqchi edim», «hayratda qoldim», «qo‘ng‘iroq qildim».\n"
    "- It is ONE episode, told strictly step by step: every sentence is the result of the previous one. Link them with simple words: "
    "«keyin», «shunda», «lekin», «chunki», «bir necha daqiqadayoq».\n"
    "- Sentence 1 starts right in the middle of the event, with the strange thing that happens to the hero. No introduction, no "
    "«mening ismim», no description of life before.\n"
    "- Every step is bigger than the previous one: first only the hero, then a friend, then everybody.\n"
    "- One short reaction of the hero is allowed at two places at most («Butunlay hayratda qoldim»).\n"
    "- Then the twist: a sentence such as «Ammo hech kim kutmagan edi:» followed by the concrete fact, and 2–4 sentences that say "
    "exactly how it happened. The last sentence is the most surprising concrete fact, or an event broken off at its peak. Never "
    "a question, a moral, a comment or advertising. Never reveal the ending of the movie.\n"
    "- Simple spoken Uzbek, short sentences, facts and actions only, no empty mystery words («sirli», «shafqatsiz»). Write o‘ and "
    "g‘ with the ‘ sign. No greetings, no emojis, no movie title.\n"
    "- If the plot touches adult topics, name them tactfully in one neutral word; never mention nudity or anything sexual.\n")

MEN_NOTE = ("NOTE: the text is told by the main hero in the first person and past tense: «men» is the main hero of the movie. It "
            "covers one episode, and its cause is told at the end on purpose. Every replacement sentence must also be in the first "
            "person and past tense.\n")

# Uslub namunasi (o'ylab topilgan hikoya, hech qaysi kinodan emas)
MEN_EXAMPLE = (
    "Liftga endigina kirgan edim, tugmalar orasida yo‘q qavat yonib turganini ko‘rdim.\n"
    "Binomiz to‘qqiz qavatli, tugmada esa o‘n uch deb yozilgan edi.\n"
    "Qiziqib, o‘sha tugmani bosdim.\n"
    "Eshik ochilganda qarshimda xuddi o‘zimizning yo‘lak turardi, faqat hamma eshiklar ochiq edi.\n"
    "Birinchi xonaga kirib, stol ustida bir quti pul topdim.\n"
    "Pulni oldim-u, pastga tushib, qo‘shnimga aytdim.\n"
    "U gapimga ishonmadi, lekin pulni ko‘rib, darhol liftga yugurdi.\n"
    "Yarim soat ichida butun bino lift oldida navbatga turdi.\n"
    "Har kim yuqoridan bir quti pul olib tushardi.\n"
    "Kechqurun esa eshigimni politsiya taqillatdi.\n"
    "Ammo hech kim kutmagan edi: binoda hech qanday o‘n uchinchi qavat yo‘q ekan.\n"
    "Usta liftni tuzatayotib, simlarni adashtirib ulagan.\n"
    "Shu sababli lift bizni qo‘shni binoga olib chiqqan.\n"
    "Biz esa kun bo‘yi bankning omborini bo‘shatgan ekanmiz.")


def story_prompt(plan, lo, hi, style=""):
    if style == "men":
        return (
            "You are the best Uzbek storyteller for Instagram Reels. Write a voice-over in which the hero of a movie tells one "
            "episode as if it happened to him. Goal: nobody can stop listening before the end.\n\nPLAN:\n" + plan_text(plan, style)
            + "\n\nRULES:\n" + MEN_RULES + f"- {lo}–{hi} words in total, sentences of 3–14 words; one array item = one sentence.\n"
            "- Use only the facts of the plan; do not invent events.\n\nA GOOD example of the style (another story; never copy its "
            "events or phrases):\n" + MEN_EXAMPLE)
    return (
        "You are the best Uzbek storyteller for Instagram Reels. Write the voice-over of a movie teaser from the plan below. "
        "Goal: whoever hears it badly wants to watch the movie.\n\nPLAN:\n" + plan_text(plan) + "\n\nRULES:\n" + STORY_RULES
        + f"- {lo}–{hi} words in total, sentences of 4–15 words; one array item = one sentence.\n"
        "- Use only the facts of the plan; do not invent events.\n\n"
        "Two GOOD examples of the style (other stories; never copy their events, names or phrases). Notice: short sentences, every one a fact or an action, no empty adjectives, broken off at the peak:\n\nA)\n" + GOOD_EXAMPLE_2 + "\n\nB)\n" + GOOD_EXAMPLE
        + "\n\nBAD example (a list of unconnected scenes; never write like this):\n" + BAD_EXAMPLE)


def edit_prompt(plan, sentences, words, lo, hi, style=""):
    size = ""
    if words < lo:
        size = (f"The text has only {words} words, it needs {lo}–{hi}: enrich the gripping moments with details from the "
                "plan, do not add new scenes. ")
    elif words > hi:
        size = f"The text has {words} words, the limit is {hi}: cut the weakest sentences. "
    found = lint(sentences, style)
    size += ("These problems were found for sure, fix every one of them: " + "; ".join(found) + ". ") if found else ""
    return (
        "You are a strict editor of Uzbek movie teasers. Below are the plan and a draft voice-over. Imagine a person who knows "
        "nothing about the movie and is ready to scroll away. Check every sentence:\n" + (MEN_RULES if style == "men" else STORY_RULES)
        + "- Every fact must agree with the plan. Grammar and word choice must be natural Uzbek.\n\n"
        "PLAN:\n" + plan_text(plan, style) + "\n\nDRAFT:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(sentences))
        + "\n\nGive \"kamchiliklar\" — the concrete problems found (in Uzbek); \"ball\" — an honest score 1–10 for how badly a "
        "stranger would want to watch the movie after this text; \"jumlalar\" — the FULL improved text, one sentence per item, "
        f"with all the problems fixed. {size}The final text must have {lo}–{hi} words.")


def fact_prompt(sentences, plot, moments, duration, style=""):
    return (
        (MEN_NOTE if style == "men" else "") +
        "You are a fact checker. Below is a teaser text for a movie and everything known about the movie. Find the sentences "
        "that contain an INVENTED concrete fact: an object, event, person, relationship, profession, amount or action that is "
        "neither in the sources nor directly follows from them. Emotions, tone and an unfinished ending are fine.\n\nSOURCES:\n"
        + (f"Plot from an encyclopedia:\n{plot['matn']}\n\n" if plot else "")
        + "Moments heard in the movie:\n" + moment_lines(teaser_moments(moments, duration))
        + "\n\nTEXT:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(sentences))
        + "\n\nFor every such sentence: \"n\" — its number, \"sabab\" — what is invented (in Uzbek), \"tuzatish\" — a replacement "
        "sentence in Uzbek in the same lively style that uses only real facts from the sources and fits between its neighbours "
        "(empty string if the sentence should simply be removed). If the LAST sentence is wrong, replace it with a real event of the "
        "movie broken off half-way. Never reveal the ending. A replacement must never mention nudity, undressing or anything sexual. Everything correct — an empty list.")


def visual_prompt(sentences, plan, moments, duration, style=""):
    z = "\n".join(f"{x.get('vaqt', '')} — {x.get('voqea', '')}" for x in plan.get("zarbalar") or [])
    return (
        (MEN_NOTE + f"The hero is: {plan.get('qahramon', '')}.\n" if style == "men" else "") +
        "A voice-over will be illustrated with pieces of the movie. For EVERY numbered sentence choose the part of the movie "
        "that shows best what is being said (the same characters, the same event); for general sentences choose a dramatic "
        "scene with the main hero. Different sentences should use different places; consecutive sentences about one event may "
        "use neighbouring places. Never choose opening titles or anything after "
        f"{fmt_ts(duration * 0.8)}.\nSentences:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(sentences))
        + f"\n\nKey moments of the story:\n{z}\n\nAll moments of the movie:\n"
        + moment_lines(teaser_moments(moments, duration))
        + "\n\nAnswer: \"n\" — the sentence number, \"boshlanish\" and \"tugash\" — movie time H:MM:SS, 10–40 seconds long.")


# Bo'sh («suv») iboralar: matnda uchrasa, muharrirga aynan ko'rsatiladi
FILLER = re.compile(r"ostin.?ustun|tubdan o.zgar|butunlay o.zgar|o.zgarib ket|chilparchin|shafqatsiz|sirli|qo.rqinchli sir|"
                    r"xavf ostida qol|xavf ostiga qo|og.ir vaziyat|qiyin vaziyat|boshqa o.zan|o.ringa kir|g.aroyib munosabat|"
                    r"muhim xabar|jiddiy mavzu|kelajak haqida|orzulari haqida o.yla|qanday qilib|sinovlarni|abadiy|"
                    r"kutilmagan voqea|hammasi o.zgar|moqda(?:lar)?\b", re.I)


# Yalang'ochlik va behayo gaplar matnda bo'lmaydi (Instagram qoidasi; qahramon maktab o'quvchisi bo'lishi ham mumkin)
INDECENT = re.compile(r"yechin|yalang.och|kiyim\w*ini (?:olib|tortib|yech)|porno|erotik|jinsiy|shahvoniy|behayo|to.shak|striptiz", re.I)


def decent(sentences):
    """Behayo gaplarni olib tashlaydi."""
    return [t for t in sentences if not INDECENT.search(t)]


def lint(sentences, style=""):
    """Bo'sh gaplar va bo'sh tugash: muharrirga aniq ko'rsatma ro'yxati."""
    res = [f"{i + 1}-gap bo'sh ibora bilan yozilgan («{m.group(0)}»): o'rniga aniq harakat yoki fakt yoz, bo'lmasa gapni o'chir"
           for i, t in enumerate(sentences) for m in [FILLER.search(t)] if m]
    res += [f"{i + 1}-gapda behayo narsa bor («{m.group(0)}»): uni butunlay boshqa voqeaga almashtir"
            for i, t in enumerate(sentences) for m in [INDECENT.search(t)] if m]
    if sentences:
        e = sentences[-1]
        if e.rstrip().endswith("?") or style != "men" and re.search(r"o.ylay|o.yla[bn]|bilmay|qutul|erish|omon", e, re.I):
            res.append("oxirgi gap umumiy savol yoki o'y bilan tugagan: aniq bir voqeaning o'rtasida uzilsin "
                       "(kim nima qildi, nima ko'rdi yoki nima eshitdi) va natijasi aytilmasin")
    return res


def count_words(sentences):
    return sum(len(t.split()) for t in sentences)


def _sentences(d):
    return [re.sub(r"^\s*\d+[.)]\s*", "", re.sub(r"\s+", " ", str(t))).strip() for t in d.get("jumlalar") or []
            if re.search(r"\w", str(t))]


class Gemini:
    def __init__(self, key, models=None):
        self.key = key
        self.models = [m.strip() for m in (models or DEFAULT_MODELS).split(",") if m.strip()]
        self.last_good = None
        self.dead = {}

    def _st(self):
        """Joriy mijozning o'z kaliti holati, bo'lmasa — serverning kaliti (self)."""
        return kalit.own() or self

    def _headers(self):
        return {"x-goog-api-key": self._st().key}

    def _order(self):
        now, st = time.time(), self._st()
        order = [m for m in self.models if st.dead.get(m, 0) <= now] or list(self.models)
        if st.last_good in order:
            order.remove(st.last_good)
            order.insert(0, st.last_good)
        return order

    async def upload(self, session, path, mime="audio/mpeg"):
        size = os.path.getsize(path)
        h = dict(self._headers())
        h.update({
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(size),
            "X-Goog-Upload-Header-Content-Type": mime,
        })
        async with session.post(f"{BASE}/upload/v1beta/files", headers=h,
                                json={"file": {"display_name": os.path.basename(path)}},
                                timeout=aiohttp.ClientTimeout(total=120)) as r:
            if r.status != 200:
                raise GeminiError(r.status, "yuklash boshlanmadi: " + (await r.text())[:300])
            url = r.headers.get("X-Goog-Upload-URL")
        if not url:
            raise GeminiError(0, "yuklash manzili kelmadi")
        with open(path, "rb") as f:  # diskdan oqim bilan yuboriladi — xotiraga to'liq o'qilmaydi
            async with session.post(url, data=f, headers={
                "Content-Length": str(size), "X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize",
            }, timeout=aiohttp.ClientTimeout(total=900)) as r:
                if r.status != 200:
                    raise GeminiError(r.status, "fayl yuklanmadi: " + (await r.text())[:300])
                info = (await r.json(content_type=None)).get("file") or {}
        name = info.get("name")
        for _ in range(150):
            st = info.get("state")
            if st == "ACTIVE" or (st is None and info.get("uri")):
                return info
            if st == "FAILED":
                raise GeminiError(0, "Gemini faylni o‘qiy olmadi")
            await asyncio.sleep(2)
            async with session.get(f"{BASE}/v1beta/{name}", headers=self._headers(),
                                   timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status == 200:
                    info = await r.json(content_type=None)
        raise GeminiError(0, "Gemini faylni tayyorlashga ulgurmadi")

    async def delete(self, session, name):
        try:
            async with session.delete(f"{BASE}/v1beta/{name}", headers=self._headers(),
                                      timeout=aiohttp.ClientTimeout(total=30)):
                pass
        except Exception:
            pass

    async def _call(self, session, model, parts, schema, temperature, timeout):
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
            "safetySettings": SAFETY,
        }
        if schema:
            body["generationConfig"]["responseSchema"] = schema
        async with session.post(f"{BASE}/v1beta/models/{model}:generateContent", headers=self._headers(),
                                json=body, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            txt = await r.text()
            if r.status != 200:
                retry, per_day = _err_details(txt)
                raise GeminiError(r.status, re.sub(r"\s+", " ", txt)[:300], retry_after=retry, per_day=per_day)
        j = json.loads(txt)
        cands = j.get("candidates") or []
        if not cands:
            fb = (j.get("promptFeedback") or {}).get("blockReason")
            raise GeminiError(0, f"javob yo‘q ({fb or 'noma’lum'})")
        cand = cands[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
        if not text.strip():
            raise GeminiError(0, f"javob bo‘sh ({cand.get('finishReason')})")
        return text

    async def generate_json(self, session, parts, schema, temperature=0.7, timeout=480, prefer_strong=False,
                            budget=900, max_wait=None, light=False):
        """Modellarni navbat bilan sinaydi. Hammasi band bo'lsa (429/503) — darrov xato bermaydi: kutib (Google
        aytgan vaqtcha yoki 30–120 s), yana urinadi; jami max_wait soniyagacha."""
        max_wait = WAIT_MAX if max_wait is None else max_wait
        waited, rnd = 0.0, 0
        while True:
            try:
                return await self._round(session, parts, schema, temperature, timeout, prefer_strong, budget, light)
            except GeminiError as e:
                if not e.retryable or waited >= max_wait:
                    raise
                rnd += 1
                delay = min(max(e.retry_after or 0.0, 30.0 * rnd), 120.0, max_wait - waited)
                log.info("gemini: hamma modellar band — %.0fs kutamiz (%d-marta)", delay, rnd)
                cb = NOTIFY.get()
                if cb:
                    try:
                        cb(f"⏳ Gemini (Google) hozir band. {max(1, round(delay))} soniyadan keyin o‘zim yana urinaman "
                           f"({rnd}-marta)…")
                    except Exception:
                        pass
                await asyncio.sleep(delay)
                waited += delay

    async def _round(self, session, parts, schema, temperature, timeout, prefer_strong, budget, light=False):
        """Bitta aylana: har modelni bir marta (prefer_strong bo'lsa — kuchlilarni 20 s dan keyin yana bir marta)."""
        errors = []
        order = self._order()
        if prefer_strong:
            strong = [m for m in order if "lite" not in m]
            lite = [m for m in order if "lite" in m]
            plan = strong + ["…"] + strong + lite
        elif light:   # mayda ish: kuchli modellarning kunlik bepul limiti hikoya matni uchun saqlanadi
            plan = [m for m in order if "lite" in m] + [m for m in order if "lite" not in m]
        else:
            plan = order
        t_start = time.time()
        tried_busy = set()
        busy = hard = day = 0
        retry_after = None
        for model in plan:
            if model == "…":
                if not tried_busy or time.time() - t_start > budget * 0.6:
                    continue
                await asyncio.sleep(20)
                continue
            if prefer_strong and model in tried_busy and time.time() - t_start > budget * 0.6:
                continue
            t0 = time.time()
            try:
                data = _parse_json(await self._call(session, model, parts, schema, temperature, timeout))
                self._st().last_good = model
                log.info("gemini ok: %s %.0fs", model, time.time() - t0)
                return data
            except GeminiError as e:
                log.warning("gemini %s xato: %s %s", model, e.status, str(e)[:200])
                errors.append(f"{model}: {e.status} {str(e)[:120]}")
                if kalit.is_bad_key(e) or e.status in (401, 403) and "PERMISSION" not in str(e).upper():
                    hard += 1
                    break  # kalit noto'g'ri — boshqa modelni sinash befoyda
                if e.status == 404:
                    self._st().dead[model] = time.time() + 6 * 3600
                if e.status == 429 and e.per_day:
                    self._st().dead[model] = time.time() + 3600  # bu modelning kunlik limiti tugagan — bir soat tegmaymiz
                    day += 1
                elif e.status in (429, 500, 502, 503, 504):
                    tried_busy.add(model)
                    busy += 1
                    if e.retry_after:
                        retry_after = max(retry_after or 0.0, e.retry_after)
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError, KeyError) as e:
                log.warning("gemini %s: %r", model, e)
                errors.append(f"{model}: {type(e).__name__}")
                tried_busy.add(model)
                busy += 1
        all_day = day > 0 and busy == 0 and hard == 0
        raise GeminiError(0, "; ".join(errors)[-700:] or "modellar javob bermadi", retry_after=retry_after,
                          per_day=all_day, retryable=busy > 0 and hard == 0)

    async def scene_log(self, session, audio_path, mime, name, k, n, start, length):
        info = await self.upload(session, audio_path, mime)
        try:
            parts = [
                {"file_data": {"mime_type": info.get("mimeType") or mime, "file_uri": info["uri"]}},
                {"text": scene_prompt(name, k, n, start, length)},
            ]
            data = await self.generate_json(session, parts, SCENE_SCHEMA, temperature=0.3, prefer_strong=True)
        finally:
            await self.delete(session, info.get("name"))
        raw = []
        for m in data.get("lahzalar") or []:
            t = parse_ts(m.get("vaqt"))
            text = (m.get("voqea") or "").strip()
            if t is not None and text:
                try:
                    ball = max(0, min(10, int(m.get("ball") or 0)))
                except (TypeError, ValueError):
                    ball = 0
                raw.append((max(0.0, t), text, ball >= 8 if ball else bool(m.get("kuchli")), ball))
        # Ba'zan model 2-bo'lakda ham kino boshidan hisoblangan vaqtni yozadi — buni aniqlab to'g'rilaymiz
        absolute = start > 0 and raw and sum(1 for t, *_ in raw if t > length + 30) > len(raw) / 2
        res = []
        for t, text, strong, ball in raw:
            mt = t if absolute else start + t
            if start - 30 <= mt <= start + length + 30:
                res.append({"t": mt, "voqea": text, "kuchli": strong, "ball": ball})
        chars = [{"ism": str(c.get("ism", "")).strip(), "kim": str(c.get("kim", "")).strip()}
                 for c in (data.get("qahramonlar") or []) if str(c.get("ism", "")).strip()]
        return {"moments": res, "summary": str(data.get("qisqacha") or "").strip(), "characters": chars}

    async def pick_scenes(self, session, name, duration, moments, summary="", characters=None, min_len=45,
                          max_len=120, exclude=()):
        """Oddiy video uchun 3 ta eng qiziq uzluksiz sahna (eng yaxshisi birinchi)."""
        skip = min(120.0, duration * 0.05)
        limit = duration * 0.85
        parts = [{"text": scenes_prompt(name, duration, moments, summary, characters, min_len, max_len, skip, limit,
                                        exclude)}]
        data = await self.generate_json(session, parts, SCENES_SCHEMA, temperature=0.5, timeout=240, max_wait=180,
                                        prefer_strong=True)
        res = []
        for it in data.get("sahnalar") or []:
            a, b = parse_ts(it.get("boshlanish")), parse_ts(it.get("tugash"))
            if a is None or b is None:
                continue
            a = max(skip * 0.5, min(a, duration - min_len - 1))
            if b - a < min_len:
                b = a + min_len
            b = min(b, a + max_len, duration - 1)
            if b - a < min_len * 0.8:
                continue
            res.append({"start": round(a, 2), "end": round(b, 2), "nima": str(it.get("nima") or "").strip(),
                        "izoh": str(it.get("izoh") or "").strip(),
                        "heshteglar": [str(x) for x in it.get("heshteglar") or []]})
        return res

    async def detect_kind(self, session, title, filename=""):
        """Nom va fayl nomiga qarab «anime» yoki «kino» (kod savoli va tavsif uchun)."""
        prompt = (f"Title: «{title}». File name: «{filename}».\n"
                  "Is this a Japanese anime (series or film)? Answer turi = \"anime\" if it is, otherwise \"kino\" "
                  "(live action or non-Japanese cartoons). If unsure, answer \"kino\".")
        data = await self.generate_json(session, [{"text": prompt}], KIND_SCHEMA, temperature=0.0, timeout=20, light=True,
                                        budget=40, max_wait=0)
        return data.get("turi")

    async def detect_genre(self, session, title, text):
        """Hikoya janri va qo'shiq kayfiyatini aniqlaydi. Qaytaradi (janrlar ro'yxati, kayfiyat)."""
        prompt = ((f"Title: «{title}».\n" if title else "")
                  + f"Story / narration:\n{(text or '')[:6000]}\n\n"
                  "Determine the genre of this story to choose fitting background music for a short video about it. "
                  "If you know this title, use what you know about it. Answer in Uzbek where text is asked:\n"
                  + GENRE_RULES)
        data = await self.generate_json(session, [{"text": prompt}], GENRE_SCHEMA, temperature=0.2, timeout=90, light=True,
                                        max_wait=45)
        genres = [g for g in (data.get("janr") or []) if g in GENRES]
        return list(dict.fromkeys(genres))[:3], str(data.get("kayfiyat") or "").strip()[:60]

    async def pick_visuals(self, session, text, plan, moments, duration, max_wait=60, style=""):
        """Har gapga kinoning mos joyi: {gap raqami (0 dan): {"boshlanish", "tugash"}}. Ishlamasa — bo'sh."""
        try:
            d = await self.generate_json(session, [{"text": visual_prompt(text, plan, moments, duration, style)}], VISUAL_SCHEMA,
                                         temperature=0.2, timeout=60, light=True, max_wait=max_wait)
            return {int(x["n"]) - 1: x for x in d.get("kadrlar") or [] if str(x.get("n") or "").isdigit()}
        except (GeminiError, asyncio.TimeoutError) as e:
            log.warning("kadrlar tanlanmadi: %r", e)
            return {}

    async def about(self, session, name, text, summary=""):
        """Foydalanuvchining o'z ssenariysi uchun: Instagram izohi, heshteglar, turi, janri va qo'shiq kayfiyati."""
        prompt = ("Quyida kino/anime haqidagi qisqa Instagram video uchun diktor matni. JSON qaytar:\n"
                  "izoh — o'zbek (lotin) tilida 1-2 gapli qiziqtiruvchi tavsif: yakunini ochma, kino nomini yozma;\n"
                  "heshteglar — mavzuga mos 5 ta heshteg; turi — kino yoki anime; janr — 1-3 ta janr (o'zbekcha), "
                  "asosiysi birinchi; kayfiyat — mos qo'shiq kayfiyati, 2-4 so'z.\n\n"
                  f"Nomi: {name}\nMazmuni: {(summary or '')[:1500]}\nDiktor matni:\n" + "\n".join(text))
        arr = {"type": "ARRAY", "items": {"type": "STRING"}}
        schema = {"type": "OBJECT", "properties": {
            "izoh": {"type": "STRING"}, "heshteglar": arr, "turi": {"type": "STRING", "enum": ["kino", "anime"]},
            "janr": {"type": "ARRAY", "items": {"type": "STRING", "enum": GENRES}}, "kayfiyat": {"type": "STRING"}},
            "required": ["izoh", "heshteglar", "turi", "janr", "kayfiyat"]}
        return await self.generate_json(session, [{"text": prompt}], schema, temperature=0.4, timeout=60, light=True,
                                        max_wait=60)

    async def write_script(self, session, name, duration, moments, variant=0, target_sec=120, summary="",
                           characters=None, style=""):
        """Qiziqtiruvchi matn: 1) hikoya rejasi, 2) reja bo'yicha matn, 3) muharrir tekshirib tuzatadi (1–2 marta),
        4) har gapga kadr tanlanadi. Qaytaradi: {"nomi", "jumlalar": [{matn, boshlanish, tugash}], "izoh", ...}."""
        lo, hi = script_words(min(target_sec, MEN_SEC) if style == "men" else target_sec)
        plot = await syujet.find(self, session, name, duration, moments, summary, characters)

        async def ask(prompt, schema, temp, **k):
            return await self.generate_json(session, [{"text": prompt}], schema, temperature=temp, timeout=80, **k)

        plan = await ask(plan_prompt(name, duration, moments, variant, summary, characters, plot, style), PLAN_SCHEMA,
                         0.9 if variant else 0.5, prefer_strong=True)
        log.info("reja: %s", re.sub(r"\s+", " ", plan_text(plan, style))[:1500])
        text = _sentences(await ask(story_prompt(plan, lo, hi, style), STORY_SCHEMA, 0.9, prefer_strong=True))

        model = self._st().last_good or ""

        def miss(x):
            w = count_words(x)
            return max(0, lo - w, w - hi)

        for rnd in range(4):
            try:
                d = await ask(edit_prompt(plan, text, count_words(text), lo, hi, style), EDIT_SCHEMA, 0.6, prefer_strong=True,
                              max_wait=60)
            except (GeminiError, asyncio.TimeoutError) as e:
                log.warning("muharrir ishlamadi: %r", e)
                break
            better, ball = _sentences(d), int(d.get("ball") or 0)
            log.info("muharrir %d: ball %d, %d → %d so'z; %s", rnd + 1, ball, count_words(text), count_words(better),
                     "; ".join(str(x) for x in d.get("kamchiliklar") or [])[:400])
            cost = lambda x: miss(x) / 12 + len(lint(x, style))   # noqa: E731 — uzunlik xatosi + bo'sh gaplar soni
            if len(better) >= 6 and (cost(better) <= cost(text) or rnd == 0 and miss(better) <= 15):
                text = better
            if not miss(text) and not lint(text, style) and (rnd >= 1 or ball >= 9):
                break
        if len(text) < 2:
            raise GeminiError(0, "matn chiqmadi", retryable=True)
        for _ in range(2):   # o'ylab topilgan faktlar: tuzatiladi yoki o'chiriladi
            try:
                d = await ask(fact_prompt(text, plot, moments, duration, style), FACT_SCHEMA, 0.2, prefer_strong=True,
                              max_wait=60)
            except (GeminiError, asyncio.TimeoutError) as e:
                log.warning("faktlar tekshirilmadi: %r", e)
                break
            fix = {int(x["n"]) - 1: x for x in d.get("xatolar") or [] if str(x.get("n") or "").isdigit()}
            fix = {i: x for i, x in fix.items() if 0 <= i < len(text)}
            log.info("faktlar: %d ta xato; %s", len(fix), "; ".join(f"{i + 1}) {x.get('sabab')} → {x.get('tuzatish')}"
                                                                    for i, x in fix.items())[:900])
            if not fix:
                break
            new = [(str(fix[i].get("tuzatish") or "").strip() if i in fix else t) for i, t in enumerate(text)]
            new = [t for t in new if t]
            if len(new) < 6:
                break
            text = new
        clean = decent(text)
        if len(clean) < len(text):
            log.info("behayo gaplar olib tashlandi: %d ta", len(text) - len(clean))
            text = clean
        if len(text) < 2:
            raise GeminiError(0, "matn chiqmadi", retryable=True)
        times = await self.pick_visuals(session, text, plan, moments, duration, style=style)
        spare = [z.get("vaqt") for z in plan.get("zarbalar") or []] or ["0:05:00"]
        out = []
        for i, t in enumerate(text):
            x = times.get(i)
            if not x:   # reja lahzalari bo'yicha tartib bilan
                a = parse_ts(spare[min(len(spare) - 1, i * len(spare) // len(text))]) or duration * 0.1
                x = {"boshlanish": fmt_ts(a), "tugash": fmt_ts(a + 30)}
            out.append({"matn": t, "boshlanish": x["boshlanish"], "tugash": x["tugash"]})
        return {**{k: plan.get(k) for k in ("nomi", "izoh", "heshteglar", "turi", "janr", "kayfiyat")}, "jumlalar": out, "model": model,
                "qahramon": plan.get("qahramon") or ""}


KIND_SCHEMA = {
    "type": "OBJECT",
    "properties": {"turi": {"type": "STRING", "enum": ["kino", "anime"]}},
    "required": ["turi"],
}

SCENES_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "sahnalar": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "boshlanish": {"type": "STRING"},
                    "tugash": {"type": "STRING"},
                    "nima": {"type": "STRING"},
                    "izoh": {"type": "STRING"},
                    "heshteglar": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["boshlanish", "tugash", "nima", "izoh", "heshteglar"],
            },
        }
    },
    "required": ["sahnalar"],
}


def scenes_prompt(name, duration, moments, summary="", characters=None, min_len=45, max_len=120, skip_start=120.0,
                  limit_end=None, exclude=()):
    lines = moment_lines(moments)
    chars = "\n".join(f"- {c['ism']}: {c['kim']}" for c in (characters or [])[:25])
    limit_end = limit_end or duration * 0.85
    used = "".join(f"\n- {fmt_ts(a)} – {fmt_ts(b)}" for a, b in exclude)
    return (
        "You pick scenes from a movie for viral Uzbek Instagram Reels movie clips.\n"
        f"Movie: «{name}», length {fmt_ts(duration)}.\n"
        + (f"Summary of the movie:\n{summary}\n" if summary else "")
        + (f"Main characters:\n{chars}\n" if chars else "")
        + "Key moments of the movie with timestamps (movie time):\n"
        f"{lines}\n\n"
        "The clip is ONE continuous piece of the movie, shown as it is with its original sound (dialogue and "
        "effects), only quiet background music is added. Choose the 3 best different scenes for such a clip, the "
        "best first.\n"
        "Rules:\n"
        f"- Each scene is continuous and {min_len}–{max_len} seconds long; choose the natural length of the scene.\n"
        "- It must grip a viewer who has never seen the movie and be understandable on its own: a clear situation "
        "with tension — a chase, a fight, a scary moment, a sharp confrontation, an emotional or funny dialogue, a "
        "shocking discovery. Choose around the moments with the highest score (n/10) and marked [KUCHLI]; "
        "the peak of the scene must be inside the clip.\n"
        "- Start right before the action or conversation begins, never in the middle of a sentence; end at a natural "
        "point, ideally a cliffhanger that makes people want to watch the movie.\n"
        f"- Only from {fmt_ts(skip_start)} to {fmt_ts(limit_end)}: no logos or credits, and never reveal the ending "
        "or the final twist.\n"
        "- No scenes with sex or nudity, and no extremely gory scenes (Instagram rules).\n"
        "- The 3 scenes must not overlap each other"
        + (" or these already used parts:" + used if used else "")
        + ".\n"
        "For each scene give \"boshlanish\" and \"tugash\" (H:MM:SS, movie time), \"nima\" — 1 sentence in Uzbek "
        "(Latin script): what happens in it. \"izoh\" — the Instagram caption in Uzbek for this clip: 2–3 short "
        "sentences with a bit of information about the movie (who the hero is, what situation or conflict), "
        "intriguing, 1–2 fitting emojis allowed. The caption must NOT contain the movie title, the year, actor names "
        "or anything that reveals which movie it is; do not reveal the ending; no hashtags in it. \"heshteglar\" — "
        "exactly 5 popular hashtags that fit this clip (genre, mood, what happens), in Uzbek and English; no movie "
        "title, actors or year."
    )


REFINE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"boshlanish": {"type": "NUMBER"}, "tugash": {"type": "NUMBER"}},
    "required": ["boshlanish", "tugash"],
}


async def refine_scene(gem, session, audio_path, name, offset, what, min_len=45, max_len=120):
    """Sahna atrofidagi ovozni eshitib, uning aniq boshlanishi va oxirini topadi (soniya, shu fayl boshidan)."""
    info = await gem.upload(session, audio_path, "audio/mpeg")
    try:
        prompt = (
            f"This audio is a part of the movie «{name}» (it starts at movie time {fmt_ts(offset)}). "
            f"It contains this scene: «{what}».\n"
            "We cut this scene out as one continuous Instagram clip with its original sound. Find exactly:\n"
            "- \"boshlanish\": where the scene should start — right before its first line or before the action "
            "starts, never in the middle of a sentence or a word;\n"
            "- \"tugash\": where it should end — right after a line ends or after a strong dramatic moment "
            "(a cliffhanger is great), never in the middle of a sentence.\n"
            f"The clip must be {min_len}–{max_len} seconds long. Give both times in seconds from the start of THIS "
            "audio file (0.1 s precision)."
        )
        parts = [{"file_data": {"mime_type": info.get("mimeType") or "audio/mpeg", "file_uri": info["uri"]}},
                 {"text": prompt}]
        data = await gem.generate_json(session, parts, REFINE_SCHEMA, temperature=0.1, timeout=180, max_wait=60, light=True)
    finally:
        await gem.delete(session, info.get("name"))
    try:
        a, b = float(data.get("boshlanish")), float(data.get("tugash"))
    except (TypeError, ValueError):
        return None
    return (a, b) if b > a >= 0 else None


ALIGN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "boshlanishlar": {
            "type": "ARRAY",
            "items": {"type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "t": {"type": "NUMBER"}},
                      "required": ["n", "t"]},
        }
    },
    "required": ["boshlanishlar"],
}


async def align_voice(gem, session, audio_path, sentences):
    """Diktor yozuvida har bir gap necha soniyada boshlanishini Gemini'dan so'raydi. Qaytaradi: {raqam: soniya}."""
    info = await gem.upload(session, audio_path, "audio/mpeg")
    try:
        numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(sentences))
        prompt = ("This is a recording of a narrator reading the following numbered Uzbek sentences (the narrator may "
                  "change a few words):\n" + numbered + "\n\nFor every sentence give \"n\" (its number) and \"t\" — "
                  "the time in seconds from the start of the recording (0.1 s precision) when the narrator starts "
                  "saying it. Listen carefully; times must increase. Skip a sentence only if it was not read at all.")
        parts = [{"file_data": {"mime_type": info.get("mimeType") or "audio/mpeg", "file_uri": info["uri"]}},
                 {"text": prompt}]
        data = await gem.generate_json(session, parts, ALIGN_SCHEMA, temperature=0.0, timeout=120, max_wait=60, light=True)
    finally:
        await gem.delete(session, info.get("name"))
    res = {}
    for it in data.get("boshlanishlar") or []:
        try:
            n, t = int(it.get("n")), float(it.get("t"))
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(sentences) and t >= 0:
            res[n - 1] = t
    return res
