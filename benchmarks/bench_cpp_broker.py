"""Benchmark C++ KVStore broker throughput, SET->OK latency, Pub/Sub delivery, and RSS."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
ENGINE_BIN = ROOT_DIR / "backend" / "engine"
TEST_PORT = 18080
TOTAL_SETS = 20_000
CONCURRENT_CLIENTS = 20


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, math.ceil((pct / 100.0) * len(sorted_values)) - 1)
    return sorted_values[max(0, idx)]


def read_vmhwm_mb(pid: int) -> float:
    status_path = Path(f"/proc/{pid}/status")
    for line in status_path.read_text().splitlines():
        if line.startswith("VmHWM:"):
            kb = int(line.split()[1])
            return kb / 1024.0
    return 0.0


async def wait_for_tcp(host: str, port: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.5)
            writer.close()
            await writer.wait_closed()
            return
        except (OSError, asyncio.TimeoutError):
            await asyncio.sleep(0.05)
    raise TimeoutError(f"Engine failed to listen on {host}:{port} within {timeout_s}s")


async def _tracked_subscriber(
    reader: asyncio.StreamReader, counter: list[int], active_prefix: list[str]
) -> None:
    while True:
        line = await reader.readline()
        if not line:
            break
        if line.decode(errors="ignore").startswith(active_prefix[0]):
            counter[0] += 1


async def run_phase(
    name: str,
    prefix: str,
    concurrency: int,
    total_ops: int,
    sub_counter: list[int],
) -> None:
    sub_counter[0] = 0
    latencies_ms: list[float] = []
    per_worker = total_ops // concurrency

    async def worker(worker_id: int) -> list[float]:
        local_lat: list[float] = []
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", TEST_PORT), timeout=2.0
        )
        try:
            for i in range(per_worker):
                cmd = f"SET {prefix}_{worker_id}_{i} 25.61800,85.13500,STD\n".encode()
                t0 = time.perf_counter_ns()
                writer.write(cmd)
                await writer.drain()
                resp = await asyncio.wait_for(reader.readline(), timeout=2.0)
                t1 = time.perf_counter_ns()
                if not resp.startswith(b"OK"):
                    raise RuntimeError(f"Unexpected broker response: {resp!r}")
                local_lat.append((t1 - t0) / 1_000_000.0)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        return local_lat

    t_start = time.perf_counter()
    worker_results = await asyncio.gather(*(worker(w) for w in range(concurrency)))
    elapsed = time.perf_counter() - t_start

    for batch in worker_results:
        latencies_ms.extend(batch)

    # Allow subscriber socket buffer to drain briefly after all OKs arrive
    drain_deadline = time.monotonic() + 1.0
    while sub_counter[0] < total_ops and time.monotonic() < drain_deadline:
        await asyncio.sleep(0.01)

    latencies_ms.sort()
    ops_sec = total_ops / elapsed
    p50 = percentile(latencies_ms, 50.0)
    p95 = percentile(latencies_ms, 95.0)
    p99 = percentile(latencies_ms, 99.0)
    ratio = (sub_counter[0] / total_ops) * 100.0
    print(
        f"{name:<28} | {ops_sec:>10.1f} ops/s | "
        f"p50={p50:>6.3f}ms p95={p95:>6.3f}ms p99={p99:>6.3f}ms | "
        f"Pub/Sub={sub_counter[0]}/{total_ops} ({ratio:.2f}%)"
    )


async def main() -> None:
    if not ENGINE_BIN.exists():
        raise FileNotFoundError(f"Compiled engine missing at {ENGINE_BIN}")

    with tempfile.TemporaryDirectory(prefix="swifttrack_bench_cpp_") as tmpdir:
        env = {**os.environ, "PORT": str(TEST_PORT)}
        proc = await asyncio.create_subprocess_exec(
            str(ENGINE_BIN),
            cwd=tmpdir,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        sub_writer: asyncio.StreamWriter | None = None
        sub_task: asyncio.Task[None] | None = None
        try:
            await wait_for_tcp("127.0.0.1", TEST_PORT)

            sub_reader, sub_writer = await asyncio.open_connection("127.0.0.1", TEST_PORT)
            sub_writer.write(b"SUBSCRIBE\n")
            await sub_writer.drain()
            sub_ack = await asyncio.wait_for(sub_reader.readline(), timeout=2.0)
            if not sub_ack.startswith(b"OK"):
                raise RuntimeError(f"SUBSCRIBE failed: {sub_ack!r}")

            sub_counter = [0]
            active_prefix = ["SET SEQ"]
            sub_task = asyncio.create_task(
                _tracked_subscriber(sub_reader, sub_counter, active_prefix)
            )

            print(
                f"SwiftTrack C++ Broker Benchmark (PORT={TEST_PORT}, "
                f"{TOTAL_SETS} SET frames/run -> ~{TOTAL_SETS // 100} WAL compactions/run)"
            )
            await run_phase("Single Persistent Publisher", "SEQ", 1, TOTAL_SETS, sub_counter)

            # Flush ledger/store cleanly before 20-client concurrency run
            f_reader, f_writer = await asyncio.open_connection("127.0.0.1", TEST_PORT)
            f_writer.write(b"FLUSH\n")
            await f_writer.drain()
            await asyncio.wait_for(f_reader.readline(), timeout=2.0)
            f_writer.close()
            with contextlib.suppress(OSError):
                await f_writer.wait_closed()

            active_prefix[0] = "SET CONC"
            await run_phase(
                f"{CONCURRENT_CLIENTS} Concurrent Publishers",
                "CONC",
                CONCURRENT_CLIENTS,
                TOTAL_SETS,
                sub_counter,
            )

            peak_rss_mb = read_vmhwm_mb(proc.pid)
            print(f"Peak C++ Engine RSS (VmHWM): {peak_rss_mb:.2f} MB")
        finally:
            if sub_task:
                sub_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sub_task
            if sub_writer:
                sub_writer.close()
                with contextlib.suppress(OSError):
                    await sub_writer.wait_closed()
            if proc.returncode is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()


if __name__ == "__main__":
    asyncio.run(main())
