# Oʻzbekcha Mangalar — sayt + Telegram bot

Manga, manhva va manhualarni oʻzbek tilida oʻqish sayti. Ichida:

- **Sayt:** bosh sahifa (karusel, mashhur asarlar, videolar, so‘nggi yangilanishlar, reytinglar, tanlov), katalog va qidiruv, asar sahifasi (boblar, baho, izohlar, saqlash), o‘qish oynasi (sahifalar ketma-ket, joyni eslab qoladi), saqlanganlar, videolar.
- **Tanga tizimi:** 6 ta paket, qulflangan boblarni tanga bilan ochish. Ochilgan bob doimiy qoladi.
- **Avtomatik to‘lov:** har buyurtmaga noyob summa (masalan, 50 137 so‘m). Bank xabari kelganda sayt summani tanib, tangani o‘zi qo‘shadi.
- **Telegram bot:** bot orqali kirish (parolsiz), Mini App, balans, to‘lov tushganda va yangi bob chiqqanda xabar.
- **Admin panel** (`/admin`): asar qo‘shish, bob yuklash (rasmlar yoki ZIP), narx belgilash, to‘lovlarni ko‘rish va qo‘lda tasdiqlash, foydalanuvchiga tanga qo‘shish yoki bloklash.

---

## 1-qadam. Telegram tayyorlash (10 daqiqa)

1. Telegram’da **@BotFather** ga yozing → `/newbot` → nom va username bering (masalan, `OzbekchaMangalarBot`). U bergan **token**ni saqlab qo‘ying.
2. **Yopiq kanal** oching (masalan, «OM rasmlar»). Botingizni shu kanalga **admin** qilib qo‘shing. Bob rasmlari shu kanalda bepul saqlanadi.
3. Kanal ID va o‘zingizning ID’ingizni bilish uchun sayt ishga tushgach botga `/id` yozing (kanal ID’si uchun kanalda biror xabarni botga forward qiling yoki @username_to_id_bot dan foydalaning).

## 2-qadam. Render’ga joylash

1. Bu papkani GitHub’ga yuklang (yangi repo).
2. Render → **New → Blueprint** → repo’ni tanlang. `render.yaml` sayt va bazani o‘zi yaratadi.
3. So‘ralgan qiymatlarni kiriting (`.env.example` da hammasi tushuntirilgan): `SITE_URL`, `BOT_TOKEN`, `ADMIN_IDS`, `STORAGE_CHAT_ID`, `PAY_CARD_NUMBER`, `PAY_CARD_OWNER`.
4. Tayyor bo‘lgach saytga kiring → «Kirish» → bot ochiladi → Start. ID’ingiz `ADMIN_IDS` da bo‘lsa, menyuda **Admin** chiqadi.

> Narx: Render Starter (~7$/oy) + Postgres basic (~6$/oy). Bepul tarifda sayt 15 daqiqada uxlab qoladi va bot ishlamay qoladi.

**O‘z domeningiz** (masalan, `ozbekchamangalar.uz`): Render → Settings → Custom Domain. Keyin `SITE_URL` ni yangilang.

**Bot menyusidagi Mini App tugmasi:** @BotFather → `/mybots` → bot → Bot Settings → Menu Button → saytingiz manzili.

## 3-qadam. Avtomatik to‘lovni ulash

Sayt kartangizga pul tushgani haqidagi **bank xabarini** olishi kerak. Xabar quyidagi manzilga yuboriladi:

```
POST https://SAYTINGIZ/api/bank-notify?secret=PAYMENT_WEBHOOK_SECRET
Body: xabar matni (yoki {"text": "..."})
```

`PAYMENT_WEBHOOK_SECRET` qiymatini Render → Environment bo‘limidan ko‘chirib oling.

**Muhim:** kartangizga **SMS-xabarnoma** ulangan bo‘lishi kerak. Ba’zi bank ilovalari (masalan, Uzum) faqat push-bildirishnoma yuboradi. Uni telefon avtomatikasi o‘qiy olmaydi. SMS keladigan Uzcard yoki Humo karta tanlang.

**iPhone (Shortcuts):**
1. «Shortcuts» → **Automation** → **+** → **Message**.
2. «Sender» — bankning SMS nomi (masalan, HUMO yoki 900). «Message Contains» — `UZS`. **Run Immediately** ni yoqing.
3. Action: **Get Contents of URL**:
   - URL: yuqoridagi manzil.
   - Method: **POST**.
   - Request Body: **JSON**, kalit `text`, qiymat **Shortcut Input → Content**.
4. Telefon internetga ulangan va yoniq tursa, har SMS’da sayt to‘lovni o‘zi tasdiqlaydi.

**Android:** «SMS Forwarder» turidagi ilova (masalan, *SMS to URL Forwarder*). Bank SMS’larini shu manzilga POST qilib yuborish sozlanadi.

**Zaxira usullar:**
- Bank xabarini botga **forward** qiling (faqat admin uchun ishlaydi).
- Yoki Admin → To‘lovlar → «Bank xabarini qo‘lda tekshirish» ga joylang.
- Yoki buyurtmani bitta tugma bilan **Tasdiqlang**.

Sayt kirim xabarlarini taniydi (Пополнение, Popolnenie, Kirim, Поступление, Perevod…). Chiqim xabarlarini (Оплата, Списание…) e’tiborsiz qoldiradi. Har bir xabar Admin → To‘lovlar jurnalida ko‘rinadi.

## Kontent qo‘shish

Admin → **+ Yangi asar**: nomi, turi, janrlari, tavsifi, muqovasi va video havolasi. Kerak bo‘lsa «karusel» va «tanlov» belgilari.

Asar sahifasida **Yangi bob yuklash**:
1. Bob raqamini va narxini kiriting (0 = bepul).
2. Sahifa rasmlarini (1.jpg, 2.jpg …) yoki ZIP faylni tanlang.
3. «Saqlaganlarga xabar yuborish» belgisini qoldiring.

## Lokal sinash (ixtiyoriy)

```
pip install -r requirements.txt
DEV_LOGIN=1 ADMIN_IDS=1 uvicorn app.main:app --reload
```
So‘ng http://localhost:8000/kirish → «Sinov uchun kirish».
