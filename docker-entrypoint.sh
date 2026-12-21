#!/bin/sh
set -e

# 1) Migraciones (con bloqueo en PostgreSQL: seguro aunque arranquen varios contenedores a la vez)
alembic upgrade head

# 2) VARIOS PROCESOS: cada worker es un proceso independiente que se coordina por la base de datos.
exec uvicorn app.main:app \
    --host 0.0.0.0 --port 8000 \
    --workers "${WEB_CONCURRENCY:-2}" \
    --proxy-headers --forwarded-allow-ips="*"
