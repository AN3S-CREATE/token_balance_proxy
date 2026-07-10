FROM python:3.11-slim

RUN groupadd --system tokenbalancer && useradd --system --gid tokenbalancer --create-home tokenbalancer

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY pyproject.toml .

RUN mkdir -p /app/data && chown -R tokenbalancer:tokenbalancer /app/data

ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

USER tokenbalancer

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=2)" || exit 1

CMD ["uvicorn", "tokenbalancer.main:app", "--host", "0.0.0.0", "--port", "8000"]
