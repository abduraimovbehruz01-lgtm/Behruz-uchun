FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# xotira 512 MB: bo'shagan xotira tizimga darhol qaytsin
ENV MALLOC_ARENA_MAX=2 MALLOC_TRIM_THRESHOLD_=131072

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Render'da /tmp 2 GB bilan cheklangan — kinolar /var/data da saqlanadi
RUN mkdir -p /var/data/kino
ENV WORK_DIR=/var/data/kino
COPY requirements.txt .
RUN pip install -r requirements.txt \
    && (pip install "opencv-python-headless>=4.9,<6" || echo "opencv o'rnatilmadi - sahnalar eski usulda tiniqlashtiriladi") \
    && (pip install cryptg || echo "cryptg o'rnatilmadi - katta fayllar biroz sekinroq yuklanadi") \
    && (pip install "onnxruntime>=1.17" || echo "onnxruntime o'rnatilmadi - gap joylari balandlik bo'yicha topiladi")

# Gapni kino musiqasidan tozalash (DeepFilterNet3, MIT/Apache-2.0). Yuklanmasa — bot eski usulda ishlayveradi
RUN python -c "import urllib.request as u,hashlib,os; \
d=u.urlopen('https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/deep-filter-0.5.6-x86_64-unknown-linux-musl',timeout=120).read(); \
assert hashlib.sha256(d).hexdigest()=='70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da'; \
p='/usr/local/bin/deep-filter'; open(p,'wb').write(d); os.chmod(p,0o755)" || echo "deep-filter yuklanmadi"

COPY *.py silero_vad.onnx LICENSE-silero-vad.txt ./
# Kino/anime kodi yozuvi uchun shriftlar (SIL Open Font License, litsenziyalari shu papkada)
COPY fonts ./fonts

CMD ["python", "bot.py"]
