"""Check round-trip correctness and memory growth in fresh processes."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tracemalloc


TOOL = Path(__file__).resolve().parents[1]


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(64 * 1024):
            result.update(block)
    return result.hexdigest()


def worker(folder):
    spec = importlib.util.spec_from_file_location("chunk64", TOOL / "chunk64.py")
    codec = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = codec
    spec.loader.exec_module(codec)
    tracemalloc.start()
    first = codec.convert("html-to-csv", folder / "input.html", folder / "chunks.csv", base64_output=folder / "encoded.txt")
    second = codec.convert("csv-to-html", folder / "chunks.csv", folder / "restored.html", base64_output=folder / "merged.txt")
    assert digest(folder / "input.html") == digest(folder / "restored.html"), "HTML round trip differs"
    assert digest(folder / "encoded.txt") == digest(folder / "merged.txt"), "Base64 round trip differs"
    _, peak = tracemalloc.get_traced_memory()
    rss = None
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != "darwin":
            rss *= 1024
    except ImportError:
        pass
    print(json.dumps({
        "input_mib": (folder / "input.html").stat().st_size / 2**20,
        "python_peak_mib": round(peak / 2**20, 3),
        "rss_peak_mib": round(rss / 2**20, 3) if rss is not None else None,
        "seconds": round(first.elapsed + second.elapsed, 3),
        "rows": first.rows,
        "round_trip": "PASS",
    }))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[8, 128], help="fixture sizes in MiB (default: 8 128)")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
        return
    if any(size <= 0 for size in args.sizes):
        parser.error("sizes must be positive")
    results = []
    for size in sorted(args.sizes):
        with tempfile.TemporaryDirectory(prefix="chunk64-memory-") as directory:
            folder = Path(directory)
            # Generate incrementally; never construct the full fixture in memory.
            block = (b"<!doctype html>\r\n<html><body>Chunk64</body></html>\r\n" * 2048)[:64 * 1024]
            remaining = size * 2**20
            with (folder / "input.html").open("wb") as target:
                while remaining:
                    chunk = block[:min(remaining, len(block))]
                    target.write(chunk)
                    remaining -= len(chunk)
            process = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--worker", directory], check=True, text=True, capture_output=True)
            result = json.loads(process.stdout)
            results.append(result)
            print(json.dumps(result), flush=True)
    if len(results) >= 2:
        allocation_growth = results[-1]["python_peak_mib"] - results[0]["python_peak_mib"]
        assert allocation_growth < 8, f"Python allocation peak grew by {allocation_growth:.2f} MiB"
        if all(result["rss_peak_mib"] is not None for result in results):
            rss_growth = results[-1]["rss_peak_mib"] - results[0]["rss_peak_mib"]
            assert rss_growth < 24, f"RSS peak grew by {rss_growth:.2f} MiB"
    print("PASS: byte-exact round trips and bounded memory across fixture sizes.")


if __name__ == "__main__":
    main()
