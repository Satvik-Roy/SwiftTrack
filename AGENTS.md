# SwiftTrack AI Coding Guidelines

You are acting as a Senior Systems Engineer working on SwiftTrack, a polyglot distributed logistics simulator (C++ Database -> Node.js Gateway -> Vanilla JS Frontend <- Python Async Physics Engine). 

Follow these strict guardrails:

## 1. Concurrency & Performance
- **Python:** Never use `threading`. Default exclusively to `asyncio` and non-blocking I/O (`aiohttp`). 
- **C++:** Avoid spawning `std::thread` per connection. Default to Event Loops (`epoll`/`kqueue`) and Thread Pools. Avoid global `std::mutex` locks blocking disk I/O; use double-buffering or atomics.
- **Node.js:** Avoid synchronous operations in the main event loop.

## 2. Network Resilience
- Never assume a network call will succeed. Every HTTP/TCP call must have a strict `timeout`.
- Implement Backpressure. If a queue fills up, drop the oldest packets; do not crash the process with Out Of Memory (OOM) errors.
- Always use Connection Pooling (e.g., passing a single `aiohttp.ClientSession()` globally). Never open a new session per request.

## 3. Code Hygiene & Git Philosophy
- **No Zombie Code:** If code is refactored or redundant, DELETE it. Do not leave large blocks of commented-out code. Git tracks our history.
- **Type Safety:** Use Python Type Hints (`def get_route(lat: float, lon: float) -> dict:`). 
- **Data Schemas:** Use `dataclasses` or `Pydantic` instead of raw dictionaries and string parsing.

## 4. Error Handling
- Do not use silent `try: except pass:` blocks. 
- Catch specific exceptions (e.g., `except aiohttp.ClientConnectionError:`) rather than broad `Exception` classes.
- Print structured, actionable error logs (e.g., `[OSRM ERROR] Connection timeout for Rider 5 at coords X,Y`).

## 5. Architectural Respect
- Do not introduce heavy new dependencies without explicit permission.
- The Python engine is the Source of Truth. The Frontend is a "dumb" visualizer. Do not put physics logic in the Javascript.

At the end of any completed and verified phase/milestone, do not summarize in chat alone—update the top Live Snapshot in PHASE_LOG.md and append a concise phase entry (max 12 lines) with commit/verification status.
