"""Profile real local-video ingestion and a small self-supervised PyTorch run.

Example from prototype/:
  python -m bench.train_probe --videos /data/authorized-videos \
    --dataset /data/vdef-corpus --device cuda --workers 4 --steps 500

This is an end-to-end pipeline probe, not a benchmark on a bundled corpus.
"""
from __future__ import annotations

import argparse
import io
import json
import statistics
import time
from pathlib import Path


class DecodedFrameDataset:
    """Decode each VDEF JPEG in the DataLoader worker."""

    def __init__(self, root: str):
        from vde.torch_dataset import VDEFDataset
        self.base = VDEFDataset(root)

    def __len__(self):
        return len(self.base)

    def __getitem__(self, index):
        import torch
        from PIL import Image
        item = self.base[index]
        with Image.open(io.BytesIO(item["video"])) as image:
            image = image.convert("RGB").resize((224, 224))
            pixels = bytearray(image.tobytes())
        frame = torch.frombuffer(pixels, dtype=torch.uint8).reshape(224, 224, 3)
        return frame.permute(2, 0, 1).float().div_(255.0)


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = (len(ordered) - 1) * p / 100
    low = int(index)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--videos", required=True, help="local licensed video directory")
    parser.add_argument("--dataset", required=True, help="VDEF output or existing dataset")
    parser.add_argument("--clip-seconds", type=float, default=2.0)
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--out", default="bench/real_training_probe.json")
    args = parser.parse_args()
    if args.workers < 0 or args.batch_size < 1 or args.steps < 1:
        parser.error("workers must be nonnegative; batch size and steps must be positive")

    try:
        import torch
        import torch.nn as nn
        from torch.utils.data import DataLoader
        from PIL import Image  # noqa: F401
    except ImportError as exc:
        raise SystemExit("Install optional dependencies: pip install torch Pillow") from exc

    from vde.media import ingest_videos
    dataset_path = Path(args.dataset)
    ingest_report = None
    if not (dataset_path / "MANIFEST").exists():
        ingest_report = ingest_videos(args.videos, args.dataset, args.clip_seconds)
    if args.device == "cuda" and not torch.cuda.is_available():
        raise SystemExit("--device cuda requested but CUDA is unavailable")
    device = ("cuda" if torch.cuda.is_available() else "cpu") if args.device == "auto" else args.device

    dataset = DecodedFrameDataset(args.dataset)
    loader = DataLoader(dataset, batch_size=args.batch_size, shuffle=True,
                        num_workers=args.workers, persistent_workers=args.workers > 0,
                        multiprocessing_context="spawn" if args.workers > 0 else None,
                        pin_memory=device == "cuda", drop_last=False)
    model = nn.Sequential(
        nn.Conv2d(3, 8, kernel_size=3, padding=1), nn.ReLU(),
        nn.Conv2d(8, 3, kernel_size=3, padding=1), nn.Sigmoid(),
    ).to(device)
    optimizer = torch.optim.Adam(model.parameters(), lr=1e-3)
    loss_fn = nn.MSELoss()
    iterator = iter(loader)
    loader_wait_ms, step_ms, samples = [], [], 0
    start_all = time.perf_counter()
    try:
        for step in range(args.steps):
            start = time.perf_counter()
            try:
                batch = next(iterator)
            except StopIteration:
                iterator = iter(loader)
                batch = next(iterator)
            loader_wait_ms.append((time.perf_counter() - start) * 1000)
            start = time.perf_counter()
            batch = batch.to(device, non_blocking=device == "cuda")
            optimizer.zero_grad(set_to_none=True)
            output = model(batch)
            loss = loss_fn(output, batch)
            loss.backward()
            optimizer.step()
            if device == "cuda":
                torch.cuda.synchronize()
            step_ms.append((time.perf_counter() - start) * 1000)
            samples += len(batch)
    finally:
        del iterator, loader
        dataset.base.close()
    elapsed = time.perf_counter() - start_all
    report = {
        "mode": "real-video self-supervised reconstruction pipeline probe",
        "source": str(Path(args.videos).resolve()),
        "dataset": str(dataset_path.resolve()),
        "ingest": ingest_report,
        "device": device,
        "cuda_name": torch.cuda.get_device_name(0) if device == "cuda" else None,
        "workers": args.workers,
        "batch_size": args.batch_size,
        "steps": args.steps,
        "samples": samples,
        "loader_wait_ms": {f"p{p}": round(pct(loader_wait_ms, p), 3) for p in (50, 95, 99)},
        "train_step_ms": {f"p{p}": round(pct(step_ms, p), 3) for p in (50, 95, 99)},
        "samples_per_second": round(samples / max(elapsed, 1e-12), 3),
        "elapsed_seconds": round(elapsed, 3),
        "limits": "Small randomly initialized convolutional autoencoder measures pipeline readiness, not model quality or a production training workload. No video data is uploaded.",
    }
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(report, indent=2)
    target.write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
