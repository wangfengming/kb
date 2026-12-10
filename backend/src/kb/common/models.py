"""ORM 公共基类；表模型按领域放在各包的 models.py。"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """所有表模型的公共基类；DDL 唯一事实源仍是 schema.sql。"""
