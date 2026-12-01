from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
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
                "testsrc=duration=2:size=96x64:rate=3", "-f", "lavfi", "-i",
                "sine=frequency=440:duration=2", "-c:v", "mpeg4", "-c:a", "aac",
                "-shortest", "-y", str(video),
            ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            result = ingest_videos(str(source), str(dataset_root), clip_seconds=1)
            self.assertEqual(result["clips_added"], 2)
            with VDEFDataset(str(dataset_root)) as dataset:
                item = dataset[0]
                self.assertTrue(item["video"].startswith(b"\xff\xd8"))
                self.assertEqual(len(item["audio_pcm_s16le"]) % 2, 0)
                self.assertEqual(item["timeline"]["end"] - item["timeline"]["start"], 1)
            engine = Engine.open(str(dataset_root))
            self.assertEqual(engine.stats()["clips"], 2)
            engine.close()


if __name__ == "__main__":
    unittest.main()
