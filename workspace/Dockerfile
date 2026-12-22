FROM python:3.12-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates curl git poppler-utils \
    && rm -rf /var/lib/apt/lists/*
