# SwiftTrack

Polyglot distributed urban logistics simulator combining a custom C++17 TCP Pub/Sub + WAL storage engine, a Node.js WebSocket hydration gateway, an `asyncio` Python physics/routing engine, and a zero-build Leaflet telemetry SPA.

## Architecture

```mermaid
flowchart LR
    SIM["Python Async Physics Engine<br/>(asyncio, SpatialGrid, DBSCAN, OSRM)"] -- "TCP SET / FLUSH (:8080)" --> CPP["C++17 Broker & WAL<br/>(poll() event loop, KVStore, disk_mtx)"]
    CPP -- "Pub/Sub SET / RESET" --> GW["Node.js Gateway<br/>(localStateCache, ws :3000)"]
    GW -- "SYNC JSON & SET / RESET" --> FE["Frontend SPA<br/>(Nginx :8000, Leaflet + leaflet.heat)"]
    FE -- "WS SET MANUAL / RALLY / SURGE_STATE" --> GW
    GW -- "TCP SET" --> CPP
    OSRM["Nominatim & OSRM APIs<br/>(route + nearest land mask)"] -. "HTTP (2-3s timeout, CircuitBreaker)" .- SIM
    OSRM -. "HTTP nearest click guard (1.5s)" .- FE
```

## Quick Start

### Docker Compose (1-Command Launch)
```bash
SIM_CITY="Chennai, India" docker compose up -d --build
```
Open `http://localhost:8000`. Tear down cleanly with `docker compose down`.

### Local Bare-Metal Development
```bash
# 1. C++ Broker & WAL Engine (TCP :8080)
cmake -S backend -B backend/build && cmake --build backend/build -j
(cd backend && ./engine)

# 2. Node.js Hydration Gateway (WS :3000 -> TCP 127.0.0.1:8080)
node gateway/server.js

# 3. Python Async Physics Engine (supports interactive city prompt or SIM_CITY env)
./venv/bin/python -u simulation/realistic_sim.py

# 4. Frontend Static Server (HTTP :8000)
python3 -m http.server 8000 --directory frontend
```

### End-to-End Verification
```bash
npm run test:e2e
```
Launches headless Chromium against `http://localhost:8000` ([`tests/smoke.js`](tests/smoke.js)) to verify Leaflet/heatmap mounting, 5 snapped hubs, real-time WebSocket marker mounting without reload, directional SVG rotation, `HOTZONE` rendering, OSRM water-click rejection, 50-entry ledger DOM capping, `FLUSH` -> `RESET` propagation, and 0 page/console errors.

## Core Engineering Highlights

| Component | Implementation | Resilience & Concurrency Design |
| --- | --- | --- |
| C++ Broker & WAL | [`backend/main.cpp`](backend/main.cpp), [`backend/KVStore.cpp`](backend/KVStore.cpp) | Non-blocking `poll()` event loop with `MSG_NOSIGNAL`; `KVStore` offloads WAL writes to a joinable worker thread, serializes `ledger.txt` compaction/truncation via `disk_mtx`, and drains cleanly on `SIGINT`/`SIGTERM`. |
| Spatial Batching | [`simulation/realistic_sim.py`](simulation/realistic_sim.py) (`SpatialGrid`) | 0.01 deg grid hashing (`_get_cell`) queries a 3x3 cell neighborhood instead of scanning all active orders during multi-stop pickup batching. |
| Land Mask & OSRM Breaker | [`simulation/realistic_sim.py`](simulation/realistic_sim.py), [`frontend/index.html`](frontend/index.html) | 3-state `CircuitBreaker` guards OSRM HTTP pools (`3.0s` route / `2.0s` nearest); `LAND_MASK_CACHE` (`LRUCache(4000)`) snaps hubs, riders, and auto-orders onto drivable roads, paired with a `1.5s` `AbortController` frontend water-click guard. |
| Surge Clustering | [`simulation/realistic_sim.py`](simulation/realistic_sim.py) (`simulate_heatmap`) | Scikit-learn `DBSCAN` (`eps=0.01`, `min_samples=3`) identifies dense order clusters to publish `HOTZONE` and `SURGE_STATE` telemetry. |
| Decoupled Hydration | [`gateway/server.js`](gateway/server.js), [`frontend/index.html`](frontend/index.html) | Gateway maintains an in-memory `localStateCache`, emits instant `SYNC <JSON>` snapshots on browser connect, fans out incremental `SET`/`RESET` deltas, and resolves WS host dynamically via `window.location.hostname`. |

## Measured Benchmarks & Container Footprint

All benchmarks run on isolated temporary directories and ports (`18080`, `18081`, `13001`):

### 1. SpatialGrid vs. Linear Scan (`./venv/bin/python benchmarks/bench_spatial_grid.py`)
5 km radius urban box (`MAX_DELTA=0.045`, Euclidean threshold `0.01`, 500 lookups/scale):

| Orders (`N`) | `SpatialGrid` p50 (us) | `SpatialGrid` p95 (us) | `SpatialGrid` ops/s | Linear Scan p50 (us) | Linear Scan p95 (us) | Linear Scan ops/s | Speedup |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | 1.63 | 2.82 | 550,953 | 4.81 | 5.57 | 202,205 | 2.72x |
| 500 | 8.42 | 11.35 | 123,237 | 46.04 | 50.32 | 21,511 | 5.73x |
| 2,500 | 38.14 | 46.53 | 28,399 | 229.99 | 257.96 | 4,296 | 6.61x |
| 10,000 | 196.56 | 252.19 | 5,258 | 1,099.19 | 1,177.61 | 919 | 5.72x |

### 2. C++ Broker Throughput & WAL Compaction (`./venv/bin/python benchmarks/bench_cpp_broker.py`)
20,000 `SET` frames/run forcing ~200 background WAL compactions with 1 persistent `SUBSCRIBE` client:

| Workload | Throughput | `SET` -> `OK` p50 | `SET` -> `OK` p95 | `SET` -> `OK` p99 | Pub/Sub Delivery | Peak RSS (`VmHWM`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Single Persistent Publisher | 13,497.5 ops/s | 0.056 ms | 0.119 ms | 0.259 ms | 20,000 / 20,000 (100.00%) | 8.96 MB |
| 20 Concurrent Publishers | 39,229.3 ops/s | 0.367 ms | 1.297 ms | 1.926 ms | 20,000 / 20,000 (100.00%) | 8.96 MB |

### 3. End-to-End Fan-Out & `SYNC` Hydration (`node benchmarks/bench_e2e_fanout.js`)
1,000 burst `SET` frames published into C++ -> Node Gateway -> 25 concurrent WebSocket clients (25,000 frame deliveries) + 26th client hydration:
- **E2E Fan-Out Throughput:** `229,256.1 frames/sec` (`109.05 ms` total)
- **E2E Burst Propagation Latency:** `p50=62.186 ms`, `p95=99.932 ms`, `p99=103.186 ms`
- **Initial `SYNC` Hydration (26th client):** `1.525 ms` (`1,001` cached keys, `28.2 KB` JSON)

### 4. Multi-Stage Docker Image Footprint
| Image | Base / Runtime | Built Size |
| --- | --- | ---: |
| `swifttrack-backend` | Multi-stage `debian:bookworm-slim` (`/app/engine` binary only) | 74.9 MB |
| `swifttrack-gateway` | `node:22-alpine` (`npm ci --omit=dev`) | 170 MB |
| `swifttrack-simulation` | `python:3.12-slim` (binary wheels) | 401 MB |
| `swifttrack-frontend` | `nginx:alpine` (static SPA) | 69.1 MB |
