from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import math
import struct
import unittest
from pathlib import Path

from vde.engine import Engine
from vde.media import ingest_videos
from vde.torch_dataset import VDEFDataset


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools unavailable")
class MediaIntegrationTest(unittest.TestCase):
    def test_ffmpeg_ingest_and_snapshot_dataset(self):
        with tempfile.TemporaryDirectory(prefix="vdef-media-test-") as tmp:
            root = Path(tmp)
            source = root / "input"
            dataset_root = root / "dataset"
            source.mkdir()
            video = source / "sample.mp4"
            subprocess.run([
                shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                "testsrc=duration=2.5:size=96x64:rate=3", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=2.5", "-c:v", "mpeg4", "-c:a", "aac",
                "-shortest", "-y", str(video),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            result = ingest_videos(str(source), str(dataset_root), clip_seconds=1)
            self.assertEqual(result["clips_added"], 3)
            self.assertEqual(result["decode_processes"], 1)
            with VDEFDataset(str(dataset_root)) as dataset:
                item = dataset[0]
                self.assertTrue(item["video"].startswith(b"\xff\xd8"))
                self.assertEqual(len(item["audio_pcm_s16le"]) % 2, 0)
                self.assertEqual(item["timeline"]["end"] - item["timeline"]["start"], 1)
            engine = Engine.open(str(dataset_root))
            self.assertEqual(engine.stats()["clips"], 3)
            clip_ids = engine.query()
            last = engine._clips[clip_ids[-1]]
            self.assertEqual(last["t1"], 2.5)
            self.assertEqual(last["t1"] - last["t0"], 0.5)
            self.assertEqual(last["video"], "sample.mp4")
            engine.close()

    def test_audio_pcm_is_aligned_to_video_pts_origin(self):
        with tempfile.TemporaryDirectory(prefix="vdef-pts-audio-") as tmp:
            root = Path(tmp)
            source = root / "input"
            source.mkdir()
            video = source / "offset-audio.mkv"
            subprocess.run([
                shutil.which("ffmpeg"), "-v", "error",
                "-f", "lavfi", "-i", "testsrc=duration=3:size=96x64:rate=10",
                "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "mpeg4",
                "-c:a", "pcm_s16le", "-shortest", "-y", str(video),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            dataset_root = root / "dataset"
            ingest_videos(str(source), str(dataset_root), clip_seconds=1)
            with VDEFDataset(str(dataset_root)) as dataset:
                item = dataset[0]
                pcm = item["audio_pcm_s16le"]
                self.assertEqual(len(pcm), 16000 * 2)
                early_count = 3000
                early = struct.unpack(f"<{early_count}h", pcm[:early_count * 2])
                tone_start = 10000
                tone_count = 3000
                tone = struct.unpack(f"<{tone_count}h",
                                     pcm[tone_start * 2:(tone_start + tone_count) * 2])
                early_rms = math.sqrt(sum(sample * sample for sample in early) / early_count)
                tone_rms = math.sqrt(sum(sample * sample for sample in tone) / tone_count)
                self.assertLess(early_rms, 2.0)
                self.assertGreater(tone_rms, 100.0)
                self.assertAlmostEqual(item["timeline"]["audio_start_offset"], 0.5, delta=0.05)
                self.assertAlmostEqual(item["timeline"]["video_pts_time"], 0.5, delta=0.05)

    def test_duplicate_basenames_get_distinct_video_ids(self):
        with tempfile.TemporaryDirectory(prefix="vdef-media-ids-") as tmp:
            root = Path(tmp)
            source = root / "input"
            (source / "left").mkdir(parents=True)
            (source / "right").mkdir(parents=True)
            for path in (source / "left" / "same.mp4", source / "right" / "same.mp4"):
                subprocess.run([
                    shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=0.6:size=64x48:rate=2", "-an", "-c:v", "mpeg4",
                    "-y", str(path),
                ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            dataset_root = root / "dataset"
            result = ingest_videos(str(source), str(dataset_root), clip_seconds=1)
            self.assertEqual(result["videos"], 2)
            engine = Engine.open(str(dataset_root))
            try:
                self.assertEqual({rec["video"] for rec in engine._clips.values()},
                                 {"left/same.mp4", "right/same.mp4"})
            finally:
                engine.close()

    @unittest.skipUnless(importlib.util.find_spec("torch"), "PyTorch unavailable")
    def test_pytorch_dataloader_batches_ffmpeg_media(self):
        from torch.utils.data import DataLoader
        with tempfile.TemporaryDirectory(prefix="vdef-loader-test-") as tmp:
            root = Path(tmp)
            source = root / "input"
            source.mkdir()
            video = source / "sample.mp4"
            subprocess.run([
                shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                "testsrc=duration=2.5:size=96x64:rate=3", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=2.5", "-c:v", "mpeg4", "-c:a", "aac",
                "-shortest", "-y", str(video),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            dataset_root = root / "dataset"
            ingest_videos(str(source), str(dataset_root), clip_seconds=1)
            with VDEFDataset(str(dataset_root)) as dataset:
                loader = DataLoader(dataset, batch_size=2, shuffle=False, num_workers=2, multiprocessing_context="spawn")
                batch = next(iter(loader))
                self.assertEqual(len(batch["clip_id"]), 2)
                self.assertTrue(all(item.startswith(b"\xff\xd8") for item in batch["video"]))
                self.assertEqual(batch["timeline"]["start"].shape[0], 2)
                self.assertIsInstance(batch["audio_pcm_s16le"][0], bytes)


if __name__ == "__main__":
    unittest.main()
