# gs-depot: what a car asks for plugins and maps (docs/depot.md). A car reaches it, so it
# holds little: no key of a fleet, no token of the update server, and a key to the store that reads one bucket.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ARG GS_DEPOT_UID=10504
RUN groupadd --gid "$GS_DEPOT_UID" depot && useradd --uid "$GS_DEPOT_UID" --gid "$GS_DEPOT_UID" --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin depot

WORKDIR /depot
COPY pyproject.toml ./
COPY gs_depot ./gs_depot
RUN pip install --no-cache-dir .

USER depot
ENV PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
# No access log: a line there would join a car's address with what it takes. What is loaded is counted (gs_depot/app.py).
CMD ["uvicorn", "gs_depot.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--limit-concurrency", "64"]
