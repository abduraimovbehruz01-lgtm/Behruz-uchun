"""Katta fayllarni (20 MB dan katta, 2 GB gacha) Telegram'dan yuklab olish.
Oddiy Bot API faqat 20 MB gacha beradi, shuning uchun bot o'sha token bilan Telethon (MTProto) orqali ham ulanadi."""
import asyncio
import json
import logging
import os
import sys
import time
from types import SimpleNamespace

log = logging.getLogger("tgdl")

REQ = 512 * 1024          # bitta so'rov hajmi
PART = 32 * 1024 * 1024   # parallel bo'lak hajmi (REQ ga karrali)


def _telethon():
    """Telethon faqat kerak bo'lganda yuklanadi: u o'zi ko'p xotira yeydi (512 MB li serverda muhim)."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    return TelegramClient, StringSession


class _Direct:
    """Telethon bilan bevosita ishlaydi (alohida jarayon ichida)."""
    def __init__(self, token, api_id, api_hash, workers=6, session=""):
        self.session = session
        self.token = token
        self.api_id = int(api_id)
        self.api_hash = api_hash
        self.workers = max(1, int(workers))
        self._client = None
        self._lock = asyncio.Lock()

    async def client(self):
        async with self._lock:
            if self._client is None or not self._client.is_connected():
                TelegramClient, StringSession = _telethon()
                c = TelegramClient(StringSession(self.session or None), self.api_id, self.api_hash,
                                   receive_updates=False, connection_retries=5, request_retries=5)
                await c.start(bot_token=self.token)
                self._client = c
                self.session = c.session.save()
                log.info("Telethon ulandi")
            return self._client

    async def close(self):
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def download(self, message_id, path, progress=None):
        """Bot chatidagi xabardan faylni bir nechta parallel oqimda yuklab oladi."""
        c = await self.client()
        msg = await c.get_messages(None, ids=message_id)
        if not msg or not msg.media or not msg.document:
            raise RuntimeError("Faylli xabar topilmadi")
        doc = msg.document
        size = int(doc.size)
        with open(path, "wb") as f:
            f.truncate(size)
        fd = os.open(path, os.O_WRONLY)
        done = 0
        sem = asyncio.Semaphore(self.workers)

        async def get_part(off, length):
            nonlocal done
            async with sem:
                pos = off
                end = off + length
                count = (length + REQ - 1) // REQ
                async for chunk in c.iter_download(doc, offset=off, request_size=REQ, limit=count):
                    if pos >= end:
                        break
                    chunk = bytes(chunk[: end - pos])
                    os.pwrite(fd, chunk, pos)
                    pos += len(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, size)
                if pos < end:
                    raise RuntimeError(f"Fayl to‘liq kelmadi ({pos - off}/{length})")

        tasks = [asyncio.create_task(get_part(o, min(PART, size - o))) for o in range(0, size, PART)]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            os.close(fd)
        return size

    async def send_video(self, chat_id, path, duration, w, h, caption=None, hint_msg_id=None, thumb=None):
        """50 MB dan katta videoni MTProto orqali yuboradi (2 GB gacha). Qaytaradi: yuborilgan xabar."""
        from telethon.tl.types import DocumentAttributeVideo
        c = await self.client()
        try:
            entity = await c.get_input_entity(chat_id)
        except Exception:
            if hint_msg_id:
                await c.get_messages(None, ids=hint_msg_id)  # foydalanuvchini keshga oladi
            entity = await c.get_input_entity(chat_id)
        return await c.send_file(entity, path, caption=caption, supports_streaming=True, thumb=thumb,
                                 attributes=[DocumentAttributeVideo(duration=int(duration), w=int(w), h=int(h),
                                                                    supports_streaming=True)])


class BigFiles(_Direct):
    """Yuklab olish va yuborishni alohida jarayonda bajaradi: ish tugashi bilan u yopiladi va band qilgan hamma
    xotirasi (100–200 MB) serverga qaytadi — video yasash paytida bot xotirasi to'lib o'chib qolmaydi.
    client() (qo'shiqlar ro'yxatini tiklash — kamdan-kam) shu jarayonning o'zida ishlaydi."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._login = asyncio.Lock()

    async def _job(self, op, args, progress=None):
        # birinchi ulanish (kirish) bitta bo'lsin, keyingilari o'sha kirishdan foydalanadi: Telegram ko'p kirishni cheklaydi
        first = not self.session
        if first:
            await self._login.acquire()
            if self.session:
                self._login.release()
                first = False
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, os.path.abspath(__file__), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE)
            proc.stdin.write((json.dumps({"token": self.token, "api_id": self.api_id, "api_hash": self.api_hash,
                                          "workers": self.workers, "session": self.session, "op": op,
                                          "args": args}) + "\n").encode())
            await proc.stdin.drain()
            proc.stdin.close()
            result = None
            async for line in proc.stdout:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if "session" in d:
                    self.session = d["session"]
                    if first:
                        first = False
                        self._login.release()
                elif "p" in d:
                    if progress:
                        progress(*d["p"])
                else:
                    result = d
            code = await proc.wait()
            if result is None:
                raise RuntimeError(f"katta fayl jarayoni to‘xtab qoldi ({code})")
            if "err" in result:
                raise RuntimeError(result["err"])
            return result["ok"]
        finally:
            if first:
                self._login.release()
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()

    async def download(self, message_id, path, progress=None):
        return await self._job("download", {"message_id": message_id, "path": path}, progress)

    async def send_video(self, chat_id, path, duration, w, h, caption=None, hint_msg_id=None, thumb=None):
        mid = await self._job("send_video", {"chat_id": chat_id, "path": path, "duration": duration, "w": w, "h": h,
                                             "caption": caption, "hint_msg_id": hint_msg_id, "thumb": thumb})
        return SimpleNamespace(id=mid)


async def _worker():
    q = json.loads(sys.stdin.readline())

    def say(d):
        sys.stdout.write(json.dumps(d) + "\n")
        sys.stdout.flush()

    d = _Direct(q["token"], q["api_id"], q["api_hash"], q["workers"], q["session"])
    try:
        await d.client()
        say({"session": d.session})
        a = q["args"]
        if q["op"] == "download":
            last = 0.0

            def progress(done, size):
                nonlocal last
                if time.time() - last > 1 or done >= size:
                    last = time.time()
                    say({"p": [done, size]})
            r = await d.download(a["message_id"], a["path"], progress)
        else:
            r = (await d.send_video(**a)).id
        say({"ok": r})
    except Exception as e:
        say({"err": str(e) or repr(e)})
    finally:
        await d.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(_worker())
