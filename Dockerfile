# ffmpeg statico precompilato: niente apt, niente download da GitHub durante il build
FROM mwader/static-ffmpeg:7.1.1 AS ffmpeg

FROM python:3.10-slim-bookworm

COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg
COPY --from=ffmpeg /ffprobe /usr/local/bin/ffprobe

WORKDIR /app

# wheels/ is optional: the wildcard lets the build go on without it
COPY requirements.txt wheels* ./wheels/

# Se wheels/ contiene .whl (vedi scripts/download-wheels.sh), installazione offline.
# Altrimenti pip online con retry (utile se la rete Docker bridge ha problemi SSL/MTU).
RUN set -eux; \
    pip install --upgrade pip; \
    if ls ./wheels/*.whl >/dev/null 2>&1; then \
        echo "Installazione offline da wheels/..."; \
        pip install --no-cache-dir --no-index --find-links=./wheels -r wheels/requirements.txt; \
    else \
        echo "Installazione online da PyPI (con retry)..."; \
        for i in 1 2 3 4 5 6 7 8 9 10; do \
            pip install --no-cache-dir --retries 10 --default-timeout=180 -r wheels/requirements.txt && exit 0; \
            echo "pip retry ${i}/10..."; \
            sleep 15; \
        done; \
        exit 1; \
    fi; \
    rm -rf ./wheels

COPY *.py entrypoint.sh ./
COPY palantreel ./palantreel

COPY assets ./assets
COPY .streamlit/config.toml ./.streamlit/config.toml

RUN chmod +x /app/entrypoint.sh

EXPOSE 8501 8510

HEALTHCHECK --interval=60s --timeout=10s --start-period=40s CMD python -c "import urllib.request as u; [u.urlopen(a, timeout=4) for a in ('http://127.0.0.1:8501/_stcore/health', 'http://127.0.0.1:8510/health')]"

ENTRYPOINT ["/app/entrypoint.sh"]
