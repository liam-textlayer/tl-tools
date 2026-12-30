# Runs ./install on a clean machine and checks where everything landed.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --shell /bin/bash tester
USER tester
WORKDIR /home/tester/tl-tools
COPY --chown=tester:tester . .

RUN ./install && tests/install/check plain
RUN ./install --with-sidecar && tests/install/check sidecar
