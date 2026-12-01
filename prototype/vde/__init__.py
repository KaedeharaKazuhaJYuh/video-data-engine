"""VDEF：面向多模态视频预训练的 Clip 原生数据引擎（参考实现）。"""

from .engine import ClipNotFound, CorruptChunkError, Engine, Snapshot, VDEFError, FORMAT_VERSION

__version__ = "0.1.0"
__all__ = ["Engine", "Snapshot", "VDEFError", "ClipNotFound", "CorruptChunkError", "FORMAT_VERSION"]
