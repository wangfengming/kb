import hashlib
import shutil
from pathlib import Path

from kb.common.config import settings


class Storage:
    """本地目录实现；将来换 OSS 只改这里。"""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or settings.data_dir / "files"
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, content_hash: str, suffix: str = "") -> Path:
        return self.root / (content_hash + suffix)

    def path_of(self, storage_key: str) -> Path:
        """按 documents.storage_key（内容哈希 + 后缀）定位已保存的文件。"""
        return self.root / storage_key

    def save_stream(self, src: str | Path, content_hash: str, suffix: str = "") -> Path:
        """把已落盘的文件挪到内容寻址位置；同 hash 直接复用。"""
        target = self.path_for(content_hash, suffix)
        if target.exists():
            Path(src).unlink(missing_ok=True)
            return target
        shutil.move(str(src), target)
        return target

    def digest(self, path: Path) -> str:
        h = hashlib.sha256()
        with Path(path).open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    def delete(self, key: str) -> None:
        self.path_of(key).unlink(missing_ok=True)


storage = Storage()
