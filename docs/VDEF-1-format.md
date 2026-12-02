# VDEF-1 on-disk format and durability protocol

This document is the normative contract implemented by `prototype/vde/engine.py`. Integers in binary chunks are unsigned little-endian. JSON is canonical UTF-8 with sorted keys and compact separators.

## File set

| File | Role |
| --- | --- |
| `MANIFEST` | Atomic root: format, visible version, Catalog filename, committed Segment IDs and byte lengths |
| `catalog.NNNNNN.json` | Full Clip metadata at one checkpoint version |
| `wal.log` | Newline-delimited operations after the Catalog checkpoint |
| `seg-NNNNNN.vdchunk` | Append-only Track chunks |

Segment IDs are monotonically allocated within one Engine lifetime. Compaction output receives a disjoint ID range. Recovery sets the allocator above every Segment listed by the committed Manifest.

## Chunk layout

Each chunk is a 12-byte header followed by exactly `payload_length` bytes.

| Offset | Width | Field | Contract |
| ---: | ---: | --- | --- |
| 0 | 4 | payload CRC-32 | IEEE CRC-32 |
| 4 | 4 | payload length | At most 64 MiB |
| 8 | 1 | Track ID | 1 video, 2 audio, 3 text, 4 meta |
| 9 | 1 | flags | Zero in VDEF-1 |
| 10 | 2 | reserved | Zero |

An extent stores Segment ID, payload offset, payload length and CRC. The header begins 12 bytes before the payload offset. Readers validate committed Segment length, header length, requested Track ID, flags/reserved fields and both CRC values.

The default Segment limit is 64 MiB. Header plus payload must fit wholly inside one Segment.

## Manifest and Catalog

`MANIFEST.format` is `1`. `MANIFEST.version` is the structural visible version. `MANIFEST.catalog` is a basename in the dataset directory. Every Segment entry contains a positive unique ID, basename and committed byte length. Paths containing a directory component are invalid.

A Catalog contains `version` and `clips`. A Clip has an ID, video ID, finite `t0 < t1`, Track extent map, attributes and creation time. Attributes accept JSON-compatible values, finite floats, string dictionary keys and at most 32 nesting levels.

Publication writes and fsyncs a temporary file, atomically replaces the destination, then fsyncs the parent directory where supported. If replace becomes visible but directory fsync fails, the API raises `CommitUncertainError`; the Engine blocks more writes until reopen.

## WAL compatibility matrix

| Envelope | Representation | Recovery rule |
| --- | --- | --- |
| format 0 | Raw operation object | Legacy read compatibility; structural commit requires Manifest coverage |
| format 1 | `{record, crc32}` or explicit `format: 1` | CRC checked; structural commit requires Manifest coverage |
| format 2 | `{format: 2, record, crc32}` | Current writer format; a complete `set_attrs` record is itself the commit point after WAL fsync |

Unknown envelope versions, unknown fields in committed envelopes or operations, CRC mismatch, invalid operation semantics, and version gaps in the committed range fail closed. A malformed/torn uncommitted tail is discarded. Versions must be contiguous from Catalog version plus one.

For `add_clip`, `set_track`, and `del_clip`, Segment bytes are flushed before WAL append; WAL is flushed before Manifest publication. For format-2 `set_attrs`, no Segment or Manifest change is needed: the checksummed WAL record becomes visible after WAL fsync. Checkpoint writes a new Catalog, publishes its Manifest, then truncates WAL. Catalog serialization runs outside the Engine global lock; if the version changes before publication, that attempt is discarded and WAL remains authoritative.

Cross-version writers must continue emitting format 2 until a new envelope version has a separately documented compatibility and migration rule. Changing the chunk header, byte order, CRC, Track IDs, or Catalog semantics requires a new disk format, not only a WAL envelope version.

## Compaction and Snapshot lifetime

Compaction may select all Segments or a bounded subset using `max_segments` and `max_input_bytes`. Selected source files are pinned while copied. Publication preserves every current Segment outside the selected input set, including concurrently created append targets. Only selected input IDs can be retired by that pass.

Snapshots pin their referenced Segment files. Compaction can publish while Snapshots are active; old files move to the retired set and are unlinked only after the final reader/Snapshot/Compaction pin is released. A crash before publication leaves staged outputs unreferenced; a crash after Manifest publication recovers the new mapping.

## Recovery

1. Read and validate Manifest and its Catalog.
2. Validate every committed Segment exists and is at least its committed length.
3. Replay the contiguous, compatible WAL suffix.
4. Reject missing/corrupt committed records; discard only an uncommitted torn tail.
5. Truncate Segment bytes beyond committed lengths.
6. Rebuild indexes and advance Clip/Segment allocators.

VDEF-1 is a single-process, single-writer format. Multi-process writers and distributed/object-store commit protocols are outside this contract.
