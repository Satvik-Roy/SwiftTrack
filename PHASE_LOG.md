# SwiftTrack Engineering Phase Log

## Live System Snapshot

### Services, Commands & Ports
| Service | Run Command | Ports / Network |
| --- | --- | --- |
| C++ Broker & WAL Engine | `cd backend && ./engine` (build: `g++ -O3 -std=c++17 -Wall backend/main.cpp backend/KVStore.cpp -pthread -o backend/engine`) | TCP `8080` (`INADDR_ANY`) |
| Node.js Hydration Gateway | `node gateway/server.js` | Upstream TCP `127.0.0.1:8080`, WebSocket `3000` |
| Python Async Physics Engine | `./venv/bin/python simulation/realistic_sim.py` | Upstream TCP `127.0.0.1:8080`; HTTP to Nominatim & OSRM (`timeout=3.0`) |
| Frontend Static Server | `python3 -m http.server 8000 --directory frontend` | HTTP `8000` (connects to `ws://localhost:3000`) |

### Active Wire Protocols
- **TCP (`backend/main.cpp`, `\n`-delimited):**
  - `SET <key> <value>\n` -> writes RAM + async WAL `ledger.txt`, replies `OK\n`, broadcasts `SET <key> <value>\n` to `SUBSCRIBE`rs.
  - `GET <key>\n` -> replies `<value>\n` or `NOT_FOUND\n`.
  - `GET_ALL\n` -> replies `key1 val1|key2 val2|...\n`.
  - `SUBSCRIBE\n` -> adds socket fd to `subscribers`, replies `OK\n`.
  - `FLUSH\n` -> clears RAM store + `wal_queue`, truncates `ledger.txt`, replies `RESET\n` and broadcasts `RESET\n` to `subscribers`.
- **WebSocket (`gateway/server.js` <-> `frontend/index.html` on `:3000`):**
  - Server -> Client on connect: `SYNC <JSON of localStateCache>`
  - Server -> Client delta: `SET <key> <value>` (replayed verbatim from C++ `SUBSCRIBE` stream)
  - Client -> Server pass-through: `SET MANUAL-<n> <lat>,<lon>,<STD|MED|COLD>\n`, `SET RALLY <lat>,<lon>\n`, `SET SURGE_STATE {"active": <bool>, "multiplier": <float>}\n`
- **Telemetry Keys / Prefixes:**
  - `CITY_CENTER` (`lat,lon`), `CITY_BOUNDS` (`min_lat,max_lat,min_lon,max_lon`), `TRAFFIC_ZONE` (`lat,lon,radius`)
  - `HUB_*` (`HUB_NORTH`, `HUB_CENTRAL`, `HUB_SOUTH`, `HUB_WEST`, `HUB_EAST` -> `lat,lon`)
  - `R-<id>_loc` (`lat,lon,<CLEAR|TRAFFIC|IDLE>,<STD|PRM|QRT>`), `R-<id>_route` (`lat1,lon1;...` or `CLEAR`)
  - `MANUAL-<id>` / `AUTO-<id>` (`lat,lon,<STD|MED|COLD>[,CLAIMED|DONE|UNCLAIMED]`), `<ORDER_ID>_ETA` (`<minutes>`)
  - `RALLY` (`lat,lon`), `SURGE_STATE` (`{"active": <bool>, "multiplier": <float>}` or `"ON"`), `HEATMAP_DATA` (`lat,lon;...` or `CLEAR`)
  - `HOTZONE` (`lat,lon` or `CLEAR`, emitted/consumed in Python only)

## Verified Code Gaps (Open)
- **`gateway/server.js` ignores `RESET`:** `primaryEngineConnection.on("data")` only processes `parts[0] === "SET" && parts.length >= 3` (`gateway/server.js:58`). `RESET\n` from `FLUSH` is dropped, `localStateCache` is never cleared, and neither gateway nor `frontend/index.html` handles `RESET`.
- **`frontend/index.html` does not render `HOTZONE`:** `realistic_sim.py` emits `SET HOTZONE <lat>,<lon>` / `SET HOTZONE CLEAR` (`591-598`) and reads it in `fetch_global_state()` (`242-247`), but `frontend/index.html` has no `HOTZONE` branch or placeholder anywhere.
- **`addLog()` in `frontend/index.html` grows unbounded:** `addLog()` (`591-613`) prepends a new `<li>` via `ledgerEl.prepend(li)` on every event with no DOM node cap or pruning.
- **C++ compiler warnings (`g++ -Wall`):** **0 warnings** in `backend/KVStore.cpp` and `backend/main.cpp` (verified with `g++ -O3 -std=c++17 -Wall`).
- **Unpinned `leaflet.heat` CDN regression (`frontend/index.html:12`):** Unversioned `unpkg.com/leaflet.heat/dist/leaflet-heat.js` now resolves to ESM `1.0.1`, causing `Cannot use import statement outside a module` on page load (`L.heatLayer` undefined).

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
