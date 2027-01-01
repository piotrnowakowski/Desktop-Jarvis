FROM python:3.13-slim-trixie
ARG COHERE_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends mesa-vulkan-drivers libvulkan1 libgomp1 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir transcribe-cpp==$COHERE_VERSION pymicro-vad==2.1.0 wyoming==1.12.0 numpy==2.4.0 && useradd -m app
USER app
WORKDIR /home/app
# Modele trafiają do obrazu, więc usługa działa bez internetu.
ARG COHERE_REVISION
ARG COHERE_FILE
RUN python -c "import urllib.request as u; u.urlretrieve('https://huggingface.co/handy-computer/cohere-transcribe-2.0-gguf/resolve/$COHERE_REVISION/$COHERE_FILE', 'model.gguf')"
ARG COHERE_LANGID_REVISION
RUN python -c "import urllib.request as u; u.urlretrieve('https://huggingface.co/handy-computer/lang-id-voxlingua107-ecapa-gguf/resolve/$COHERE_LANGID_REVISION/lang-id-voxlingua107-ecapa-Q8_0.gguf', 'jezyk.gguf')"
ENV COHERE_VERSION=$COHERE_VERSION
COPY server.py check.py ./
RUN python check.py
CMD ["python", "server.py"]
