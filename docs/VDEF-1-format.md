# VDEF-1 Binary Format

This document defines the on-disk VDEF-1 representation implemented by `prototype/vde/engine.py`. All integer fields are unsigned and little-endian unless noted. JSON metadata is UTF-8.

## Files

- `MANIFEST` is the atomic commit point. It records format version, logical version, catalog filename, and committed segment sizes.
- `catalog.NNNNNN.json` maps Clip IDs to metadata and Track extents.
- `wal.log` contains newline-delimited UTF-8 JSON operations, each with a monotonically increasing integer `v`.
- `seg-NNNNNN.vdchunk` stores append-only chunks.

The manifest is replaced atomically after the WAL record is flushed. Segment bytes are flushed before the WAL commit. On recovery, only the contiguous WAL prefix from catalog version + 1 through manifest version is applied. Missing committed records are corruption. Uncommitted records and bytes beyond committed segment lengths are discarded.

## Chunk layout

Each chunk has a 12-byte header followed immediately by its payload.

| Offset | Width | Field | Encoding |
| ---: | ---: | --- | --- |
| 0 | 4 | payload CRC-32 | IEEE CRC-32, little-endian |
| 4 | 4 | payload length | unsigned little-endian |
| 8 | 1 | Track ID | 1 video, 2 audio, 3 text, 4 meta |
| 9 | 1 | flags | Must be zero in VDEF-1 |
| 10 | 2 | reserved | Must be zero |

Catalog extents store the Segment ID, payload offset (the header is immediately before it), payload length, and CRC-32. Readers verify extent bounds, header values, the requested Track ID, and payload CRC.

## Limits and metadata

The default maximum Segment is 64 MiB. A chunk including its header must fit within its Segment. Payloads are limited to 64 MiB. Clip intervals are finite and satisfy `t0 < t1`. Attributes are JSON-compatible nested dictionaries, lists, strings, booleans, finite numbers, or null. Dictionary keys must be strings and nesting is limited to 32 levels. Unknown Track IDs, nonzero reserved fields, unsafe metadata paths, and malformed catalog or manifest structures are rejected.

Changing the header layout, byte order, CRC, Track IDs, or metadata semantics requires a new format version.
