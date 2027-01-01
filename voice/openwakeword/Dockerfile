FROM rhasspy/wyoming-openwakeword@sha256:52cb1168731a1849fc28cf339c935fde58746bbabc94226668a40ef6ddf5d42b
COPY serwer.py haslo.npz /usr/src/
ENTRYPOINT ["/usr/src/.venv/bin/python", "/usr/src/serwer.py", "--uri", "tcp://0.0.0.0:10400"]
