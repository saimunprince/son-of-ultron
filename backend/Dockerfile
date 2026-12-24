# Audit 2026-12-24: this is the engine's old image, kept as it came. It does NOT start SYRAX and it is not supported:
# it installs requirements.txt only (not requirements-syrax.txt, so the SYRAX server's own packages are missing), it
# builds no UI, and it ends in a shell. SYRAX is a desktop agent (voice, screen, the owner's files) started with
# `python syrax.py` on the owner's machine; see README.md. Nothing in the repository builds or tests this file.
FROM python:3.12-slim

WORKDIR /app/syrax

RUN apt-get update && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/* \
    && (command -v uv >/dev/null 2>&1 || pip install --no-cache-dir uv)

COPY . .

RUN uv pip install --system -r requirements.txt

CMD ["bash"]
