# SwiftTrack Engineering Phase Log

## Live System Snapshot

### Services, Commands & Ports
- **One-Command Docker Launch:** `SIM_CITY="Patna, India" docker compose up -d --build` (teardown: `docker compose down`).
- **Docs & Benchmarks:** [`README.md`](README.md); isolated benchmarks in [`benchmarks/`](benchmarks/) (`bench_spatial_grid.py`, `bench_cpp_broker.py` on `:18080`, `bench_e2e_fanout.js` on `:18081`/`:13001`).
| Service | Bare-Metal / Container Build | Ports / Network |
| --- | --- | --- |
| C++ Broker & WAL Engine | `cd backend && ./engine` (`cmake -S backend -B backend/build && cmake --build backend/build -j`; `backend/Dockerfile` multi-stage `debian:bookworm-slim`) | TCP `PORT` (default `8080`, `INADDR_ANY`, `SO_REUSEADDR`, graceful `SIGINT`/`SIGTERM`, TCP healthcheck) |
| Node.js Hydration Gateway | `node gateway/server.js` (`gateway/Dockerfile` `node:22-alpine`) | Upstream TCP `DB_HOST:DB_PORT` (`127.0.0.1:8080` / Docker `backend:8080`), WebSocket `WS_PORT` (`3000`) |
| Python Async Physics Engine | `./venv/bin/python simulation/realistic_sim.py` (`simulation/Dockerfile` `python:3.12-slim`, `PYTHONUNBUFFERED=1`) | Upstream TCP `DB_HOST:DB_PORT`; `SIM_CITY` env override; HTTP Nominatim (`timeout=3.0`) & OSRM (`timeout=3.0`/`2.0`, `LAND_MASK_CACHE` 4000) |
| Frontend Static Server | `python3 -m http.server 8000 --directory frontend` (`frontend/Dockerfile` `nginx:alpine`) | HTTP `8000` (dynamic `ws://${wsHost}:3000`; OSRM `nearest` click guard `timeout=1.5s`) |

### Active Wire Protocols
- **TCP (`backend/main.cpp`, `\n`-delimited):**
  - `SET <key> <value>\n` -> writes RAM + async WAL `ledger.txt` (serialized by `disk_mtx`), replies `OK\n`, broadcasts `SET <key> <value>\n` to `SUBSCRIBE`rs.
  - `GET <key>\n` -> replies `<value>\n` or `NOT_FOUND\n`.
  - `GET_ALL\n` -> replies `key1 val1|key2 val2|...\n`.
  - `SUBSCRIBE\n` -> adds socket fd to `subscribers`, replies `OK\n`.
  - `FLUSH\n` -> clears RAM store, drains `wal_queue`, resets `operation_count = 0`, truncates `ledger.txt` under `disk_mtx`, replies & broadcasts `RESET\n`.
- **WebSocket (`gateway/server.js` <-> `frontend/index.html` on `:3000`):**
  - Server -> Client on connect: `SYNC <JSON of localStateCache>`
  - Server -> Client delta: `SET <key> <value>` (replayed verbatim from C++ `SUBSCRIBE` stream)
  - Server -> Client reset: `RESET` (clears `gateway/server.js` `localStateCache` and wipes frontend Leaflet layers, state maps, ledger DOM, and fleet count)
  - Client -> Server pass-through: `SET MANUAL-<n> <lat>,<lon>,<STD|MED|COLD>\n`, `SET RALLY <lat,lon|CLEAR>\n`, `SET SURGE_STATE {"active": <bool>, "multiplier": <float>}\n`
- **Telemetry Keys / Prefixes:**
  - `CITY_CENTER` (`lat,lon`), `CITY_BOUNDS` (`min_lat,max_lat,min_lon,max_lon`), `TRAFFIC_ZONE` (`lat,lon,radius`)
  - `HUB_*` (`HUB_NORTH`, `HUB_CENTRAL`, `HUB_SOUTH`, `HUB_WEST`, `HUB_EAST` -> `lat,lon`, road-snapped on startup via `resolve_land_hub`)
  - `R-<id>_loc` (`lat,lon,<CLEAR|TRAFFIC|IDLE>,<STD|PRM|QRT>`), `R-<id>_route` (`lat1,lon1;...` or `CLEAR`)
  - `MANUAL-<id>` / `AUTO-<id>` (`lat,lon,<STD|MED|COLD>[,CLAIMED|DONE|UNCLAIMED]`), `<ORDER_ID>_ETA` (`<minutes>`)
  - `RALLY` (`lat,lon` or `CLEAR`), `SURGE_STATE` (`{"active": <bool>, "multiplier": <float>}` from DBSCAN `simulate_heatmap()`), `HEATMAP_DATA` (`lat,lon;...` or `CLEAR`)
  - `HOTZONE` (`lat,lon` or `CLEAR`, rendered as a pulsing non-interactive `#ff00aa` `L.circle` in `frontend/index.html`)

## Verified Code Gaps (Open)
- **C++ compiler warnings (`-O3 -Wall -Wextra` via CMake):** **0 warnings** in `backend/KVStore.cpp` and `backend/main.cpp`.
- **Python static & syntax checks (`ruff check`, `py_compile`):** **0 errors / 0 warnings** in `simulation/realistic_sim.py` and `benchmarks/`.
- **`HEATMAP_DATA CLEAR` handling (`frontend/index.html`):** `realistic_sim.py` emits `SET HEATMAP_DATA CLEAR\n` when zero active orders exist, whereas `frontend/index.html` checks `if (!pointsStr) return;` without clearing `heatLayer` on `"CLEAR"`.
- *(Closed in Phase 11.5: Land/water spatial mask & OSRM road snapping for hubs, riders, auto orders, and manual click placement.)*

---

## Phase Ledger

### Baseline (Phases 1-8, up to commit 054972a)
Built the distributed SwiftTrack stack with strict async/non-blocking boundaries across all four tiers.
Phases 1-4 hardened `simulation/realistic_sim.py` with `DeliveryOrder`/`GlobalState` dataclasses, `SpatialGrid` O(1) lookup, thread-safe LRU route caching, OSRM 3s timeouts + `CircuitBreaker`, bounded `asyncio.Queue` backpressure flusher, and graceful `SIGINT`/`SIGTERM` shutdown.
Phases 5-7 replaced threaded C++ socket handlers with a `poll()` non-blocking event loop, Pub/Sub fan-out, and background WAL compaction (`KVStore`), plus Node.js `localStateCache` `SYNC` hydration and Leaflet delta rendering.
Phase 8 added `KVStore::flush_all()` / `FLUSH`, Nominatim geolocation with 5 km `MAX_DELTA = 0.045` clamping, `DBSCAN` clustering (`simulate_heatmap()`), dynamic `TRAFFIC_ZONE` (`interactive: false`), geofenced click-to-order popups, `manualSurgeLock` override, and real-time `cargoType`-filtered order mounting.
Verified clean JS syntax (`0` page errors) and real-time DOM marker mounting via headless Playwright in `054972a`.

### Phase 9 (Repo Hygiene, E2E Harness & Ground-Truth Log)
Commit `62e6716` updated `.gitignore` and untracked `node_modules/`, `venv/`, build binaries, and runtime logs from git history.
Consolidated `verify.js` and `verify2.js` into [`tests/smoke.js`](tests/smoke.js), verifying Leaflet mount, `>= 5` dynamic hubs, real-time order mounting without reload, and `0` JS errors.
Removed `verify.js` and `verify2.js` from root and added `"test:e2e": "node tests/smoke.js"` to [`package.json`](package.json).
Audited source files on disk to author [`PHASE_LOG.md`](PHASE_LOG.md) with wire protocols, `0` C++ `-Wall` warnings, and open code gaps.
Verification (`npm run test:e2e` against live 4-service stack): Leaflet mount (`24` tiles), `5` dynamic hubs, and real-time order mounting (`46 -> 47`) passed; failed `0` page errors due to unpinned `leaflet.heat@1.0.1` ESM CDN error in `frontend/index.html:12`.

### Phase 10 (Frontend Telemetry Polish, End-to-End RESET & E2E Pass)
Pinned [`frontend/index.html`](frontend/index.html) to `https://unpkg.com/leaflet.heat@0.2.0/dist/leaflet-heat.js` UMD, eliminating the ESM `SyntaxError` and restoring `L.heatLayer`.
Wired `RESET` end-to-end across [`gateway/server.js`](gateway/server.js) (`localStateCache = {}` + WS broadcast) and [`frontend/index.html`](frontend/index.html) (`resetWorldState()` clearing all Leaflet layers, state maps, ledger DOM, and fleet count).
Added pulsing non-interactive `HOTZONE` `L.circle` rendering/clearing, capped `addLog()` at 50 `<li>` nodes, and upgraded rider markers to tier-specific directional inline SVGs (`STD` cyan, `QRT` pulsing amber, `PRM` crimson) with clean inner-SVG rotation.
Expanded [`tests/smoke.js`](tests/smoke.js) and verified `npm run test:e2e` passes (`0` page/console errors, `L.heatLayer`, `5` hubs, real-time order mount, directional SVGs, `HOTZONE`, 50-log cap, and `RESET`) plus live TCP `FLUSH` -> WS `RESET` propagation.

### Phase 11 (C++ Concurrency/Shutdown Hardening, CMake Tooling & Python Surge Consolidation)
Hardened [`backend/KVStore.h`](backend/KVStore.h) & [`backend/KVStore.cpp`](backend/KVStore.cpp) with `disk_mtx` serializing `disk_flusher()`, `compact_log()`, `flush_all()` (`operation_count = 0`), and `load_from_disk()`, plus `std::atomic<bool> stop_flag` and WAL-draining join in `~KVStore()`.
Updated [`backend/main.cpp`](backend/main.cpp) with `SO_REUSEADDR` checks, `sigaction` (`SIGINT`/`SIGTERM`) setting `g_running = 0`, 500ms `poll()` timeout, and clean socket/WAL shutdown (`SIGTERM` exit code `0`).
Added [`backend/CMakeLists.txt`](backend/CMakeLists.txt) (`-O3 -Wall -Wextra`, `CMAKE_EXPORT_COMPILE_COMMANDS ON`), symlinked root `compile_commands.json`, and updated [`.gitignore`](.gitignore) (`backend/build/`, `compile_commands.json`).
Consolidated `SURGE_STATE` exclusively into DBSCAN `simulate_heatmap()`, replaced duplicate `demand_predictor_loop()` with `auto_order_generator()`, and resolved all `ruff` / `py_compile` warnings (`0` errors).
Verified clean CMake build (`0` warnings), `SIGTERM` shutdown (exit `0`), `ruff check` (`0` errors), and fresh 4-service stack `npm run test:e2e` pass (`0` page/console errors).

### Phase 11.5 (Land/Water Spatial Mask & OSRM Road Snapping)
Added bounded `LAND_MASK_CACHE` (`LRUCache(4000)` + `asyncio.Lock`), `snap_to_drivable_land()`, `resolve_land_hub()`, and async `get_valid_land_coord()` in [`simulation/realistic_sim.py`](simulation/realistic_sim.py) using OSRM `nearest/v1/driving` (`2.0s` timeout, `max_dist_m=250.0`, `OSRM_CIRCUIT_BREAKER`-aware).
Snapped all 5 startup hubs (`resolve_land_hub` rotating/stepping inland on water hits) plus rider spawns and `auto_order_generator()` targets onto verified road coordinates with verified-hub fallback jitter.
Updated [`frontend/index.html`](frontend/index.html) `map.on("click")` with an `AbortController` (`1.5s`) OSRM `nearest` check rejecting `distance > 250` clicks with a warning log + 1.5s popup and snapping valid clicks to roads.
Extended [`tests/smoke.js`](tests/smoke.js) to stub `**/nearest/v1/driving/**` (`distance: 1200.0`) and verify modal blocking + warning log; verified `py_compile`, `ruff check` (`0` errors), Chennai `HUB_EAST` inland snap (`[13.082273, 80.29381]`), and `npm run test:e2e` pass (`0` page/console errors).

### Phase 12 (Docker Multi-Stage Containerization & Compose Orchestration)
Parameterized `PORT` + `std::endl` log flushing in [`backend/main.cpp`](backend/main.cpp), `DB_HOST`/`DB_PORT`/`WS_PORT` + `SIGINT`/`SIGTERM` shutdown in [`gateway/server.js`](gateway/server.js), `DB_HOST`/`DB_PORT`/`SIM_CITY` in [`simulation/realistic_sim.py`](simulation/realistic_sim.py), and dynamic `wsHost` in [`frontend/index.html`](frontend/index.html) with localhost defaults intact.
Added [`.dockerignore`](.dockerignore), multi-stage [`backend/Dockerfile`](backend/Dockerfile) (`74.9MB`), [`gateway/Dockerfile`](gateway/Dockerfile) (`170MB`), [`simulation/Dockerfile`](simulation/Dockerfile) + pinned [`simulation/requirements.txt`](simulation/requirements.txt) (`401MB`), [`frontend/Dockerfile`](frontend/Dockerfile) (`69.1MB`), and [`docker-compose.yml`](docker-compose.yml) with C++ TCP healthcheck.
Verified `cmake --build`, `ruff check` (`0` diagnostics), `node -c`, `docker compose build`, `SIM_CITY="Chennai, India" docker compose up -d` (all 4 containers healthy/running, Chennai inland hubs, C++ `FLUSH`, Node WS link), `npm run test:e2e` (`SMOKE TEST PASSED`, `0` page/console errors), and `docker compose down` graceful WAL/WS shutdown.

### Phase 13 (Isolated Benchmarks & Portfolio Technical Documentation)
Added 3 isolated `/tmp`-backed benchmarks: [`benchmarks/bench_spatial_grid.py`](benchmarks/bench_spatial_grid.py), [`benchmarks/bench_cpp_broker.py`](benchmarks/bench_cpp_broker.py) (`PORT=18080`), and [`benchmarks/bench_e2e_fanout.js`](benchmarks/bench_e2e_fanout.js) (`DB_PORT=18081`, `WS_PORT=13001`) with `SIGTERM` cleanup.
Measured `SpatialGrid` speedup up to `6.61x` at `N=2500` (`5.72x` at `N=10000`), C++ broker `39,229.3 ops/s` across 20 clients (`100.00%` Pub/Sub delivery, `8.96 MB` peak `VmHWM`), and `229,256.1 frames/sec` E2E fan-out with `1.525 ms` `SYNC` hydration (1,001 keys).
Authored [`README.md`](README.md) with Mermaid architecture diagram, Docker/bare-metal quick start, engineering highlights, and measured benchmark/container tables; verified `ruff check benchmarks/` and `node -c benchmarks/bench_e2e_fanout.js` (`0` errors).

### Phase 13.5 (Pre-Push Polish: Clearable Rally, Heading Unwrap & Bugfixes)
Handled `RALLY CLEAR` (case-insensitive) in [`simulation/realistic_sim.py`](simulation/realistic_sim.py) (`fetch_global_state`) and [`frontend/index.html`](frontend/index.html) (`rallyMarker` removal, log, and `[ Clear Rally ]` popup button).
Separated `SnapStatus` (`LAND` / `WATER` / `UNAVAILABLE`) in [`simulation/realistic_sim.py`](simulation/realistic_sim.py) (`_probe_drivable_land`, `resolve_land_hub`) so OSRM outages preserve distinct hub offsets instead of collapsing onto `CITY_CENTER`.
Added cumulative `headingAnchor` (`>= 0.00002` Mercator displacement), continuous `lastAngle` unwrapping, post-`setIcon` SVG transform, and `0..359` compass formatting in [`frontend/index.html`](frontend/index.html).
Corrected `eps=0.012` and added `Engineering Tradeoffs, Failure Modes & Scaling Limits` to [`README.md`](README.md).
Verified open-breaker hub separation (`5` distinct hubs), `ruff check`, `node -c`, `SIM_CITY="Chennai, India" docker compose up -d --build`, `npm run test:e2e` (micro-step `~44.2°` rotation + South unwrap + `RALLY CLEAR`, `0` page errors), and `docker compose down` (uncommitted).
