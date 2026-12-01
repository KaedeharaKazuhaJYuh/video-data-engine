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
        self.engine = Engine.open(root)
        self.snapshot = self.engine.snapshot()
        self.clip_ids = clip_ids or self.snapshot.clip_ids()

    def __len__(self) -> int:
        return len(self.clip_ids)

    def __getitem__(self, index: int) -> dict:
        clip_id = self.clip_ids[index]
        tracks = self.snapshot.get_clip(clip_id)
        metadata = json.loads(tracks["text"].decode("utf-8")) if "text" in tracks else {}
        attrs = self.snapshot.attrs(clip_id)
        return {"clip_id": clip_id, "video": tracks.get("video"),
                "audio_pcm_s16le": tracks.get("audio"),
                "timeline": metadata, "attrs": attrs}

    def close(self) -> None:
        self.snapshot = None
        self.engine.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def require_torch() -> None:
    try:
        import torch  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Install the optional PyTorch dependency to use DataLoader") from exc
