FROM python:3.12-slim
ARG WILGA_VERSION
ARG PHONON_VERSION
RUN pip install --no-cache-dir wilga==$WILGA_VERSION ptts==$PHONON_VERSION wyoming==1.12.0 && useradd -m app
USER app
WORKDIR /app
# Modele trafiają do obrazu, więc usługa działa bez internetu.
ARG WILGA_REVISION
RUN python -c "import wilga; wilga.load('pl', revision='$WILGA_REVISION')"
ARG PHONON_REVISION
ARG PHONON_VOICES_REVISION
ARG PHONON_VOICE
RUN python -c "import ptts; ptts.TTS('hf://gradium/phonon-31m-en@$PHONON_REVISION', lang='en', quant='q8', voice='$PHONON_VOICE', voice_catalog='hf://gradium/phonon-voices@$PHONON_VOICES_REVISION').synth('Ready.')"
ENV HF_HUB_OFFLINE=1
ARG WILGA_VOICE
ARG WILGA_LOUDNESS_DB
ENV WILGA_VERSION=$WILGA_VERSION WILGA_REVISION=$WILGA_REVISION WILGA_VOICE=$WILGA_VOICE WILGA_LOUDNESS_DB=$WILGA_LOUDNESS_DB \
    PHONON_REVISION=$PHONON_REVISION PHONON_VOICES_REVISION=$PHONON_VOICES_REVISION PHONON_VOICE=$PHONON_VOICE
COPY server.py check.py jezyk.py ./
RUN python check.py
CMD ["python", "server.py"]
