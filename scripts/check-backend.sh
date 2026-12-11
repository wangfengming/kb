#!/usr/bin/env bash
# 后端全量校验：装齐所有 extra 再跑 lint / 类型 / 测试。
# 目的：一是给 CI 一份可直接调用的命令，二是暴露「extra 在锁里已经装不起来」这类腐烂——
# 默认依赖永远碰不到 ocr / heavy，不专门跑一次就没人发现。
# 默认装在临时 venv：heavy（docling）体积大，不该污染日常的 backend/.venv。
set -euo pipefail

cd "$(dirname "$0")/../backend"

export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-${TMPDIR:-/tmp}/kb-check-backend-venv}"

uv sync --locked --all-extras --all-groups

# importorskip 会静默跳过缺依赖的用例，这里先确认每个 extra 的模块真能导入
uv run python - <<'PY'
import importlib

from kb.common.capabilities import DOCLING_MODULES, OCR_MODULES

for name in (*OCR_MODULES, *DOCLING_MODULES):
    try:
        importlib.import_module(name)
    except Exception as exc:
        raise SystemExit(f"{name} 装上了但导入失败：{exc}") from exc
PY

uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest

