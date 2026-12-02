FROM python:3.14-alpine

ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY app/ /app/

RUN mkdir -p /data && chown 10001:10001 /data

USER 10001:10001

CMD ["python", "-m", "app.main"]