"""Backward-compatible re-exports from ``logicore.utils.files``."""

from logicore.utils.files import atomic_write_bytes, file_version, merge_ranges, path_key

__all__ = ["merge_ranges", "atomic_write_bytes", "file_version", "path_key"]
