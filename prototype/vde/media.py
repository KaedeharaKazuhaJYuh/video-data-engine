"""Ingest fixed-duration clips from local videos with FFmpeg/FFprobe.

The video Track stores one JPEG frame sampled at each clip midpoint. The audio
Track stores mono 16 kHz signed 16-bit PCM for the same interval when present.
The text Track stores a JSON time-alignment record, not an ASR transcript.
"""

from __future__ import annotations

import json
import math
from fractions import Fraction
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
    streams = data.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    video_duration = float(video_stream.get("duration", duration))
    frame_rate = 0.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            frame_rate = float(Fraction(video_stream.get(key, "0/0")))
        except (ValueError, ZeroDivisionError):
            frame_rate = 0.0
        if frame_rate > 0:
            break
    frame_interval = 1.0 / frame_rate if frame_rate > 0 else 0.0
    video_start = float(video_stream.get("start_time", 0) or 0)
    last_video_frame = max(video_start, video_start + video_duration - frame_interval) if frame_interval else video_start + video_duration
    return {"duration": duration, "last_video_frame": last_video_frame,
            "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


def ingest_videos(source: str, dataset: str, clip_seconds: float = 2.0,
                  ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> dict:
    if clip_seconds <= 0:
        raise ValueError("clip_seconds must be positive")
    ffmpeg_path, ffprobe_path = shutil.which(ffmpeg), shutil.which(ffprobe)
    if not ffmpeg_path or not ffprobe_path:
        raise RuntimeError("FFmpeg and FFprobe must be installed and on PATH")
    source_root = Path(source).resolve()
    files = sorted(p for p in source_root.rglob("*") if p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"})
    if not files:
        raise ValueError(f"no supported video files found under {source}")
    engine = Engine.open(dataset, create=not (Path(dataset) / "MANIFEST").exists())
    added = 0
    try:
        for path in files:
            info = _probe(path, ffprobe_path)
            count = max(1, math.ceil((info["duration"] - 1e-9) / clip_seconds))
            video_id = path.relative_to(source_root).as_posix()
            for i in range(count):
                t0 = i * clip_seconds
                t1 = min((i + 1) * clip_seconds, info["duration"])
                if t1 <= t0:
                    continue
                midpoint = (t0 + t1) / 2
                sample_time = min(midpoint, info["last_video_frame"])
                frame = _run([ffmpeg_path, "-v", "error", "-i", str(path),
                              "-ss", f"{sample_time:.6f}", "-frames:v", "1", "-f", "image2pipe",
                              "-vcodec", "mjpeg", "pipe:1"])
                if not frame:
                    raise RuntimeError(f"FFmpeg returned an empty frame for {path} at {midpoint:.3f}s")
                tracks = {"video": frame,
                          "text": json.dumps({"source": video_id, "start": t0,
                                              "end": t1, "sample_time": sample_time},
                                             separators=(",", ":")).encode("utf-8")}
                if info["has_audio"]:
                    audio = _run([ffmpeg_path, "-v", "error", "-i", str(path),
                                  "-ss", f"{t0:.6f}", "-t", f"{t1-t0:.6f}", "-vn",
                                  "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"])
                    tracks["audio"] = audio
                engine.add_clip(video_id, t0, t1, tracks,
                                {"source_id": video_id, "clip_index": i,
                                 "has_audio": info["has_audio"]})
                added += 1
    finally:
        engine.close()
    return {"videos": len(files), "clips_added": added, "dataset": str(Path(dataset).resolve()),
            "clip_seconds": clip_seconds}
