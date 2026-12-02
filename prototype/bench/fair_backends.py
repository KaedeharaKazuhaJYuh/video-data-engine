"""Concurrent, persistence-matched VDEF vs SQLite microbenchmark.

This compares the same keyed read/update trace, payload size, worker counts, and
per-operation durability on one runner. WebDataset and Lance remain separate
because their stream/commit semantics do not map to this row-update contract.
"""
from __future__ import annotations
import argparse, json, os, platform, random, sqlite3, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from vde.engine import Engine

def percentile(values, p):
    ordered=sorted(values)
    if not ordered: return 0.0
    x=(len(ordered)-1)*p/100; lo=int(x); hi=min(lo+1,len(ordered)-1)
    return ordered[lo]+(ordered[hi]-ordered[lo])*(x-lo)

def summary(values):
    return {f"p{p}":round(percentile(values,p),4) for p in (50,95,99)}

def seed_backends(root, clips, payload):
    vdef_root=root/"vdef"
    engine=Engine.open(str(vdef_root),create=True,sync=False)
    for i in range(clips):
        engine.add_clip(f"v{i//100:06d}",float(i%100),float(i%100+1),
                        {"video":payload},{"reviewed":False},f"c{i:08d}")
    engine.checkpoint(); engine.close()
    engine=Engine.open(str(vdef_root),sync=True)
    sqlite_path=root/"sqlite.db"
    conn=sqlite3.connect(sqlite_path)
    conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA synchronous=FULL")
    conn.execute("CREATE TABLE clips (clip_id TEXT PRIMARY KEY,payload BLOB NOT NULL,reviewed INTEGER NOT NULL)")
    conn.executemany("INSERT INTO clips VALUES (?, ?, 0)",
                     ((f"c{i:08d}",sqlite3.Binary(payload)) for i in range(clips)))
    conn.commit(); conn.close()
    return engine,sqlite_path

def make_trace(clips, operations, read_ratio, seed):
    rng=random.Random(seed+read_ratio); trace=[]
    for i in range(operations):
        kind="read" if rng.randrange(100)<read_ratio else "write"
        trace.append((kind,f"c{rng.randrange(clips):08d}",bool(i&1)))
    return trace

def run_backend(name,engine,sqlite_path,trace,readers,writers,payload_bytes):
    reads=[op for op in trace if op[0]=="read"]; writes=[op for op in trace if op[0]=="write"]
    read_queues=[reads[i::readers] for i in range(readers)]
    write_queues=[writes[i::writers] for i in range(writers)]
    start_event=threading.Event()
    def run_queue(queue,kind):
        connection=None
        if name=="SQLite":
            connection=sqlite3.connect(sqlite_path,timeout=60,isolation_level=None)
            connection.execute("PRAGMA synchronous=FULL")
        latencies=[]
        try:
            start_event.wait()
            for _,clip_id,value in queue:
                started=time.perf_counter()
                if name=="VDEF":
                    if kind=="read":
                        payload=engine.get_clip(clip_id,["video"])["video"]
                        attrs=engine.attrs(clip_id)
                        if len(payload)!=payload_bytes or "reviewed" not in attrs:
                            raise RuntimeError(f"VDEF read mismatch: {clip_id}")
                    else: engine.update_attrs(clip_id,{"reviewed":value})
                elif kind=="read":
                    row=connection.execute("SELECT payload,reviewed FROM clips WHERE clip_id=?",(clip_id,)).fetchone()
                    if row is None or len(row[0])!=payload_bytes: raise RuntimeError(f"SQLite read mismatch: {clip_id}")
                else:
                    connection.execute("UPDATE clips SET reviewed=? WHERE clip_id=?",(int(value),clip_id))
                latencies.append((time.perf_counter()-started)*1000)
        finally:
            if connection is not None: connection.close()
        return kind,latencies
    with ThreadPoolExecutor(max_workers=readers+writers) as pool:
        futures=[pool.submit(run_queue,q,"read") for q in read_queues]
        futures += [pool.submit(run_queue,q,"write") for q in write_queues]
        wall_start=time.perf_counter(); start_event.set()
        results=[f.result() for f in futures]
        elapsed=time.perf_counter()-wall_start
    read_ms=[v for k,vs in results if k=="read" for v in vs]
    write_ms=[v for k,vs in results if k=="write" for v in vs]
    return {"backend":name,"operations":len(trace),"reads":len(read_ms),"writes":len(write_ms),
            "elapsed_seconds":round(elapsed,4),"throughput_ops_per_second":round(len(trace)/max(elapsed,1e-12),2),
            "read_ms":summary(read_ms),"write_ms":summary(write_ms),
            "transaction_semantics":"per-operation durable update; VDEF sync=True, SQLite WAL synchronous=FULL"}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--clips",nargs="+",type=int,default=[1000])
    parser.add_argument("--operations",type=int,default=1000)
    parser.add_argument("--repeats",type=int,default=5)
    parser.add_argument("--read-ratios",nargs="+",type=int,default=[90,50,10])
    parser.add_argument("--readers",type=int,default=4); parser.add_argument("--writers",type=int,default=2)
    parser.add_argument("--payload-bytes",type=int,default=1024); parser.add_argument("--seed",type=int,default=41)
    parser.add_argument("--out",default="bench/fair-concurrency-results.json")
    args=parser.parse_args()
    if any(n<1 for n in args.clips) or args.operations<1 or args.repeats<1 or any(r<0 or r>100 for r in args.read_ratios) or args.readers<1 or args.writers<1 or args.payload_bytes<1:
        parser.error("invalid benchmark size, ratio, or worker count")
    results=[]
    for clips in args.clips:
        with tempfile.TemporaryDirectory(prefix="vdef-fair-concurrency-") as directory:
            engine,sqlite_path=seed_backends(Path(directory),clips,b"v"*args.payload_bytes)
            try:
                for ratio_index, ratio in enumerate(args.read_ratios):
                    for repetition in range(args.repeats):
                        seed = args.seed + repetition
                        trace = make_trace(clips, args.operations, ratio, seed)
                        order = ["VDEF", "SQLite"] if (ratio_index + repetition) % 2 == 0 else ["SQLite", "VDEF"]
                        measured = {}
                        for backend in order:
                            measured[backend] = (
                                run_backend("VDEF", engine, None, trace, args.readers, args.writers, args.payload_bytes)
                                if backend == "VDEF"
                                else run_backend("SQLite", None, sqlite_path, trace, args.readers, args.writers, args.payload_bytes)
                            )
                        results.append({"clips": clips, "read_ratio_percent": ratio, "repetition": repetition,
                                        "readers": args.readers, "writers": args.writers,
                                        "payload_bytes": args.payload_bytes, "seed": seed,
                                        "backend_order": order, "results": [measured[name] for name in order]})
            finally: engine.close()
    output={"benchmark":"concurrent fair read/update comparison",
            "environment":{"python":platform.python_version(),"platform":platform.platform(),
                           "cpu_count":os.cpu_count(),"fsync":True,"repeats":args.repeats},"results":results}
    target=Path(args.out); target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(json.dumps(output,indent=2),encoding="utf-8")
    print(json.dumps(output,indent=2))
if __name__=="__main__": main()
