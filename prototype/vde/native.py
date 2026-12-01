"""Optional Rust batch reader; pure Python remains the fallback."""
try:
    from ._native import read_extents as _read_extents
except ImportError:
    try:
        # A Cargo-only maturin build installs the extension as top-level _native.
        from _native import read_extents as _read_extents
    except ImportError:
        _read_extents = None

AVAILABLE = _read_extents is not None


def read_extents(path, extents, segment_size):
    if _read_extents is None:
        return None
    try:
        return _read_extents(path, extents, segment_size)
    except ValueError as exc:
        message = str(exc)
        if message.startswith(("segment read failed:", "segment seek failed:")):
            raise OSError(message) from exc
        from .engine import CorruptChunkError
        raise CorruptChunkError(message) from exc
