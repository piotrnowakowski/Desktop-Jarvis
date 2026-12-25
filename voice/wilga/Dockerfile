FROM python:3.12-slim
ARG WILGA_VERSION
RUN pip install --no-cache-dir wilga==$WILGA_VERSION wyoming==1.12.0 && useradd -m app
USER app
WORKDIR /app
# Model trafia do obrazu, więc usługa działa bez internetu.
ARG WILGA_REVISION
RUN python -c "import wilga; wilga.load('pl', revision='$WILGA_REVISION')"
ENV HF_HUB_OFFLINE=1
ARG WILGA_VOICE
ARG WILGA_LOUDNESS_DB
ENV WILGA_VERSION=$WILGA_VERSION WILGA_REVISION=$WILGA_REVISION WILGA_VOICE=$WILGA_VOICE WILGA_LOUDNESS_DB=$WILGA_LOUDNESS_DB
COPY server.py check.py ./
RUN python check.py
CMD ["python", "server.py"]
