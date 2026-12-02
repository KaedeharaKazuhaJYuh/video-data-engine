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
import tempfile
from pathlib import Path

from .engine import Engine


def _run(args: list[str], timeout: int = 120) -> bytes:
    result = subprocess.run(args, check=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    return result.stdout


def _iter_jpegs(stream, chunk_size: int = 64 * 1024):
    """Yield complete JPEGs from an image2pipe stream without buffering the video."""
    buffer = bytearray()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        buffer.extend(chunk)
        while True:
            start = buffer.find(b"\xff\xd8")
            if start < 0:
                if len(buffer) > 1:
                    del buffer[:-1]
                break
            end = buffer.find(b"\xff\xd9", start + 2)
            if end < 0:
                if start:
                    del buffer[:start]
                break
            yield bytes(buffer[start:end + 2])
            del buffer[:end + 2]
    if buffer:
        raise RuntimeError("FFmpeg image2pipe ended with a truncated JPEG")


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
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
    raw_audio_start = audio_stream.get("start_time")
    audio_start = (float(raw_audio_start)
                   if raw_audio_start not in (None, "N/A") else video_start)
    audio_offset = audio_start - video_start
    last_video_frame = max(video_start, video_start + video_duration - frame_interval) if frame_interval else video_start + video_duration
    return {"duration": duration, "first_video_frame": video_start,
            "last_video_frame": last_video_frame, "audio_start": audio_start,
            "audio_offset": audio_offset, "has_audio": bool(audio_stream)}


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
            duration = info["duration"]
            count = max(1, math.ceil((duration - 1e-9) / clip_seconds))
            video_id = path.relative_to(source_root).as_posix()
            intervals = []
            for index in range(count):
                t0 = index * clip_seconds
                t1 = min((index + 1) * clip_seconds, duration)
                if t1 > t0:
                    midpoint = (t0 + t1) / 2
                    sample_time = (info["first_video_frame"] if duration <= clip_seconds
                               else min(midpoint, info["last_video_frame"]))
                    intervals.append((index, t0, t1, sample_time))
            if not intervals:
                continue

            with tempfile.TemporaryDirectory(prefix="vdef-decode-") as temp:
                temp_root = Path(temp)
                audio_path = temp_root / "audio.pcm"
                if duration <= clip_seconds:
                    # Extremely short sources may not reach the nominal fps
                    # filter timestamp. Select their first real frame instead.
                    video_filter = r"select=eq(n\,0)"
                else:
                    video_sample_start = clip_seconds / 2
                    video_filter = f"fps=1/{clip_seconds:.12g}:start_time={video_sample_start:.12g}"
                command = [
                    ffmpeg_path, "-v", "error", "-i", str(path),
                    "-map", "0:v:0", "-vf", video_filter, "-an",
                    "-c:v", "mjpeg", "-q:v", "3", "-pix_fmt", "yuvj420p", "-strict", "unofficial",
                    "-frames:v", str(len(intervals)),
                    "-f", "image2pipe", "pipe:1",
                ]
                if info["has_audio"]:
                    command += [
                        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                        "-af", f"asetpts=PTS-STARTPTS+{info['audio_offset']:.12g}/TB,aresample=async=1:first_pts=0",
                        "-f", "s16le", str(audio_path),
                    ]
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                frame_paths = []
                try:
                    assert process.stdout is not None
                    for frame in _iter_jpegs(process.stdout):
                        if len(frame_paths) >= len(intervals):
                            break
                        frame_path = temp_root / f"frame-{len(frame_paths):08d}.jpg"
                        frame_path.write_bytes(frame)
                        frame_paths.append(frame_path)
                    stderr = process.stderr.read() if process.stderr is not None else b""
                    returncode = process.wait(timeout=300)
                    if process.stdout is not None:
                        process.stdout.close()
                    if process.stderr is not None:
                        process.stderr.close()
                except Exception:
                    process.kill()
                    process.wait()
                    raise
                if returncode != 0:
                    raise RuntimeError(
                        f"FFmpeg decode failed for {path}: {stderr.decode('utf-8', 'replace')[-2000:]}"
                    )
                if not frame_paths:
                    raise RuntimeError(f"FFmpeg returned no frames for {path}")
                while len(frame_paths) < len(intervals):
                    # A short tail may end between video frames. Reuse the last
                    # decoded frame while preserving the exact Clip time range.
                    duplicate = temp_root / f"frame-{len(frame_paths):08d}.jpg"
                    duplicate.write_bytes(frame_paths[-1].read_bytes())
                    frame_paths.append(duplicate)

                audio_file = open(audio_path, "rb") if info["has_audio"] else None
                try:
                    for frame_path, (index, t0, t1, sample_time) in zip(frame_paths, intervals):
                        tracks = {
                            "video": frame_path.read_bytes(),
                            "text": json.dumps(
                                {"source": video_id, "start": t0, "end": t1,
                                 "sample_time": sample_time,
                                 "video_pts_time": info["first_video_frame"] + sample_time,
                                 "audio_start_offset": info["audio_offset"]},
                                separators=(",", ":"),
                            ).encode("utf-8"),
                        }
                        if audio_file is not None:
                            start_sample = round(t0 * 16000)
                            sample_count = round((t1 - t0) * 16000)
                            audio_file.seek(start_sample * 2)
                            audio_pcm = audio_file.read(sample_count * 2)
                            tracks["audio"] = audio_pcm.ljust(sample_count * 2, b"\x00")
                        engine.add_clip(
                            video_id, t0, t1, tracks,
                            {"source_id": video_id, "clip_index": index,
                             "has_audio": info["has_audio"]},
                        )
                        added += 1
                finally:
                    if audio_file is not None:
                        audio_file.close()
    finally:
        engine.close()
    return {"videos": len(files), "clips_added": added, "dataset": str(Path(dataset).resolve()),
            "clip_seconds": clip_seconds, "decode_processes": len(files)}
