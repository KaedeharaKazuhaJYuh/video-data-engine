"""FFmpeg-backed local video ingest command."""

from __future__ import annotations

import argparse
import json

from .media import ingest_videos


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest local video files into VDEF Clips")
    parser.add_argument("source", help="folder containing video files")
    parser.add_argument("dataset", help="VDEF output directory")
    parser.add_argument("--clip-seconds", type=float, default=2.0)
    args = parser.parse_args()
    print(json.dumps(ingest_videos(args.source, args.dataset, args.clip_seconds), indent=2))


if __name__ == "__main__":
    main()
