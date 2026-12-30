FROM python:3.12-slim
# the source label ties the image at ghcr.io to this repository
LABEL org.opencontainers.image.source="https://github.com/OptimalNothing90/emhass-contributions" \
      org.opencontainers.image.title="flexd" \
      org.opencontainers.image.description="A planning proxy in front of EMHASS: puts the car and the household machines into one plan with the house" \
      org.opencontainers.image.licenses="MIT"
# a fixed number: what flexd wrote in /data stays its own after an update
RUN useradd --create-home --uid 1000 flexd
WORKDIR /app
COPY pyproject.toml LICENSE constraints.txt ./
COPY src ./src
# the versions the tests run with; pip is not needed afterwards
RUN pip install --no-cache-dir -c constraints.txt . && pip uninstall -y pip
# /data is where flexd persists its registry/ledger/plan state (FLEXD_DATA_DIR,
# default /data); it's typically a named/bind volume owned by root at create
# time, so pre-create and chown it here or the non-root user below can't write.
RUN mkdir -p /data && chown flexd:flexd /data
USER flexd
EXPOSE 8321
HEALTHCHECK --interval=60s --timeout=5s CMD ["python", "-c", "import httpx; httpx.get('http://localhost:8321/healthz').raise_for_status()"]
CMD ["flexd"]
