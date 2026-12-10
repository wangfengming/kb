#!/usr/bin/env bash
# 本地依赖：Postgres 16（pgvector）+ Redis + Elasticsearch（IK），全部跑在 Docker
set -euo pipefail

cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "需要 Docker：Docker Desktop，或 brew install colima docker docker-compose && colima start" >&2
  exit 1
fi

running() {
  docker compose ps --format '{{.Service}} {{.State}}' 2>/dev/null | grep -q "^$1 running"
}

# 本机 brew 的 PG/Redis 还在跑时，容器会因端口占用起不来；给出可执行的提示
check_port() {
  if lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1 && ! running "$2"; then
    echo "端口 $1 已被占用（$3）" >&2
    exit 1
  fi
}

check_port 5432 postgres "可能是 brew 的 postgresql@16：brew services stop postgresql@16"
check_port 6379 redis "可能是 brew 的 redis：brew services stop redis"
check_port 9200 elasticsearch "可能是别的 ES：lsof -nP -iTCP:9200 -sTCP:LISTEN"

docker compose up -d --wait postgres redis elasticsearch

docker compose exec -T postgres psql -U postgres -d kb \
  -c "CREATE EXTENSION IF NOT EXISTS vector;"
docker compose exec -T postgres psql -U postgres -d kb \
  -c "SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';"

echo "完成：postgres=127.0.0.1:5432/kb redis=127.0.0.1:6379 es=http://127.0.0.1:9200"
