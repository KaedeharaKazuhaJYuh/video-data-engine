"""Optional Rust batch reader; pure Python remains the fallback."""
try:
    from ._native import read_extents as _read_extents
except ImportError:
    _read_extents = None

AVAILABLE = _read_extents is not None

def read_extents(path, extents, segment_size):
    if _read_extents is None:
        return None
    try:
        return _read_extents(path, extents, segment_size)
    except ValueError as exc:
        from .engine import CorruptChunkError
        raise CorruptChunkError(str(exc)) from exc
