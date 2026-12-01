"""VDEF：面向多模态视频预训练的 Clip 原生数据引擎（参考实现）。"""

from pkgutil import extend_path

# Include the site-packages/vde directory where maturin installs _native.
__path__ = extend_path(__path__, __name__)

from .engine import ClipNotFound, CorruptChunkError, Engine, Snapshot, VDEFError, FORMAT_VERSION

__version__ = "0.1.0"
__all__ = ["Engine", "Snapshot", "VDEFError", "ClipNotFound", "CorruptChunkError", "FORMAT_VERSION"]
