"""Optional PyTorch Dataset adapter for a VDEF snapshot."""

from __future__ import annotations

import json

from .engine import Engine

try:
    from torch.utils.data import Dataset
except ImportError:  # Keep the storage prototype usable without PyTorch.
    class Dataset:  # type: ignore[no-redef]
        pass


class VDEFDataset(Dataset):
    """Reads immutable metadata and Track bytes from a retained snapshot.

    Returned payloads are bytes so callers can choose their decoder and
    augmentation pipeline. Keep the dataset alive for the training job and do
    not compact its Engine while the snapshot is in use.
    """

    def __init__(self, root: str, clip_ids: list[str] | None = None):
        self.root = str(root)
        self.engine = Engine.open(self.root)
        self.snapshot = self.engine.snapshot()
        # Keep the default sequential index implicit. Spawn workers then read
        # one clip ID at a time from Snapshot's file-backed metadata store.
        self.clip_ids = list(clip_ids) if clip_ids is not None else None

    def __getstate__(self) -> dict:
        # Spawn workers receive only the immutable snapshot view and reopen no
        # Engine, avoiding pickling locks, WAL state, or writable handles.
        state = self.__dict__.copy()
        state["engine"] = None
        return state

    def __len__(self) -> int:
        return len(self.clip_ids) if self.clip_ids is not None else self.snapshot.clip_count()

    def __getitem__(self, index: int) -> dict:
        clip_id = (self.clip_ids[index] if self.clip_ids is not None
                   else self.snapshot.clip_id_at(index))
        tracks = self.snapshot.get_clip(clip_id)
        metadata = json.loads(tracks["text"].decode("utf-8")) if "text" in tracks else {}
        attrs = self.snapshot.attrs(clip_id)
        return {"clip_id": clip_id, "video": tracks.get("video"),
                "audio_pcm_s16le": tracks.get("audio"),
                "timeline": metadata, "attrs": attrs}

    def close(self) -> None:
        if self.snapshot is not None:
            self.snapshot.close()
            self.snapshot = None
        if self.engine is not None:
            self.engine.close()
            self.engine = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def require_torch() -> None:
    try:
        import torch  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Install the optional PyTorch dependency to use DataLoader") from exc
