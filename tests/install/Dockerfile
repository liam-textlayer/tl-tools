# Runs ./install on a clean machine (with uv, so the Codeflow step runs) and checks where everything landed.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

RUN useradd --create-home --shell /bin/bash tester
USER tester
ENV PATH=/home/tester/.local/bin:$PATH
WORKDIR /home/tester/tl-tools
COPY --chown=tester:tester . .

RUN ./install && tests/install/check plain
RUN ./install --with-sidecar && tests/install/check sidecar
