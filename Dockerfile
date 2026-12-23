FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRADEBOT_ROOT=/app

WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps .

COPY config ./config
COPY research ./research
COPY reports ./reports
COPY scripts ./scripts
COPY tests ./tests

EXPOSE 8000
CMD ["tradebot", "serve", "execution", "--port", "8000"]
