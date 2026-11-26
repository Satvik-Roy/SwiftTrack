"""Benchmark SpatialGrid O(1) cell lookup vs. naive O(N) linear Euclidean scan."""

from __future__ import annotations

import math
import random
import statistics
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from simulation.realistic_sim import DeliveryOrder, SpatialGrid

CENTER_LAT = 25.618
CENTER_LON = 85.135
MAX_DELTA = 0.045  # Matches CITY_BOUNDS 5 km radius urban box in realistic_sim.py
PROXIMITY_THRESHOLD = 0.01  # Guarantees 100% parity with 0.01-deg 3x3 cell neighborhood
SCALES = (50, 500, 2500, 10000)
LOOKUPS = 500


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, math.ceil((pct / 100.0) * len(sorted_values)) - 1)
    return sorted_values[max(0, idx)]


def build_dataset(n: int, rng: random.Random) -> tuple[SpatialGrid, list[DeliveryOrder]]:
    grid = SpatialGrid()
    orders: list[DeliveryOrder] = []
    cargos = ("STD", "MED", "COLD")
    for idx in range(n):
        lat = rng.uniform(CENTER_LAT - MAX_DELTA, CENTER_LAT + MAX_DELTA)
        lon = rng.uniform(CENTER_LON - MAX_DELTA, CENTER_LON + MAX_DELTA)
        order = DeliveryOrder(id=f"BENCH-{idx}", lat=lat, lon=lon, cargo=cargos[idx % 3])
        grid.add_order(order)
        orders.append(order)
    return grid, orders


def run_benchmark() -> None:
    rng = random.Random(42)
    print(
        f"SwiftTrack SpatialGrid Benchmark "
        f"(5 km radius urban box MAX_DELTA={MAX_DELTA}, threshold={PROXIMITY_THRESHOLD}, {LOOKUPS} lookups/scale)"
    )
    print(
        f"{'N':>7} | {'Grid p50 (us)':>13} | {'Grid p95 (us)':>13} | {'Grid ops/s':>11} | "
        f"{'Scan p50 (us)':>13} | {'Scan p95 (us)':>13} | {'Scan ops/s':>11} | {'Speedup':>8}"
    )
    print("-" * 108)

    for n in SCALES:
        grid, orders = build_dataset(n, rng)
        queries = [
            (
                rng.uniform(CENTER_LAT - MAX_DELTA, CENTER_LAT + MAX_DELTA),
                rng.uniform(CENTER_LON - MAX_DELTA, CENTER_LON + MAX_DELTA),
            )
            for _ in range(LOOKUPS)
        ]

        grid_latencies_us: list[float] = []
        scan_latencies_us: list[float] = []

        for q_lat, q_lon in queries:
            t0 = time.perf_counter_ns()
            nearby_candidates = grid.get_nearby_orders(q_lat, q_lon)
            grid_matches = [
                o
                for o in nearby_candidates
                if math.sqrt((q_lat - o.lat) ** 2 + (q_lon - o.lon) ** 2) < PROXIMITY_THRESHOLD
            ]
            t1 = time.perf_counter_ns()
            grid_latencies_us.append((t1 - t0) / 1000.0)

            t2 = time.perf_counter_ns()
            scan_matches = [
                o
                for o in orders
                if math.sqrt((q_lat - o.lat) ** 2 + (q_lon - o.lon) ** 2) < PROXIMITY_THRESHOLD
            ]
            t3 = time.perf_counter_ns()
            scan_latencies_us.append((t3 - t2) / 1000.0)

            if len(grid_matches) != len(scan_matches):
                raise RuntimeError(
                    f"Parity mismatch at N={n}: grid={len(grid_matches)} scan={len(scan_matches)}"
                )

        grid_sorted = sorted(grid_latencies_us)
        scan_sorted = sorted(scan_latencies_us)

        grid_p50 = statistics.median(grid_sorted)
        grid_p95 = percentile(grid_sorted, 95.0)
        grid_ops = (LOOKUPS * 1_000_000.0) / sum(grid_latencies_us)

        scan_p50 = statistics.median(scan_sorted)
        scan_p95 = percentile(scan_sorted, 95.0)
        scan_ops = (LOOKUPS * 1_000_000.0) / sum(scan_latencies_us)

        speedup = sum(scan_latencies_us) / sum(grid_latencies_us)
        print(
            f"{n:>7} | {grid_p50:>13.2f} | {grid_p95:>13.2f} | {grid_ops:>11.0f} | "
            f"{scan_p50:>13.2f} | {scan_p95:>13.2f} | {scan_ops:>11.0f} | {speedup:>7.2f}x"
        )


if __name__ == "__main__":
    run_benchmark()
