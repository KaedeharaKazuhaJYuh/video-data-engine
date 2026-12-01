"""Compare optional Rust and fallback read latencies for a multi-Track Clip."""
import argparse, os, statistics, tempfile, time
from vde import native
from vde.engine import Engine

def pct(values, p):
    values=sorted(values)
    return values[min(len(values)-1, round((len(values)-1)*p))]

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--iterations",type=int,default=1000)
    args=parser.parse_args()
    if not native.AVAILABLE:
        raise SystemExit("Rust extension unavailable; build it first (see README)")
    native_reader=native._read_extents
    with tempfile.TemporaryDirectory(prefix="vde-native-bench-") as root:
        eng=Engine.open(os.path.join(root,"data"),create=True,sync=False)
        cid=eng.add_clip("bench",0,1,{"video":os.urandom(262144),"audio":os.urandom(65536),"text":os.urandom(4096),"meta":os.urandom(4096)})
        results={}
        for name, implementation in (("rust",native_reader),("python",None)):
            native._read_extents=implementation
            samples=[]
            for _ in range(args.iterations):
                start=time.perf_counter_ns(); eng.get_clip(cid)
                samples.append((time.perf_counter_ns()-start)/1e6)
            results[name]={"p50_ms":pct(samples,.50),"p95_ms":pct(samples,.95),"p99_ms":pct(samples,.99),"mean_ms":statistics.mean(samples)}
        native._read_extents=native_reader
        eng.close()
    print({"iterations":args.iterations,"tracks":4,"results":results})

if __name__=="__main__": main()
