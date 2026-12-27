FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
# (scripts/ is a dev/eval tool folder — intentionally NOT copied into the production image)

ENV SIM_TICK_SECONDS=8
# Render injects $PORT (default 10000) and forwards traffic there; honor it at
# container START (shell form). Locally without $PORT it falls back to 8000.
EXPOSE 8000 10000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
