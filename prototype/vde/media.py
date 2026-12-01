"""Ingest fixed-duration clips from local videos with FFmpeg/FFprobe.

The video Track stores one JPEG frame sampled at each clip midpoint. The audio
Track stores mono 16 kHz signed 16-bit PCM for the same interval when present.
The text Track stores a JSON time-alignment record, not an ASR transcript.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .engine import Engine


def _run(args: list[str], timeout: int = 120) -> bytes:
    result = subprocess.run(args, check=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    return result.stdout


def _probe(path: Path, ffprobe: str) -> dict:
    raw = _run([ffprobe, "-v", "error", "-show_streams", "-show_format",
                "-of", "json", str(path)])
    data = json.loads(raw)
    duration = float(data.get("format", {}).get("duration", 0))
    if duration <= 0:
        durations = [float(s.get("duration", 0)) for s in data.get("streams", [])]
        duration = max(durations, default=0)
    if duration <= 0:
        raise ValueError(f"could not determine media duration: {path}")
    return {"duration": duration,
            "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", []))}


def ingest_videos(source: str, dataset: str, clip_seconds: float = 2.0,
                  ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> dict:
    if clip_seconds <= 0:
        raise ValueError("clip_seconds must be positive")
    ffmpeg_path, ffprobe_path = shutil.which(ffmpeg), shutil.which(ffprobe)
    if not ffmpeg_path or not ffprobe_path:
        raise RuntimeError("FFmpeg and FFprobe must be installed and on PATH")
    files = sorted(p for p in Path(source).rglob("*") if p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"})
    if not files:
        raise ValueError(f"no supported video files found under {source}")
    engine = Engine.open(dataset, create=not (Path(dataset) / "MANIFEST").exists())
    added = 0
    try:
        for path in files:
            info = _probe(path, ffprobe_path)
            count = int(info["duration"] // clip_seconds)
            if count == 0:
                count = 1
            for i in range(count):
                t0 = i * clip_seconds
                t1 = min((i + 1) * clip_seconds, info["duration"])
                if t1 <= t0:
                    continue
                midpoint = (t0 + t1) / 2
                frame = _run([ffmpeg_path, "-v", "error", "-ss", f"{midpoint:.6f}",
                              "-i", str(path), "-frames:v", "1", "-f", "image2pipe",
                              "-vcodec", "mjpeg", "pipe:1"])
                if not frame:
                    raise RuntimeError(f"FFmpeg returned an empty frame for {path} at {midpoint:.3f}s")
                tracks = {"video": frame,
                          "text": json.dumps({"source": path.name, "start": t0,
                                              "end": t1, "sample_time": midpoint},
                                             separators=(",", ":")).encode("utf-8")}
                if info["has_audio"]:
                    audio = _run([ffmpeg_path, "-v", "error", "-ss", f"{t0:.6f}",
                                  "-i", str(path), "-t", f"{t1-t0:.6f}", "-vn",
                                  "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"])
                    tracks["audio"] = audio
                engine.add_clip(path.name, t0, t1, tracks,
                                {"source_path": str(path.resolve()), "clip_index": i,
                                 "has_audio": info["has_audio"]})
                added += 1
    finally:
        engine.close()
    return {"videos": len(files), "clips_added": added, "dataset": str(Path(dataset).resolve()),
            "clip_seconds": clip_seconds}
