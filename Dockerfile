FROM python:3.12-slim
WORKDIR /app
# Coolify health checks run curl inside the container
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY gateway gateway
# SQLite lives on a mounted volume at /data
RUN mkdir /data && chown nobody /data
VOLUME /data
USER nobody
EXPOSE 8000
CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
