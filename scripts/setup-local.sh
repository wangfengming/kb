#!/usr/bin/env bash
# 本地依赖：Postgres 16 + pgvector + pg_bigm + Redis
set -euo pipefail

brew install postgresql@16 redis
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"

WORK=$(mktemp -d)
echo "构建目录：$WORK"

git clone --depth 1 https://github.com/pgvector/pgvector.git "$WORK/pgvector"
make -C "$WORK/pgvector" PG_CONFIG="$(which pg_config)"
make -C "$WORK/pgvector" PG_CONFIG="$(which pg_config)" install

git clone --depth 1 https://github.com/pgbigm/pg_bigm.git "$WORK/pg_bigm"
make -C "$WORK/pg_bigm" USE_PGXS=1 PG_CONFIG="$(which pg_config)"
make -C "$WORK/pg_bigm" USE_PGXS=1 PG_CONFIG="$(which pg_config)" install

brew services start postgresql@16
brew services start redis
sleep 3

createdb kb 2>/dev/null || true
psql -d kb -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_bigm;"
psql -d kb -c "SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector','pg_bigm');"

echo "完成"

KBEOF && chmod +x 'scripts/setup-local.sh' 2>/dev/null || true