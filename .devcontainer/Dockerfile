FROM mcr.microsoft.com/devcontainers/python:3.12

# jpegtran(無劣化JPEG切り出し)を提供する libjpeg-turbo-progs を導入
RUN apt-get update \
    && apt-get install -y --no-install-recommends libjpeg-turbo-progs \
    && rm -rf /var/lib/apt/lists/*
