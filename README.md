# Kino-video bot

Telegram bot: kinoni yuborasiz → bot 2 daqiqagacha o‘zbekcha qiziqtiruvchi matn yozadi → siz o‘qib, ovozli xabar yuborasiz → bot sahnalarni qirqib, rang berib, ovozingiz bilan tayyor video yuboradi.

## Qanday ishlaydi

1. Kinoni botga fayl qilib yuborasiz yoki kanaldan forward qilasiz (2 GB gacha).
2. Bot kino nomini va kodini so‘raydi. Fayl izohiga `Nomi, 125` deb yozsangiz, so‘ramaydi.
3. Gemini kinoning ovozini «eshitib», qahramonlarni, qisqacha mazmunni va muhim lahzalarni vaqti bilan topadi, so‘ng kinoni ko‘rmagan odam ham tushunadigan hikoya matnini yozadi (ko‘pi bilan 2 daqiqa, kinoni to‘liq aytib bermaydi — qiziqtiradi, `/uzunlik` bilan 1–3 daqiqa).
4. Hikoya eng qiziq joyida to‘xtaydi. Oxirida bot yoki kod aytilmaydi: kod butun video davomida pastda yoziladi (har kinoda boshqa uslubda — pastda «Videodagi kod yozuvi»).
5. Siz matnni o‘qib, ovozli xabar yuborasiz. Har gapdan keyin bir lahza to‘xtasangiz, sahnalar aniqroq mos tushadi. Yoki matn tagidagi «🗣 Gemini ovozida o‘qit» tugmasini bosasiz — bot matnni o‘zi o‘qitadi (pastda «Matnni ovozga aylantirish»).
6. Bot har gapga mos sahnalarni oladi: har biri ~2 soniya, boshida tezroq almashadi, sahna almashgan joydan boshlanadi.
7. Video 4:5 bo‘ladi: 1080×1350 (720p kinodan 720×900; `FRAME_RATIO=1` — kvadrat), yengil kino rangi va vinyetka. Eng pastda «Kino kodi: 125» (anime bo‘lsa «Anime kodi: 125») — har kinoda boshqa shrift va rangda. Kino yoki animeligini Gemini o‘zi aniqlaydi, matn tagidagi «🏷 … 🔁» tugmasi bilan almashtirsa bo‘ladi.
8. Ovoz aralashtiriladi: sizning ovozingiz baland, kinoning ovozi orqada past eshitiladi, siz gapirganda yanada pasayadi. Balandlik Instagram me’yoriga (−14 LUFS) keltiriladi.
9. Tayyor videoni yuboradi. «📐 9:16» tugmasi Reels uchun vertikal variantini yasaydi.

Matnni o‘zgartirmoqchi bo‘lsangiz, yangi matnni yozib yuborasiz. «🔄 Boshqa matn» tugmasi boshqa variant yozdiradi. Yangi ovoz yuborsangiz, video qaytadan yig‘iladi.

Buyruqlar: `/start`, `/tayyor`, `/dublaj`, `/ovozla`, `/bekor`, `/musiqa`, `/janr`, `/uzunlik`, `/manga`, `/4k`, `/kod`, `/ovoz`.

## Boshqalarga pullik ochish (`/admin`)

Kod: `pullik.py`. Standart holatda bot shaxsiy: `/admin` → «🔓 Boshqalarga ochish» bosilmaguncha hech narsa o‘zgarmaydi.

- Boshqalar faqat kinodan video yasaydi: hikoya, oddiy video, Gemini ovozi, 9:16, o‘z musiqasi. Har birini panelda yoqib-o‘chirsa bo‘ladi. 4K, manga, dublaj, `/ovozla` — faqat egasiga (`OWNER_IDS`).
- 1 tayyor video = 2 jeton (botning Gemini kaliti bilan) yoki 1 jeton (mijoz o‘z kalitini ulagan bo‘lsa); `pullik.py` → `NARX_BOT`, `NARX_OZ`. Jeton kino yuborilganda band qilinadi, video yetib borganda sarflanadi, xatoda qaytadi. 9:16 va qo‘shiq almashtirish bepul.
- To‘lov: mijoz kartaga o‘tkazib chek yuboradi, admin «✅ Tasdiqlash» ni bosadi. Har ochiq buyurtmaning summasi boshqacha, takror yuborilgan chek belgilanadi.
- Panel: foydalanuvchilar, hisobot, cheklar, reklama, funksiyalar, bir vaqtdagi kinolar soni. Buyruqlar: `/karta`, `/narx`, `/sinov`, `/aloqa`, `/jeton`, `/admin_qosh`, `/admin_olish`, `/tiklash`.
- Mijoz `/kalit` bilan o‘z Gemini kalitini ulashi mumkin (`kalit.py`): uning tahlili, matni va ovozi o‘z limitidan ketadi, video 1 jeton turadi. Kalit bazada shifrlangan (shifr `BOT_TOKEN` dan; token almashsa kalitlar qayta ulanadi). `/kalit_ochir` olib tashlaydi, egasi panelda o‘chirib qo‘yishi mumkin.
- Baza egasining chatidagi «pullik_baza.json» xabarida, har kuni «zaxira_….json» nusxasi keladi.

## Matnni ovozga aylantirish (`/ovozla`)

Matnni o‘zbekcha ovozga aylantiradi — Gemini 3.8 Flash TTS (130 ta til, o‘zbek tili ham bor). Kod: `ovoz.py` (Gemini so‘rovi, raqamlar, bo‘laklash), `ovozbot.py` (Telegram qismi).

1. `/ovozla` ni bosing (yoki kino yubormasdan matn yozsangiz — bot «🗣 Shu matnni ovozga aylantirish» tugmasini taklif qiladi). Matnga **reply** qilib `/ovozla` yozsangiz — o‘sha matn o‘qitiladi; `/ovozla Salom!` — darhol.
2. Matnni yuboring — bot mp3 qaytaradi (sarlavhasida matn boshi, izohida ovoz, ohang, tezlik, davomiyligi). Uzun matnni Telegram bir necha xabarga bo‘lsa — 2 soniya kutib birlashtiriladi; `.txt` fayl ham bo‘ladi (200 KB gacha).
3. Ovoz tagidagi tugmalar: «🔁 Qayta o‘qit» (yangi variant), «🗣 Boshqa ovoz» (12 ta: 6 erkak, 6 ayol), «🎭 Ohang» (oddiy, hikoyachi, sirli, jo‘shqin, quvnoq, g‘amgin, ertakchi, rasmiy, pichirlab), «⏩ Tezlik» (0.9x–1.5x). Tanlov eslab qolinadi (qadalgan «musiqalar.json» da, `tts`).
4. Ovoz rejimi `/bekor`, «❌ Chiqish», kino (video/fayl) yoki `/manga`, `/4k` yuborilganda, yoki 1 soat jimlikdan keyin o‘chadi. Rejim yoqiq bo‘lganda yuborilgan matnlar ovozga aylanadi (hikoya matnini o‘zgartirish uchun avval `/bekor`).

Qanday ishlaydi:

- Matn tozalanadi (emoji, havola, `#`, `*` olib tashlanadi), raqamlar o‘zbekcha so‘z bilan yoziladi: «1991-yil 31-avgust» → «ming to‘qqiz yuz to‘qson birinchi yil o‘ttiz birinchi avgust», «25%» → «yigirma besh foiz», «2,5» → «ikki butun o‘ndan besh», «$100» → «yuz dollar», «5ta» → «beshta», «05.06.2020», «9:30», telefon raqamlari. Kirill yozuvidagi o‘zbekcha matnda raqamlar kirillcha yoziladi. Inglizcha va ruscha matnga tegilmaydi.
- Matn so‘zma-so‘z o‘qiladi, ohang alohida beriladi (`speech_metadata.style`). Kulgi, xo‘rsinish, pauza uchun matn ichiga inglizcha teg: `<laugh>`, `<sigh>`, `<short pause>`, `<whispers>`.
- Har matn **bitta so‘rov** (4500 belgidan uzuni bo‘laklanadi). Bepul tarifda kunlik limit kichik (har model uchun alohida), shuning uchun asosiy model limiti tugasa — `gemini-3.8-flash-lite-tts` (u ham o‘zbekchani biladi), izohda yoziladi. Band bo‘lsa (daqiqalik limit) — Google aytgan vaqtcha kutib, o‘zi yana urinadi. Kunlik limit Toshkent vaqti bilan 12:00–13:00 da yangilanadi.
- Tezlikni o‘zgartirish limitni sarflamaydi: tayyor ovoz ffmpeg bilan tezlashtiriladi (ohang o‘zgarmaydi). Balandlik −16 LUFS ga keltiriladi, mp3 160 kbit/s.
- Hikoya-video («🗣 Gemini ovozida o‘qit») va manga-video («🗣 Gemini bilan o‘qit») ham shu sozlamalar bilan o‘qitiladi (ohang «Oddiy» bo‘lsa — «Hikoyachi»); butun matn bitta so‘rovda, gaplar ovozga keyin Gemini bilan moslanadi.
- Yangi kod bilan birinchi ishga tushganda bot bitta qisqa so‘rov bilan ovozni tekshiradi (logda «Gemini ovoz sinovi ✅»), natija saqlanadi va qayta ishga tushganda takrorlanmaydi.

## Tayyor video ovozini o‘zgartirish (`/tayyor`, 2026-12-28)

Faqat egasiga. 5 daqiqagacha video yuborilsa, bot «Nima qilay?» deb so‘raydi: «🎙 Ovozini o‘zgartirish», «🔼 4K qilish», «🎬 Kino deb olib, video yasash». `/tayyor` bosib yoki «ovoz» deb izoh yozib yuborilsa — so‘ramasdan boshlaydi.

1. Gapirayotganlarning o‘z ovozi 1,18 barobar ko‘tariladi (oddiy videodagi kabi), tasvir qayta kodlanmaydi (H.264 bo‘lsa), musiqasi va orqa foni qoladi. Fondan asl gap `toza.py` bilan olib tashlanadi — ostida ikkilanib eshitilmaydi, gap orasidagi past inglizcha ham yo‘qoladi.
2. Tugmalar: «🎵 Fonini olib, qo‘shiq qo‘yish» (kutubxonadan), «🎶 O‘z musiqamni qo‘yish», «🎙 Asl ovoz», «🔼 4K qilish».
3. Kino ishi alohida saqlanadi: tayyor video yuborilganda yuklangan kino o‘chmaydi.

Oddiy videoning «🔇 Qo‘shiqsiz» varianti ham endi shunday: kino foni o‘zgarmaydi, faqat ovoz almashadi. Uzunlik chegarasi: `READY_MAX_SEC` (300).

## O‘zbekcha dublaj (`/dublaj`)

`/dublaj` ni bosib video yuboring, videoga «dublaj» deb izoh yozing yoki videoga reply qilib `/dublaj` yozing. Kod: `dublaj.py`.

1. Gemini videoni ko‘rib-eshitib personajlarni (jinsi, yoshi, xarakteri), gaplarni vaqti bilan, o‘zbekcha tarjimani va musiqa joylarini topadi. 150 MB dan katta videoning faqat ovozi yuboriladi.
2. Tarjima va tanlangan ovozlar ko‘rsatiladi. Gapni tuzatish: `3. Yangi gap`; ovozni almashtirish — personaj tugmasi.
3. «✅ Dublaj qilish» — har ovozga bitta so‘rov (gaplar orasida `<long pause>`), keyin pauzalar bo‘yicha kesiladi. Joyiga sig‘magan gap 1,4 martagacha tezlashtiriladi.
4. Tovush: faqat musiqa joylari qoladi, asl gaplar o‘chadi. Stereo videoda gap ostidagi musiqa yon kanaldan (L−R) davom ettiriladi; u yerda ham gap eshitilsa yoki video mono bo‘lsa — gap paytida asl tovush jim bo‘ladi.
5. Tasvir qayta kodlanmaydi (H.264/HEVC). O‘qilgan ovozlar 6 soat saqlanadi: tuzatishdan keyin faqat o‘zgargan ovoz qayta so‘raladi.

Sozlamalar: `DUB_MAX_SEC` (300), `DUB_MAX_VOICES` (6), `DUB_MAX_SPEED` (1.4), `DUB_UPLOAD_MB` (150).

## Video sifati

- Kino videolari (hikoya, oddiy, 9:16) katta fayllar ulangan bo‘lsa 120 MB gacha bo‘ladi: 2 daqiqalik videoda bitreyt ~2,9 → ~8 Mbit/s, qorong‘i va tez sahnalarda kvadratchalar yo‘qoladi. 49 MB dan kattasi MTProto orqali (muqova rasmi bilan) yuboriladi, izoh va tugmalar alohida xabarda keladi. MTProto ishlamasa, video avtomatik 45 MB ga siqilib, oddiy yo‘l bilan yuboriladi.
- **2027-01-02 dan tiniqlashtirish standart holatda o‘chiq** (bot 4–5 barobar tez qirqadi). Quyidagilar faqat `VIDEO_SHARPEN` ga filtr berilsa ishlaydi.
- Tiniqlashtirish (`tiniq.py`, 2026-12-27): dona (grain) kamayadi, faqat kontur va mayda detal o‘tkirlashadi. Har kadr harakati tenglashtirilgan 6 ta qo‘shni kadr bilan tozalanadi, keyin detal niqobi bo‘yicha o‘tkirlashtiriladi; tekis joylar tegilmaydi, konturdagi oq chiziq (halo) qirqiladi. Sinovda eski usulga nisbatan dona 30–45% kam, kontur kamida o‘shancha o‘tkir. Tezligi 2 yadroda sekundiga 8–12 kadr (2 daqiqalik videoga 4–6 daqiqa), yadro ko‘p bo‘lsa tezroq.
- Zaxira: OpenCV o‘rnatilmagan, server juda sekin (`TINIQ_MIN_FPS` dan past) yoki xotira kam bo‘lsa, sahna eski usulda (3×3 yadro, butun kadrga) tiniqlashtiriladi. Bot ishga tushganda buni o‘zi tekshiradi, ishlamasa egasiga yozadi.
- Tezlik (2026-12): kodlashda harakat qidiruvi soddalashtirildi (`me=dia:subme=1`), rang filtrlari bitta jadvalga birlashtirildi, `fps` filtr boshiga o‘tkazildi, x264 bitta oqimda (xotira ~40 MB kam). Sinovda sahna kodlash ~30% tezlashdi (sifati o‘zgarmadi), yakuniy ovoz aralashtirish ~28% tezlashdi (AAC endi bir marta kodlanadi).
- Musiqa almashganda 9:16 variant qayta kodlanmaydi: eski 9:16 videoning tasviri olinib, faqat ovozi almashtiriladi (daqiqalar o‘rniga soniyalar).
- Video kinoning o‘zidan sifatliroq bo‘lmaydi: 1080p kinodan 1080×1080, 720p kinodan 720×720 chiqadi.

## Videodagi kod yozuvi

Kino (yoki anime) kodi videoning pastiga butun video davomida yoziladi: «KINO KODI» kichik harflarda, raqam katta. Yozuv bachkana bo‘lmasligi uchun kino afishalaridagidek 6 ta uslub bor — har birining shrifti, rangi va bezagi boshqa:

1. **Klassik** — oq, tor shrift (Bebas Neue), yozuvning ikki yonida ingichka chiziq.
2. **Oltin** — nafis serif (DM Serif Display): kursiv yozuv, oltin rang raqam, tagida uchlari so‘nadigan chiziq.
3. **Lenta** — to‘q shaffof «tabletka» ichida oq yozuv va sarg‘ish raqam (Poppins).
4. **Muz** — keng texno shrift (Michroma), sovuq havorang, raqam tagida qavsli chiziq.
5. **Kinoteatr** — to‘q quti, chapda qizil chiziq, tor shrift (Barlow Condensed).
6. **Ramka** — klassik bosh harflar (Cinzel) ingichka ramka ichida.

Qanday almashadi:

- Har yangi kinoda navbatdagi uslub olinadi. 6 tasi bittadan ishlatilmaguncha hech biri qaytmaydi.
- 6 tasi tugagach yangi aralash tartib boshlanadi: u oldingisidan boshqacha, oldingi oxirgi uslub bilan boshlanmaydi (ketma-ket ikki video bir xil chiqmaydi) va «A dan keyin B» juftliklari takrorlanmaydi.
- Navbat chatdagi qadalgan «musiqalar.json» da (`kod_uslub`) saqlanadi — server qayta ishga tushsa ham davom etadi.
- Bitta kinoning hamma variantlarida (1:1, 9:16, oddiy video, boshqa sahna, yangi ovoz, boshqa qo‘shiq) o‘sha uslub qoladi.
- Yorug‘ sahnada ham o‘qilishi uchun yozuv atrofida yumshoq soya bor; quti/ramkasiz uslublarda kadr pasti sezilmas darajada qorayadi.
- Kod hali yozilmagan bo‘lsa, bot video yig‘ishdan oldin so‘raydi va kutadi («➡️ Kodsiz davom etish» tugmasi bilan kodsiz ham yasash mumkin).

Yozuv Pillow bilan shaffof PNG qilib chiziladi (`kodyozuv.py`) va ffmpeg `overlay` bilan qo‘yiladi — kodlash tezligiga deyarli ta’sir qilmaydi. Shriftlar `fonts/` papkasida, SIL Open Font License (litsenziyalari shu papkada).

## Qo‘shiq tanlash (janrga mos, takrorlanmaydi)

1. Gemini hikoya matnini yozayotganda kinoning janrini (1–3 ta: ujas, triller, drama, jangari, fantastika, komediya, romantik, detektiv, sarguzasht, multfilm, tarixiy) va qo‘shiq qanday kayfiyatda bo‘lishi kerakligini ham aytadi. Matn yozilmagan bo‘lsa (masalan, faqat oddiy video), janr alohida so‘raladi. Manga-videoda janr matndan aniqlanadi.
2. Har qo‘shiq qo‘shilganda Gemini uni eshitib, qaysi janrdagi kinolarga mosligini belgilaydi. Janri aniqlanmagan eski qo‘shiqlar fonda o‘zi qayta tahlil qilinadi. Noto‘g‘ri chiqsa: `/janr 3 ujas triller` (3 — `/musiqa` ro‘yxatidagi raqam).
3. Tanlash: avval janrga eng mos qo‘shiqlar olinadi, ulardan oxirgi videolarda (qo‘shiqlar soniga qarab 1–6 ta) ishlatilganlari chiqarib tashlanadi, qolganlaridan eng uzoq vaqt ishlatilmagan 3 tasi orasidan Gemini kayfiyatga eng mosini tanlaydi. Mos qo‘shiqlar hammasi yaqinda ishlatilgan bo‘lsa — yaqin janrdagisi (qo‘rqinchliga triller kabi) olinadi; umuman mos kelmaydigani (qo‘rqinchliga kulgili) qo‘yilmaydi.
4. Bitta kinoning hamma variantlarida (1:1, 9:16, oddiy video, yangi ovoz) o‘sha qo‘shiq qoladi. «🎵 Boshqa qo‘shiq» har bosishda shu kino uchun hali sinalmagan, janrga eng mos qo‘shiqni beradi; hammasi sinalgach — yana boshidan.
5. Tayyor video izohida janr va qo‘shiq ko‘rsatiladi: «🎭 Janr: ujas, triller», «🎵 Musiqa: … — qo‘rqinchli, sirli».
6. Qo‘shiq qo‘shilmasa, izohda sababi yoziladi («🔇 Qo‘shiq qo‘shilmadi: ro‘yxatda qo‘shiq yo‘q» yoki «musiqa o‘chirilgan») va «🎵 Qo‘shiq qo‘shish» tugmasi chiqadi.

### Ro‘yxat yo‘qolmasligi

Ro‘yxat bot chatidagi qadalgan «musiqalar.json» faylida turadi. Ilgari qadalgan xabar «adashsa» (boshqa xabar qadalsa, ro‘yxat pindan olinsa yoki Telegram bir lahza javob bermasa), server qayta ishga tushganda bot bo‘sh ro‘yxat bilan boshlab, eskisining ustiga bo‘sh ro‘yxat qadab qo‘yardi — qo‘shiqlar «yo‘qolardi». Endi:

- o‘qishda xato bo‘lsa, bo‘sh ro‘yxat saqlanmaydi va keyinroq yana o‘qiladi;
- qadalgan ro‘yxat topilmasa (yoki hali tiklanmagan bo‘lsa), bot chat tarixidan (MTProto, `API_ID`/`API_HASH` kerak) barcha «musiqalar.json» nusxalarini topib, qo‘shiqlarni birlashtiradi, yagona ro‘yxatni qadaydi va eskilarini pindan oladi. O‘chirilgan qo‘shiqlar qaytib qolmaydi. Bu fonda ishlaydi (bir martalik, 1–5 daqiqa); tugaganda bot «🎵 Qo‘shiqlar ro‘yxati tiklandi» deb yozadi;
- server uxlab yotganda bosilgan eski tugmalar endi xato bermaydi — tugma bajariladi.

## Kadrlarni diktor gapiga moslash

Bot kinoni **ko‘radi** (`kadr.py`): butun kinoning kalit kadrlari kichik rasm qilib olinadi. 1) Matn yozishdan oldin Gemini ovozdan yozilgan lahzalar va qahramonlarni kadrlarga qarab tuzatadi; 2) tayyor matn kino bilan solishtiriladi, kinoga zid gaplar almashtiriladi va har gapning joyi yoziladi; 3) yig‘ishda shu joydan aniq kadrlar tanlanadi, bir xil rakurs takrorlanmaydi. Jami 3 ta so‘rov. Mijoz o‘zi yozgan matn o‘zgartirilmaydi, unga faqat joy topiladi. Gemini ishlamasa, eski tartib qoladi va bot bu haqda yozadi.

## Oddiy video (ovozsiz, musiqali)

Matn tagidagi yoki tayyor video tagidagi «🎵 Oddiy video» tugmasi:

1. Gemini kinoning eng qiziq uzluksiz sahnasini tanlaydi: 45–120 soniya (uzunligini sahnaning o‘ziga qarab), oxirini oshkor qilmaydi, kino boshidagi logotiplar va oxiridagi qismdan olmaydi.
2. Sahna atrofidagi ovozni eshitib, aniq boshi va oxirini topadi: gap o‘rtasida boshlanmaydi va tugamaydi. Kesish joyi kadr almashgan, jim nuqtaga yopishtiriladi.
3. Video effektsiz: rang berilmaydi, vinyetka yo‘q, kino qanday bo‘lsa shunday (kvadrat qilib qirqiladi). Pastda «Kino kodi: 125» (yoki «Anime kodi») — uslubli yozuv.
4. Ovoz: kutubxonadan mos qo‘shiq (eng qiziq joyidan boshlanadi) doim bir xil balandlikda turadi, faqat personajlar gapirganda biroz (5 dB) pasayadi. Kinoning orqa fon ovozi (musiqasi, shovqin, portlashlar) eshitilmaydi: kinodan faqat personajlar ovozi olinadi — 5.1 kinoda markaziy kanal, stereoda markaz ajratiladi (`dialoguenhance`) — va u ham faqat gap paytida eshitiladi. Gap joylarini Silero VAD topadi (`vad.py`, `silero_vad.onnx`, MIT litsenziya). «🔇 Qo‘shiqsiz» videoda kino ovozi avvalgidek to‘liq qoladi.
5. Instagram uchun alohida tavsif shu sahnaga qarab yoziladi.

**Instagram tavsifi** (hikoya va oddiy videoda): birinchi qatorda «Kino kodi: 125» yoki «Anime kodi: 125» (kodni bot so‘raydi, `/kod 125` bilan o‘zgartiriladi), tagida kino haqida qisqa ma’lumot (nomisiz) va 5 ta heshteg. Kod videoga ham yoziladi (`CODE_ON_VIDEO=0` — faqat tavsifda). **Ovozli (hikoya) videoning oxirida** tomoshabinni qiziqtiradigan gap aytiladi: matnga «Bu kinoni ko‘rmoqchimisiz? Unda profildagi botga 125 kodini kiriting.» (animeda «Bu animeni …») gapi qo‘shiladi — o‘zingiz o‘qisangiz uni ham o‘qiysiz, «🗣 Gemini ovozida o‘qit» esa kod yozilmagan bo‘lsa avval kodni so‘raydi. Oddiy (ovozsiz) videoga qo‘shilmaydi. Sahnalar aynan ovozda o‘qilgan matnga moslanadi (kod ovoz yozilgandan keyin berilsa — keyingi ovozda aytiladi). `SPOKEN_END=0` — o‘chirish, `SPOKEN_END_TEXT_KINO` / `SPOKEN_END_TEXT_ANIME` — gap matni.

**Ovozni o‘zgartirish** (2026-12-28; 2027-01-02 dan avtomatik emas — ovoz aslicha chiqadi, faqat «🎙 Ovozni o‘zgartirish» tugmasi yoki /tayyor bilan): personajlarning o‘z ovozi 1,18 barobar (2,9 yarim ton) ko‘tariladi, gapirish tezligi va lab harakatiga mosligi saqlanadi (farqi 5 ms dan kam). Yangi ovoz yasalmaydi, Gemini ishlatilmaydi. Raqam egasi yuborgan namuna bilan o‘sha dublajning aslini solishtirib o‘lchangan. «🎙 Asl ovoz» / «🎙 Ovozni o‘zgartirish» tugmasi shu videoni ikkinchi xil ovozda qayta chiqaradi (tasvir qayta kodlanmaydi, jeton olinmaydi).

**Ostidagi asl til** (`toza.py`, 2026-12-28): o‘zbekcha dublaj tagida past eshitiladigan inglizcha (yoki ruscha) gap olib tashlanadi. Kino faylida boshqa tildagi yo‘lak ham bo‘lsa («3 tilda»), u vaqti va balandligi moslanib o‘zbekcha yo‘lakdan ayiriladi: sinovda asl tovush gap orasida −49 dB, dublaj ostida −42 dB gacha tushdi (deyarli eshitilmaydi). Bitta yo‘lakli kinoda faqat dublajdan ancha past gaplar jim qilinadi: gap orasi va boshidagi inglizcha yo‘qoladi, dublaj bilan bir vaqtda aytilgani esa juda past bo‘lib qolishi mumkin. «🔇 Qo‘shiqsiz» variantda kino foni qoladi, unda ham gap orasidagi past asl gap olib tashlanadi.

Tugmalar: «🎞 Boshqa sahna», «🎵 Boshqa qo‘shiq», «🔇 Qo‘shiqsiz», «🎶 O‘z musiqamni qo‘yish», «🎙 Asl ovoz», «📐 9:16» (oddiy videoda tepasi va pasti qora, xiralashtirilgan fon yo‘q).

**Tezroq yo‘l:** kino yuborilgach chiqadigan «⚡ Oddiy video yasash» tugmasini bossangiz, hikoya matni yozilmaydi va «Oddiy video» ni bosishingiz kutilmaydi: kino tahlil qilinishi bilan eng qiziq sahna tanlanib, video o‘zi yasaladi. Keyin hikoya-video kerak bo‘lsa — video tagidagi «✍️ Hikoya-video uchun matn yozish».

## O‘z musiqangizni qo‘yish

Video (hikoya yoki oddiy) tayyor bo‘lgach, o‘zingiz yuborgan musiqani qo‘yish mumkin — video qayta kodlanmaydi, faqat ovoz qayta aralashtiriladi (bepul serverda ~0,5–1 daqiqa):

1. Video tagidagi «🎶 O‘z musiqamni qo‘yish» ni bosing va musiqani yuboring (mp3, m4a va boshqa audio; ovozli xabar yoki qisqa video ham bo‘ladi — ovozi olinadi). Yoki musiqani shu videoga **reply** qilib yuboring.
2. Reply’siz va tugmasiz yuborilgan audio uchun bot so‘raydi: «🎬 Shu videoga qo‘yish» yoki «💾 Ro‘yxatga saqlash» (hikoya matni bor bo‘lsa — «🎙 Diktor ovozi» ham).
3. Qo‘shiq eng qiziq joyidan (naqarot) boshlanadi. Izohga «boshidan» deb yozsangiz — boshidan, «1:20» deb yozsangiz — o‘sha joydan.
4. Balandlik kutubxonadagi qo‘shiqlardek moslanadi (oddiy videoda kino ovozidan ~9 dB past, hikoyada diktor gapirganda pasayadi).
5. Shu kinoning keyingi variantlarida (9:16, boshqa sahna) ham shu musiqa qoladi. «🎵 Boshqa qo‘shiq» yoki «🔇 Qo‘shiqsiz» bosilsa — kutubxonaga qaytadi. «💾 Bu musiqani ro‘yxatga saqlash» — keyingi videolar uchun kutubxonaga qo‘shadi.

## 4K qilish (`/4k`)

`/4k` (yoki `/sifat`) ni bosing va videoni yuboring — yoki videoga shunchaki «4k» deb izoh yozing. Bot yasagan
tayyor videolar tagida ham «🔼 4K qilish» tugmasi bor.

- Gorizontal video → 3840×2160, vertikal (Reels) → 2160×3840, kvadrat → 2160×2160.
- Yengil shovqin tozalash → tiniqlashtirish → lanczos kattalashtirish; 60 kadr/s videolar 30 ga tushiriladi.
- Bu oddiy kattalashtirish (AI emas): o‘lcham 4K bo‘ladi, lekin asl videoda yo‘q detallar paydo bo‘lmaydi.
- Bepul serverda sekin: 1 daqiqalik video taxminan 30–50 daqiqa. Shu vaqt server uxlab qolmaydi.
- Xotira: avvalgi sozlama (lookahead, B-kadrlar, 2 oqim) 4K da 530–870 MB yerdi va 512 MB li bepul serverni o‘chirib qo‘yardi. Endi x264 bitta oqimda, lookahead va B-kadrlarsiz (`UPSCALE_X264`): 2160×2160 ~160 MB, sifati deyarli o‘sha (SSIM 0,997).
- Gorizontal/vertikal video (3840×2160) uchun ffmpeg 7 ~330 MB, bot o‘zi ~200 MB so‘raydi — 512 MB li serverda yetmaydi. Shuning uchun bo‘sh xotira `UPSCALE_BIG_NEED_MB` (380) dan kam bo‘lsa, 2K (2560×1440) qilinadi va bu izohda aytiladi. Kvadrat videolar (bot yasaganlari) to‘liq 4K. Kattaroq tarifda (masalan, 2 GB) o‘zi 3840×2160 qiladi; `UPSCALE_FORCE_4K=1` — tekshiruvsiz.
- Sozlamalar: `UPSCALE_MAX_SEC` (standart 300), `UPSCALE_KBPS` (18000), `UPSCALE_CRF` (18), `UPSCALE_PRESET`,
  `UPSCALE_SHARPEN`, `UPSCALE_DENOISE`, `UPSCALE_X264`.

## Manga-video (`/manga`)

Manga yoki webtoon sahifalaridan, o‘zingiz yozgan o‘zbekcha matn bilan vertikal (9:16, 720×1280) video:

1. `/manga` deb yozing, so‘ng sahifalarni yuboring: rasm (yaxshisi «fayl» qilib), PDF yoki ZIP / CBZ. Webtoon bo‘laklari ketma-ket yuboriladi, bot ularni o‘zi ulaydi.
2. «✅ Tugadi» ni bosing. Bot panellarni oq/qora oraliqlar bo‘yicha qirqib, raqamlangan rasm yuboradi.
3. Matnni yuboring: **har panel uchun bitta qator** (1-qator → 1-panel). Matn kerak bo‘lmasa qatorga `-` yozing. Qatorlarni raqam bilan ham yozsa bo‘ladi (`3. matn`), shunda faqat shu panellarga qo‘yiladi. Qator kam bo‘lsa, qolgan panellar matnsiz chiqadi (bot so‘raydi). Matn inglizcha yoki boshqa tilda bo‘lsa, Gemini uni o‘zbekchaga (lotin) o‘giradi va avval sizga ko‘rsatadi: «🎬 Yasash» yoki «↩️ Asl matn bilan yasash». O‘zbekcha matn o‘zgarmaydi.
4. Bot videoni yasaydi: panel sekin yaqinlashadi, uzun panel yuqoridan pastga suriladi, eni kichik panelning orqasida xira fon bo‘ladi. Burchakda **uzbekchamangalar.uz** yozuvi (har videoda boshqa burchak, rasmga eng kam xalaqit beradigani), pastda qalin oq subtitr («💬 Subtitr» tugmasi bilan o‘chiriladi). Qo‘shiq kutubxonadan olinadi (kino ovozi yo‘q).
5. **Ovoz** (matndan keyin tanlanadi): «🎬 Ovozsiz yasash»; «🗣 Gemini bilan o‘qit» — `/ovozla` dagi ovoz bilan; yoki audioni shu yerga yuborasiz (Blox lab, o‘z ovozingiz — forward ham bo‘ladi). Bot Gemini bilan har qator ovozda qayerda boshlanishini topadi (Gemini javob bermasa — pauzalar bo‘yicha), chegarani gaplar orasidagi pauzaga suradi: har panel o‘z gapi davomida turadi, matnsiz panel 1,3 s. Ovoz baland, qo‘shiq ~15 dB past va gapirganda yana pasayadi. «📋 Ovoz uchun matn» — Blox lab'ga tashlash uchun toza matn (tartib bilan). Uzun matnni Telegram bir necha xabarga bo‘lsa ham bot ularni birlashtiradi (2 soniya kutadi).
6. Tugmalar: «🎵 Boshqa qo‘shiq», «🔇 Qo‘shiqsiz», «🔄 Matnni o‘zgartirish». Panellar teskari tartibda chiqsa (yapon manga), tugma bilan o‘qish yo‘nalishini almashtiring.

Sozlamalar (ixtiyoriy): `MANGA_BADGE` (burchakdagi yozuv, standart `uzbekchamangalar.uz`), `MANGA_FPS` (24), `MANGA_W` (720), `MANGA_MIN_SEC` (2.2), `MANGA_SEC_PER_CHAR` (0.075), `MANGA_MAX_PANELS` (200).
PDF sahifalari rasmga aylantiriladi (300 sahifagacha). Juda uzun sahifalar (webtoon) va uzun rasmlar bo‘laklab o‘qiladi (bepul serverda xotira yetishi uchun), juda baland panel bir necha bo‘lakka bo‘linadi. Seans xotirada turadi: server qayta ishga tushsa, `/manga` dan boshlanadi.

## Sozlamalar (Render → Environment)

| Nomi | Nima | Majburiy |
|---|---|---|
| `BOT_TOKEN` | @BotFather bergan token | ha |
| `API_ID`, `API_HASH` | my.telegram.org → API development tools. 20 MB dan katta fayllar uchun | ha |
| `GEMINI_API_KEY` | aistudio.google.com kaliti | ha |
| `OWNER_IDS` | Botdan faqat shu Telegram ID lar foydalanadi (vergul bilan) | tavsiya |
| `WATERMARK` | Kod ustidagi qo‘shimcha yozuv, masalan `BehruzFilm` (standart: yo‘q; `-` — o‘chirilgan) | yo‘q |
| `VIDEO_SIZE` | Eng katta o‘lcham (standart 1080) | yo‘q |
| `VIDEO_LEN` | Standart uzunlik, soniya (120 — ko‘pi) | yo‘q |
| `CODE_LABEL_KINO`, `CODE_LABEL_ANIME` | Kod qatori (standart «Kino kodi: {kod}», «Anime kodi: {kod}») | yo‘q |
| `CAPTION_CODE` | `0` bo‘lsa, bot kod so‘ramaydi va tavsifga kod qo‘shmaydi (standart yoqilgan) | yo‘q |
| `CODE_ON_VIDEO` | `0` bo‘lsa, kod videoga yozilmaydi — faqat tavsifda (standart: yoziladi, uslubi har kinoda boshqa) | yo‘q |
| `CODE_WAIT_SEC` | Kod yozilmagan bo‘lsa, video yig‘ishdan oldin kodni necha soniya kutadi (standart 1800) | yo‘q |
| `CODE_ENABLED` | `1` bo‘lsa, eski usul: kod oddiy oq yozuv bilan yoziladi va ovozda ham aytiladi (standart yo‘q) | yo‘q |
| `CTA_SPOKEN` | `1` bo‘lsa, hikoya oxiriga `CTA_TEXT` gapi qo‘shiladi (standart yo‘q; `SPOKEN_END=0` bo‘lsagina ishlaydi) | yo‘q |
| `SPOKEN_END` | `0` bo‘lsa, ovozli videoning oxirida kod va bot manzili aytilmaydi (standart: aytiladi) | yo‘q |
| `SPOKEN_END_TEXT_KINO`, `SPOKEN_END_TEXT_ANIME` | Oxirgi gap, `{kod}` — kod (standart «Bu kinoni ko‘rmoqchimisiz? Unda profildagi botga {kod} kodini kiriting.», animeda «Bu animeni …»). `SPOKEN_END_TEXT` — ikkalasiga bitta (`{label}`, `{kod}`) | yo‘q |
| `ELEVEN_ON` | `1` bo‘lsa, ElevenLabs ovozi qaytadi (tugma va `/ovoz`). Standart: o‘chiq (bepul hisob o‘zbek diktorlarini API orqali bermaydi) | yo‘q |
| `GEMINI_MODEL` | Modellar ro‘yxati, vergul bilan (birinchisi ishlamasa keyingisi) | yo‘q |
| `FINAL_PRESET` | x264 tezligi: `veryfast` (standart) yoki `superfast` | yo‘q |
| `BIG_VIDEO_MB` | Katta fayllar (API_ID/API_HASH) ulangan bo‘lsa, kino videosi shu MB gacha — yuqori bitreyt (standart 120). Ulanmagan bo‘lsa `MAX_VIDEO_MB` (45) | yo‘q |
| `MAX_VIDEO_KBPS` | Video bitreytining eng yuqori chegarasi, kbit/s (standart 9000) | yo‘q |
| `VIDEO_TINIQ` | Donasiz tiniqlashtirish (`tiniq.py`), standart `1`. `0` — eski usul | yo‘q |
| `TINIQ_MIN_FPS` | Server sekundiga shundan kam kadr ishlasa, eski usulga qaytiladi (standart 1) | yo‘q |
| `VIDEO_SHARPEN` | Tiniqlashtirish filtri (3×3 `convolution`). Standart `0` — tiniqlashtirish butunlay o‘chiq | yo‘q |
| `X264_PARAMS` | x264 qo‘shimcha sozlamasi (standart `me=dia:subme=1:rc-lookahead=5` — tezroq va kam xotira), o‘chirish: `0` | yo‘q |
| `ENC_THREADS` | x264 oqimlari (standart 1 — bepul serverda tezlikka ta’sir qilmaydi, xotirani tejaydi) | yo‘q |
| `PLAIN_MIN_SEC`, `PLAIN_MAX_SEC` | Oddiy video uzunligi chegarasi (45 va 120 soniya) | yo‘q |
| `PLAIN_TOZA` | Oddiy videoda ostidagi asl tilni olib tashlash (standart `1`, `0` — o‘chirish) | yo‘q |
| `PLAIN_PITCH` | Oddiy videoda personajlar ovozi necha barobar ko‘tariladi (standart 1.18; pastroq ovoz uchun 1 dan kichik son, `1` — o‘chirish) | yo‘q |
| `PLAIN_MUSIC_RMS` | Oddiy videoda qo‘shiq balandligi, dBFS (standart −19; kattaroq — balandroq) | yo‘q |
| `PLAIN_DUCK_DB` | Personajlar gapirganda qo‘shiq necha dB pasayadi (standart 0 — pasaymaydi, doim bir xil) | yo‘q |
| `PLAIN_VOICE_RMS` | Personajlar ovozi balandligi, dBFS (standart −15) | yo‘q |
| `DIALOG_FILTER` | Stereo kinodan personajlar ovozini ajratuvchi ffmpeg filtri (standart `dialoguenhance=original=0:enhance=1:voice=8`; `0` — ajratmasdan) | yo‘q |
| `PLAIN_BG` | `1` — eski usul: kinoning to‘liq ovozi qoladi, qo‘shiq orqada past (`PLAIN_MUSIC_DB`, standart −9) | yo‘q |
| `TTS_MODELS` | Ovoz modellari, vergul bilan (standart `gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts`; birinchisi ishlamasa keyingisi) | yo‘q |
| `TTS_VOICE` | Standart ovoz (Charon) — tugmadagi 12 tadan biri | yo‘q |
| `TTS_NUMBERS` | `0` bo‘lsa, raqamlar so‘zga aylantirilmaydi | yo‘q |
| `TTS_CHUNK`, `TTS_MAX_CHARS` | Bitta so‘rovdagi va bitta matndagi eng ko‘p belgi (4500 va 20000) | yo‘q |
| `TTS_WAIT_MAX` | Gemini band bo‘lsa, jami necha soniya kutadi (180) | yo‘q |
| `MUSIC_SCAN_MAX` | Ro‘yxatni tiklashda chat tarixidagi nechta oxirgi xabar ko‘riladi (standart 20000) | yo‘q |
| `KEEP_AWAKE` | `0` bo‘lsa, server ishdan 3 soat keyin uxlaydi (bepul soatlarni tejaydi, lekin uxlagan botni Telegram xabari uyg‘ota olmaydi). Standart `1` — doim uyg‘oq | yo‘q |

## Server

Render’da Docker xizmat sifatida ishlaydi. Bepul tarif (0.15 CPU, 512 MB) da 2 daqiqalik video taxminan 10–18 daqiqada yig‘iladi (720p kinodan tezroq). Starter tarifi (0.5 CPU) ~3 barobar tez.
Server ish o‘rtasida kutilmaganda o‘chsa (masalan, xotira yetmay), qayta yonganda bot «⚠️ Server qayta ishga tushdi… «🔁 Davom ettirish»» deb xabar beradi (og‘ir ish belgisi qadalgan ro‘yxatda saqlanadi).
Bepul tarifda server 15 daqiqa jim tursa uxlaydi. 2026-yil 19-dekabrdan beri Telegram xabari uxlagan serverni uyg‘otmayapti (xabar Telegram navbatida qoladi), shuning uchun bot o‘zini doim uyg‘oq ushlab turadi: har 4 daqiqada o‘z manziliga so‘rov yuboradi (`KEEP_AWAKE=1`, standart). Bepul tarifning oylik 750 soati shu bitta xizmatga yetadi (31 kunlik oy — 744 soat); hisobga boshqa bepul xizmat qo‘shilsa, soat yetmay qoladi. `KEEP_AWAKE=0` — eski holat: faqat ish ketayotganda va oxirgi ishdan keyin 3 soat. Ishga tushganda Telegram navbatida kutib qolgan xabarlar soni va Telegram’ning oxirgi xatosi logga yoziladi. Kino fayli faqat ish davomida saqlanadi, keyin o‘chiriladi.

Qo‘shiq balandligi: `PLAIN_MUSIC_LUFS` (-15.5, oddiy video), `STORY_MUSIC_LUFS` (-19.5, hikoya), `TARGET_LUFS` (-12, tayyor video), `PLAIN_DUCK_DB` (0 — qo‘shiq gap paytida ham pasaymaydi). Qo‘shiqning videoda chaladigan bo‘lagi o‘lchanadi, bassi kuchlisi telefon karnayi uchun qo‘shimcha ko‘tariladi.

Kino fon musiqasi: oddiy videoda DeepFilterNet3 (`DEEP_FILTER`, 0 — o‘chirish) faqat personajlar ovozini qoldiradi; hikoyada qo‘shiq bo‘lsa kino ovozi eshitilmaydi (`STORY_BG` 0). Tasvir: doim 1080x1350 (`AUTO_HD`), `VIDEO_CRF` 17, `VIDEO_CLEAN`.

Begona yozuvlar (`yozuv.py`): kinoga kuydirilgan reklama tasmasi va titrlar kadr tanlashda, qirqilgandan keyin va Gemini yordamida topiladi; hikoyada o‘sha kadr boshqasiga almashtiriladi, oddiy videoda toza bo‘lak yoki keyingi sahna olinadi.
