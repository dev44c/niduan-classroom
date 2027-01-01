"""Local storage facade for Community Edition."""
from .backend import LocalBackend, ObjectNotFound, StatResult, StorageError, StorageUnavailable, VerifyFailed
from .service import StorageService, get_storage, reset_storage_for_tests

__all__ = [
    "LocalBackend",
    "ObjectNotFound",
    "StatResult",
    "StorageError",
    "StorageService",
    "StorageUnavailable",
    "VerifyFailed",
    "get_storage",
    "reset_storage_for_tests",
]
