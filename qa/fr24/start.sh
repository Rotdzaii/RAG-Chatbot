#!/bin/sh
set -eu

export IN_CONTAINER_FR24=1
export RAG_RUNTIME=local
export RAG_SOURCE_FILE_STORAGE=local
export RAG_EMBEDDING_PROVIDER=gemini
export RAG_CHAT_PROVIDER=ollama

pg_bin=/usr/lib/postgresql/17/bin
pg_dir=$(mktemp -d)
pg_password_file=$(mktemp)
pg_password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
printf '%s\n' "$pg_password" > "$pg_password_file"
chown postgres:postgres "$pg_dir" "$pg_password_file"
runuser -u postgres -- "$pg_bin/initdb" -D "$pg_dir" --username=fr24_qa \
  --auth-host=scram-sha-256 --auth-local=scram-sha-256 --pwfile="$pg_password_file" > /dev/null
rm "$pg_password_file"
runuser -u postgres -- "$pg_bin/pg_ctl" -D "$pg_dir" -w start \
  -o "-h 127.0.0.1 -p 15432 -c shared_buffers=16MB -c max_connections=12" > /dev/null
export DATABASE_URL="postgresql+psycopg://fr24_qa:${pg_password}@127.0.0.1:15432/postgres"
export SSL_CERT_FILE="$(.venv/bin/python -m certifi)"
exec .venv/bin/python -m uvicorn staging_app:app --app-dir qa/fr24 --host 0.0.0.0 --port "${PORT:-10000}"
