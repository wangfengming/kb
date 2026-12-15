"""把评测语料导入本地库：新 clone 后先跑一次，再跑 kb.evals.runner。

语料都是可公开的评测文档（法规、Kubernetes、Vue、论文等），放在 evals/fixtures/；
个人文档不进仓库，本地个人集仍由用户自己上传。

用法：
    cd backend && uv run python -m kb.evals.seed
    cd backend && uv run python -m kb.evals.seed evals/fixtures/dataset
"""

from __future__ import annotations

import argparse
import asyncio
import mimetypes
import os
import shutil
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from kb import providers
from kb.common import es, observability
from kb.common.config import settings
from kb.common.db import close_engine, init_schema, wait_for_db
from kb.common.logs import setup_logging
from kb.common.utils.parsing import SUPPORTED_SUFFIX
from kb.common.utils.storage import storage
from kb.documents import db
from kb.documents.worker.ingest import ingest_document
from kb.retrieval import es_index

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "evals" / "fixtures"
# 从仓库根目录误跑 `.` 时，不要把这些目录里的文档当成评测语料
SKIP_DIRS = {"node_modules", "var", "__pycache__"}
SeedState = Literal["created", "repaired", "skipped", "failed"]


@dataclass
class SeedResult:
    """单篇文件的导入结果。"""

    path: Path
    state: SeedState
    detail: str


def find_files(targets: list[Path]) -> list[Path]:
    """按目录递归展开受支持的文件；显式文件类型不支持时直接报错。"""
    found: set[Path] = set()
    for target in targets:
        path = target.expanduser().resolve()
        if path.is_dir():
            for root, dirs, names in path.walk():
                # 原地裁剪遍历：.venv / node_modules 里有大量 README 与文档
                dirs[:] = [
                    name for name in dirs if not name.startswith(".") and name not in SKIP_DIRS
                ]
                for name in names:
                    item = root / name
                    if not name.startswith(".") and item.suffix.lower() in SUPPORTED_SUFFIX:
                        found.add(item)
        elif path.is_file():
            if path.suffix.lower() not in SUPPORTED_SUFFIX:
                raise ValueError(f"不支持的文件类型：{path}")
            found.add(path)
        else:
            raise ValueError(f"路径不存在：{path}")
    return sorted(found)


def stage(path: Path) -> Path:
    """复制到临时目录：storage.save_stream 会移动源文件，不能直接动 fixtures。"""
    temp_dir = settings.data_dir / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(delete=False, dir=temp_dir, suffix=path.suffix) as handle:
        temp_path = Path(handle.name)
    try:
        shutil.copyfile(path, temp_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _store(path: Path, content_hash: str, suffix: str) -> None:
    """复制到临时文件后交给 storage；save_stream 失败也不留临时文件。"""
    staged = stage(path)
    try:
        storage.save_stream(staged, content_hash, suffix)
    finally:
        staged.unlink(missing_ok=True)


async def _insert_record(path: Path, content_hash: str, suffix: str) -> str:
    """新建文档记录并落盘，返回 doc_id。"""
    doc_id = str(uuid.uuid4())
    await asyncio.to_thread(_store, path, content_hash, suffix)
    file_stat: os.stat_result = await asyncio.to_thread(path.stat)
    await db.insert_document(
        doc_id=doc_id,
        name=path.name,
        mime=mimetypes.guess_type(path.name)[0] or "",
        size_bytes=file_stat.st_size,
        storage_key=content_hash + suffix,
        content_hash=content_hash,
        embedding_model=settings.embedding_model,
        embedding_dim=settings.embedding_dim,
    )
    return doc_id


async def _reuse_record(path: Path, content_hash: str, suffix: str, doc_id: str) -> str | None:
    """复用中断的记录；原文缺失时从 fixtures 补回，记录不存在返回 None。"""
    row = await db.load_for_ingest(doc_id)
    if row is None:
        return None
    if not storage.path_for(row.storage_key).exists():
        await asyncio.to_thread(_store, path, content_hash, suffix)
    return doc_id


def _skip_existing(path: Path, existing_name: str) -> SeedResult:
    """同内容但名称不同算失败：评测按 fixtures 文件名匹配 expect_docs。"""
    if existing_name != path.name:
        return SeedResult(
            path, "failed", f"库里同内容文档名是 {existing_name}，与 {path.name} 不一致"
        )
    return SeedResult(path, "skipped", f"库里已有同内容文档：{existing_name}")


async def seed_one(path: Path) -> SeedResult:
    """导入一篇文档并等入库完成；按内容 hash 去重，重复跑只跳过。"""
    suffix = path.suffix.lower()
    content_hash = storage.digest(path)
    existing = await db.find_by_hash(content_hash)
    if existing is not None and existing.status == "ready":
        return _skip_existing(path, existing.name)

    if existing is None:
        doc_id = await _insert_record(path, content_hash, suffix)
        state: SeedState = "created"
    else:
        # 上次中断（pending / parsing / failed）：复用同一条记录重跑，
        # content_hash 有唯一约束，不能再插一条
        reused_id = await _reuse_record(path, content_hash, suffix, str(existing.id))
        if reused_id is None:
            return SeedResult(path, "failed", "记录存在但读取失败")
        doc_id = reused_id
        state = "repaired"

    await ingest_document({}, doc_id)
    row = await db.find_document(doc_id)
    if row is None:
        return SeedResult(path, "failed", "入库后记录消失")
    if row.status != "ready":
        return SeedResult(path, "failed", row.error or f"状态 {row.status}")
    return SeedResult(path, state, f"已就绪：{row.name}")


async def run_all(files: list[Path], jobs: int) -> list[SeedResult]:
    """按 --jobs 并发导入；单篇失败只记录，不拖垮整批。"""
    semaphore = asyncio.Semaphore(jobs)

    async def worker(path: Path) -> SeedResult:
        async with semaphore:
            try:
                result = await seed_one(path)
            except Exception as exc:  # noqa: BLE001 - 汇总到最后的失败数，逐篇给出原因
                result = SeedResult(path, "failed", f"{type(exc).__name__}: {exc}")
            print(f"[{result.state}] {result.path.name}：{result.detail}")
            return result

    return list(await asyncio.gather(*(worker(path) for path in files)))


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入 evals/fixtures 里的公开评测语料")
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[FIXTURES_DIR],
        help=f"文件或目录；默认 {FIXTURES_DIR}",
    )
    parser.add_argument("--jobs", type=int, default=1, help="并发导入数，默认 1")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs 至少为 1")
    return args


async def run(files: list[Path], jobs: int) -> list[SeedResult]:
    """建表、对账索引后导入；无论成功失败都释放连接。"""
    try:
        await wait_for_db()
        await init_schema()
        await es_index.ensure_index()
        return await run_all(files, jobs)
    finally:
        await close_engine()
        await es.close()
        await providers.close_client()
        await observability.shutdown()


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：0 全部成功，1 有文档失败，2 参数或依赖错误。"""
    args = _parse_args(argv)
    if settings.embedding_provider == "stub":
        print("EMBEDDING_PROVIDER=stub 导入的向量不能用于评测，请配置真实 embedding 后再跑")
        return 2
    setup_logging()
    try:
        files = find_files(args.paths)
    except ValueError as exc:
        print(exc)
        return 2
    if not files:
        print("没有找到可导入的文件")
        return 2

    try:
        results = asyncio.run(run(files, args.jobs))
    except Exception as exc:  # noqa: BLE001 - 依赖没起来时给可执行的提示，而不是整屏栈
        print(f"导入失败（PG / ES / embedding 是否就绪？）：{type(exc).__name__}: {exc}")
        return 2

    counts = Counter(result.state for result in results)
    print(
        f"完成：新增 {counts['created']}，修复 {counts['repaired']}，"
        f"跳过 {counts['skipped']}，失败 {counts['failed']}"
    )
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
