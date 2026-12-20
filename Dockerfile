FROM python:3.12.13-slim-bookworm@sha256:6e13e65c55e33adf203d77ee371cf8bf5d81bd4902ef07565721f46bf44917af AS base

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    CUDA_VISIBLE_DEVICES="" OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 \
    TOKENIZERS_PARALLELISM=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-nanum=20200506-1 fonts-dejavu-core=2.37-6 \
        tesseract-ocr tesseract-ocr-kor tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 akasha \
    && useradd --no-log-init --uid 10001 --gid 10001 --no-create-home akasha \
    && install -d -o 10001 -g 10001 -m 0750 /var/lib/akasha

WORKDIR /opt/akasha
COPY requirements-t07.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --no-deps -r requirements-t07.txt \
    && python -m pip check

EXPOSE 8765
STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "-m", "research_harness.web"]

FROM base AS semantic-runtime
COPY deploy/requirements-semantic-linux.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --no-deps \
        --index-url https://download.pytorch.org/whl/cpu torch==2.9.1+cpu \
    && python -m pip install --no-cache-dir --only-binary=:all: --no-deps -r requirements-semantic-linux.txt \
    && python -m pip check
FROM semantic-runtime AS semantic
COPY research_harness/ research_harness/
COPY ui/ ui/
USER 10001:10001

FROM semantic-runtime AS kure-runtime
USER root
COPY deploy/requirements-kure-linux.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --no-deps -r requirements-kure-linux.txt \
    && python -m pip check

FROM kure-runtime AS kure
COPY research_harness/ research_harness/
COPY ui/ ui/
USER 10001:10001

FROM akasha-pqc-runtime:4.1.1-node24.20.0 AS backup-runtime
FROM kure-runtime AS azure-public
ENV OPENVINO_TELEMETRY_DISABLED=1 AKASHA_PQC_OPENSSL=/opt/akasha-crypto/bin/openssl
RUN python -m pip install --no-cache-dir --only-binary=:all: openvino==2026.5.1 \
    && python -m pip check
COPY --from=backup-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=backup-runtime /opt/akasha-crypto /opt/akasha-crypto
RUN node --version && "$AKASHA_PQC_OPENSSL" version && tesseract --list-langs
COPY pqc_runtime/ pqc_runtime/
COPY research_harness/ research_harness/
COPY ui/ ui/
USER 10001:10001

FROM base AS lexical
COPY research_harness/ research_harness/
COPY ui/ ui/
USER 10001:10001
