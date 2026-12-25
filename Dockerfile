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
    && (pip install cryptg || echo "cryptg o'rnatilmadi - katta fayllar biroz sekinroq yuklanadi") \
    && (pip install "onnxruntime>=1.17" || echo "onnxruntime o'rnatilmadi - gap joylari balandlik bo'yicha topiladi")

COPY *.py silero_vad.onnx LICENSE-silero-vad.txt ./
# Kino/anime kodi yozuvi uchun shriftlar (SIL Open Font License, litsenziyalari shu papkada)
COPY fonts ./fonts

CMD ["python", "bot.py"]
