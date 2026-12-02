FROM python:3.14-alpine

ENV PYTHONUNBUFFERED=1 \
    TZ=Europe/Madrid

WORKDIR /app

COPY app/ /app/

RUN apk add --no-cache tzdata \
    && mkdir -p /data \
    && chown 10001:10001 /data

USER 10001:10001

CMD ["python", "main.py"]