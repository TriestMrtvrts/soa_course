# build context: smart-warehouse/ (Avro schemas shared with the producer)
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY consumer-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY consumer-service/cql ./cql
COPY consumer-service/app ./app
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
