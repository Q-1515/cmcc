FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PANEL_DATA_DIR=/app/data \
    TZ=Asia/Shanghai

WORKDIR /app

COPY cmcc-panel/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY cmcc-panel/ /app/
RUN base64 -d /app/scripts/cmcc/signin/wasm/wheel_bg.wasm.b64 > /app/scripts/cmcc/signin/wasm/wheel_bg.wasm \
    && rm /app/scripts/cmcc/signin/wasm/wheel_bg.wasm.b64

RUN useradd --system --uid 10001 --home /app cmcc \
    && mkdir -p /app/data \
    && chown -R cmcc:cmcc /app/data /app/config \
    && chmod 700 /app/data

USER cmcc
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=4)"

CMD ["python3", "server/app.py", "--host", "0.0.0.0", "--port", "8787"]
