#!/bin/sh
set -eu

if [ "${RENDER_SERVICE_NAME:-}" != "rag-chatbot-fr31-staging" ]; then
  echo 'The FR-31 runner is only for its dedicated Render service.' >&2
  exit 1
fi

pg_bin=/usr/lib/postgresql/17/bin
pg_dir=$(mktemp -d)
password_file=$(mktemp)
password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
printf '%s\n' "$password" > "$password_file"
chown postgres:postgres "$pg_dir" "$password_file"
runuser -u postgres -- "$pg_bin/initdb" -D "$pg_dir" --username=rag_fr31_qa \
  --auth-host=scram-sha-256 --auth-local=scram-sha-256 --pwfile="$password_file" >/dev/null
rm "$password_file"
runuser -u postgres -- "$pg_bin/pg_ctl" -D "$pg_dir" -w start \
  -o "-h 127.0.0.1 -p 15432 -c shared_buffers=16MB -c max_connections=14" >/dev/null

export FR31_TEST_DATABASE_URL="postgresql://rag_fr31_qa:${password}@127.0.0.1:15432/postgres"
exec .venv/bin/python qa/fr31/staging_check.py
