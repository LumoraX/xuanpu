"""对象存储抽象：本机目录与 S3 兼容两种实现。"""

from __future__ import annotations

from server.kernel.storage.objectstore.base import ObjectNotFoundError, ObjectStore, validate_key
from server.kernel.storage.objectstore.local import LocalObjectStore
from server.kernel.storage.objectstore.s3 import S3ObjectStore, S3Settings

__all__ = [
    "LocalObjectStore",
    "ObjectNotFoundError",
    "ObjectStore",
    "S3ObjectStore",
    "S3Settings",
    "validate_key",
]
