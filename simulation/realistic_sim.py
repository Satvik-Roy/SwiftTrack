import asyncio
import math
import os
import random
import signal
import sys
import time
from dataclasses import dataclass
from enum import Enum

import aiohttp
import cachetools

HOST = os.getenv("DB_HOST", "127.0.0.1")
PORT = int(os.getenv("DB_PORT", "8080"))

CITY_BOUNDS = [25.5900, 25.6500, 85.1000, 85.2000]
CITY_CENTER = [25.618, 85.135]

TRAFFIC_ZONE = {"lat": 25.6100, "lon": 85.1300, "radius": 0.012}

LOGISTICS_NODES = {}

# --- THE OSRM RATE LIMIT FIX ---
ROUTE_CACHE: cachetools.LRUCache = cachetools.LRUCache(maxsize=5000)
ROUTE_CACHE_LOCK: asyncio.Lock | None = None
LAND_MASK_CACHE: cachetools.LRUCache = cachetools.LRUCache(maxsize=4000)
LAND_MASK_LOCK: asyncio.Lock | None = None
TELEMETRY_QUEUE: asyncio.Queue[str] | None = None


class CircuitState(Enum):
    CLOSED = 1
    OPEN = 2
    HALF_OPEN = 3


class SnapStatus(Enum):
    LAND = 1
    WATER = 2
    UNAVAILABLE = 3


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, recovery_timeout: float = 60.0) -> None:
        self.state = CircuitState.CLOSED
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_count = 0
        self.last_failure_time = 0.0
        self.half_open_inflight = False

    def can_execute(self) -> bool:
        if self.state == CircuitState.CLOSED:
            return True
        if self.state == CircuitState.OPEN:
            if time.time() - self.last_failure_time >= self.recovery_timeout:
                self.state = CircuitState.HALF_OPEN
                self.half_open_inflight = True
                return True
            return False
        if self.state == CircuitState.HALF_OPEN:
            if not self.half_open_inflight:
                self.half_open_inflight = True
                return True
            return False
        return False

    def record_success(self) -> None:
        self.failure_count = 0
        self.state = CircuitState.CLOSED
        self.half_open_inflight = False

    def record_failure(self) -> None:
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.failure_count >= self.failure_threshold or self.state == CircuitState.HALF_OPEN:
            self.state = CircuitState.OPEN
            self.half_open_inflight = False


OSRM_CIRCUIT_BREAKER = CircuitBreaker(failure_threshold=3, recovery_timeout=60.0)


@dataclass
class DeliveryOrder:
    id: str
    lat: float
    lon: float
    cargo: str


class SpatialGrid:
    def __init__(self) -> None:
        self.grid: dict[tuple[int, int], set[str]] = {}
        self.orders: dict[str, DeliveryOrder] = {}

    def _get_cell(self, lat: float, lon: float) -> tuple[int, int]:
        return (int(lat * 100), int(lon * 100))

    def add_order(self, order: DeliveryOrder) -> None:
        cell = self._get_cell(order.lat, order.lon)
        if cell not in self.grid:
            self.grid[cell] = set()
        self.grid[cell].add(order.id)
        self.orders[order.id] = order

    def remove_order(self, order_id: str) -> None:
        if order_id in self.orders:
            order = self.orders[order_id]
            cell = self._get_cell(order.lat, order.lon)
            if cell in self.grid:
                self.grid[cell].discard(order_id)
                if not self.grid[cell]:
                    del self.grid[cell]
            del self.orders[order_id]

    def get_nearby_orders(self, lat: float, lon: float) -> list[DeliveryOrder]:
        center_cell = self._get_cell(lat, lon)
        nearby = []
        for dlat in [-1, 0, 1]:
            for dlon in [-1, 0, 1]:
                cell = (center_cell[0] + dlat, center_cell[1] + dlon)
                if cell in self.grid:
                    for order_id in self.grid[cell]:
                        nearby.append(self.orders[order_id])
        return nearby


@dataclass
class GlobalState:
    unclaimed_grid: SpatialGrid
    rally_lat: float | None = None
    rally_lon: float | None = None
    hotzone_lat: float | None = None
    hotzone_lon: float | None = None


async def send_to_db(message: str) -> None:
    """Enqueues a message for the asynchronous telemetry flusher to process."""
    if TELEMETRY_QUEUE is None:
        return
    try:
        TELEMETRY_QUEUE.put_nowait(message)
    except asyncio.QueueFull:
        # Backpressure: Drop the oldest packet, append the new fresh packet
        try:
            _ = TELEMETRY_QUEUE.get_nowait()
            TELEMETRY_QUEUE.task_done()  # Crucial to structurally balance join() tasks
        except asyncio.QueueEmpty:
            pass
        try:
            TELEMETRY_QUEUE.put_nowait(message)
        except asyncio.QueueFull:
            pass


async def telemetry_flusher(queue: asyncio.Queue[str]) -> None:
    """Dedicated background task extracting from the queue and streaming to C++."""
    reader = None
    writer = None
    try:
        while True:
            message = await queue.get()

            if writer is None or writer.is_closing():
                try:
                    reader, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), timeout=2.0)
                except (OSError, asyncio.TimeoutError) as e:
                    print(f"[FLUSHER] Reconnect failed: {e}")
                    queue.task_done()
                    await asyncio.sleep(1)
                    continue

            try:
                writer.write(message.encode())
                await writer.drain()

                resp = await asyncio.wait_for(reader.read(1024), timeout=1.0)
                if not resp:
                    writer.close()
                    await writer.wait_closed()
            except (asyncio.TimeoutError, OSError) as e:
                print(f"[FLUSHER ERROR] Resetting connection: {e}")
                if writer:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except OSError as close_err:
                        print(f"[FLUSHER WARN] Socket close error: {close_err}")
                writer = None
            finally:
                queue.task_done()
    except asyncio.CancelledError:
        if writer:
            try:
                writer.close()
                await writer.wait_closed()
            except OSError as close_err:
                print(f"[FLUSHER WARN] Shutdown close error: {close_err}")
        raise


async def fetch_global_state() -> GlobalState:
    state = GlobalState(unclaimed_grid=SpatialGrid())
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), timeout=0.5)
        writer.write(b"GET_ALL\n")
        await writer.drain()

        data = b""
        try:
            while True:
                chunk = await asyncio.wait_for(reader.read(16384), timeout=0.5)
                if not chunk:
                    break
                data += chunk
        except asyncio.TimeoutError:
            pass
        finally:
            writer.close()
            await writer.wait_closed()

        snapshot = data.decode("utf-8", errors="ignore")
        entries = snapshot.split("|")

        for entry in entries:
            parts = entry.split(" ")
            if len(parts) >= 2:
                if parts[0].startswith("MANUAL-") or parts[0].startswith("AUTO-"):
                    order_id = parts[0]
                    data_str = parts[1].strip()

                    if "CLAIMED" not in data_str and "DONE" not in data_str:
                        coords = data_str.split(",")
                        if len(coords) >= 2:
                            state.unclaimed_grid.add_order(DeliveryOrder(
                                id=order_id,
                                lat=float(coords[0]),
                                lon=float(coords[1]),
                                cargo=coords[2] if len(coords) > 2 else "STD"
                            ))

                elif parts[0] == "RALLY":
                    coords_str = parts[1].strip()
                    if coords_str.upper() == "CLEAR":
                        state.rally_lat = None
                        state.rally_lon = None
                    else:
                        coords = coords_str.split(",")
                        if len(coords) == 2:
                            try:
                                state.rally_lat = float(coords[0])
                                state.rally_lon = float(coords[1])
                            except ValueError:
                                print(f"[STATE WARN] Invalid RALLY coordinates: {coords_str}")

                elif parts[0] == "HOTZONE":
                    coords_str = parts[1].strip()
                    coords = coords_str.split(",")
                    if len(coords) == 2:
                        state.hotzone_lat = float(coords[0])
                        state.hotzone_lon = float(coords[1])
    except asyncio.TimeoutError:
        print("[DB ERROR] Timeout connecting to database for GET_ALL")
    except OSError as e:
        print(f"[DB ERROR] Global state fetch OS error: {e}")
    return state


async def get_osrm_route(session: aiohttp.ClientSession, start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> tuple[list[list[float]], float]:
    cache_key = f"{start_lat:.3f},{start_lon:.3f}-{end_lat:.3f},{end_lon:.3f}"

    if ROUTE_CACHE_LOCK:
        async with ROUTE_CACHE_LOCK:
            if cache_key in ROUTE_CACHE:
                cached = ROUTE_CACHE[cache_key]
                return cached["route"], cached["duration"]

    if OSRM_CIRCUIT_BREAKER.can_execute():
        url = f"http://router.project-osrm.org/route/v1/driving/{start_lon},{start_lat};{end_lon},{end_lat}?overview=full&geometries=geojson"
        try:
            async with session.get(url, timeout=3.0) as response:
                if response.status == 200:
                    data = await response.json()
                    if data.get("code") == "Ok":
                        route = data["routes"][0]
                        coords = route["geometry"]["coordinates"]
                        duration = route["duration"]

                        if ROUTE_CACHE_LOCK:
                            async with ROUTE_CACHE_LOCK:
                                ROUTE_CACHE[cache_key] = {"route": coords, "duration": duration}

                        OSRM_CIRCUIT_BREAKER.record_success()
                        return coords, duration
                    else:
                        print(f"[OSRM ERROR] OSRM returned non-Ok code: {data.get('code')}")
                else:
                    print(f"[OSRM ERROR] Bad response status {response.status}")
                    OSRM_CIRCUIT_BREAKER.record_failure()
        except asyncio.TimeoutError:
            print(f"[OSRM ERROR] Connection timeout for route {start_lat},{start_lon} to {end_lat},{end_lon}")
            OSRM_CIRCUIT_BREAKER.record_failure()
        except aiohttp.ClientError as e:
            print(f"[OSRM ERROR] Client error fetching route: {e}")
            OSRM_CIRCUIT_BREAKER.record_failure()
    else:
        pass

    # Fallback to straight-line euclidian distance
    dist = math.sqrt((end_lat - start_lat) ** 2 + (end_lon - start_lon) ** 2)
    duration = (dist / 0.00003) * 0.1
    return [[start_lon, start_lat], [end_lon, end_lat]], duration


async def get_smart_route(session: aiohttp.ClientSession, start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> tuple[list[list[float]], float]:
    route, duration = await get_osrm_route(session, start_lat, start_lon, end_lat, end_lon)

    intersects_traffic = False
    if route:
        for pt in route[::5]:
            dist = math.sqrt(
                (pt[1] - TRAFFIC_ZONE["lat"]) ** 2 + (pt[0] - TRAFFIC_ZONE["lon"]) ** 2
            )
            if dist < TRAFFIC_ZONE["radius"]:
                intersects_traffic = True
                break

    if intersects_traffic:
        detour_lat = TRAFFIC_ZONE["lat"] - 0.015
        detour_lon = TRAFFIC_ZONE["lon"]
        route1, dur1 = await get_osrm_route(session, start_lat, start_lon, detour_lat, detour_lon)
        route2, dur2 = await get_osrm_route(session, detour_lat, detour_lon, end_lat, end_lon)

        if route1 and route2:
            route = route1 + route2[1:]
            duration = dur1 + dur2

    return route, duration


async def _probe_drivable_land(
    session: aiohttp.ClientSession,
    lat: float,
    lon: float,
    max_dist_m: float = 250.0,
) -> tuple[SnapStatus, tuple[float, float] | None]:
    cell_key = (round(lat, 3), round(lon, 3))

    if LAND_MASK_LOCK:
        async with LAND_MASK_LOCK:
            if cell_key in LAND_MASK_CACHE:
                cached = LAND_MASK_CACHE[cell_key]
                return (SnapStatus.LAND, cached) if cached is not None else (SnapStatus.WATER, None)

    if not OSRM_CIRCUIT_BREAKER.can_execute():
        return (SnapStatus.UNAVAILABLE, None)

    url = f"https://router.project-osrm.org/nearest/v1/driving/{lon:.5f},{lat:.5f}?number=1"
    try:
        async with session.get(url, timeout=2.0) as response:
            if response.status == 200:
                data = await response.json()
                waypoints = data.get("waypoints") or []
                OSRM_CIRCUIT_BREAKER.record_success()
                if data.get("code") == "Ok" and waypoints:
                    wp = waypoints[0]
                    dist_m = float(wp.get("distance", float("inf")))
                    loc = wp.get("location") or []
                    if dist_m <= max_dist_m and len(loc) >= 2:
                        snapped = (float(loc[1]), float(loc[0]))
                        if LAND_MASK_LOCK:
                            async with LAND_MASK_LOCK:
                                LAND_MASK_CACHE[cell_key] = snapped
                        return (SnapStatus.LAND, snapped)
                if LAND_MASK_LOCK:
                    async with LAND_MASK_LOCK:
                        LAND_MASK_CACHE[cell_key] = None
                return (SnapStatus.WATER, None)
            print(f"[OSRM NEAREST ERROR] Bad response status {response.status}")
            OSRM_CIRCUIT_BREAKER.record_failure()
    except asyncio.TimeoutError:
        print(f"[OSRM NEAREST ERROR] Timeout snapping coord {lat:.5f},{lon:.5f}")
        OSRM_CIRCUIT_BREAKER.record_failure()
    except (aiohttp.ClientError, ValueError, TypeError, KeyError) as e:
        print(f"[OSRM NEAREST ERROR] Snap failed for {lat:.5f},{lon:.5f}: {e}")
        OSRM_CIRCUIT_BREAKER.record_failure()

    return (SnapStatus.UNAVAILABLE, None)


async def snap_to_drivable_land(
    session: aiohttp.ClientSession,
    lat: float,
    lon: float,
    max_dist_m: float = 250.0,
) -> tuple[float, float] | None:
    status, snapped = await _probe_drivable_land(session, lat, lon, max_dist_m=max_dist_m)
    return snapped if status == SnapStatus.LAND else None


async def resolve_land_hub(
    session: aiohttp.ClientSession,
    center_lat: float,
    center_lon: float,
    dlat: float,
    dlon: float,
) -> list[float]:
    target_lat = center_lat + dlat
    target_lon = center_lon + dlon

    if dlat == 0.0 and dlon == 0.0:
        status, snapped = await _probe_drivable_land(session, center_lat, center_lon)
        if status == SnapStatus.LAND and snapped is not None:
            return [snapped[0], snapped[1]]
        if status == SnapStatus.UNAVAILABLE:
            return [center_lat, center_lon]
        for radius in (0.005, 0.010, 0.018):
            for deg in range(0, 360, 30):
                rad = math.radians(deg)
                cand_lat = center_lat + radius * math.cos(rad)
                cand_lon = center_lon + radius * math.sin(rad)
                status, snapped = await _probe_drivable_land(session, cand_lat, cand_lon)
                if status == SnapStatus.LAND and snapped is not None:
                    return [snapped[0], snapped[1]]
                if status == SnapStatus.UNAVAILABLE:
                    return [center_lat, center_lon]
        return [center_lat, center_lon]

    base_angle = math.atan2(dlon, dlat)
    base_radius = math.hypot(dlat, dlon)
    bearing_offsets_deg = [0, 30, -30, 60, -60, 90, -90, 120, -120, 150, -150, 180]

    for scale in (1.0, 0.7, 0.45, 0.25):
        r = base_radius * scale
        for deg_offset in bearing_offsets_deg:
            angle = base_angle + math.radians(deg_offset)
            cand_lat = center_lat + r * math.cos(angle)
            cand_lon = center_lon + r * math.sin(angle)
            status, snapped = await _probe_drivable_land(session, cand_lat, cand_lon)
            if status == SnapStatus.LAND and snapped is not None:
                return [snapped[0], snapped[1]]
            if status == SnapStatus.UNAVAILABLE:
                return [target_lat, target_lon]

    if "HUB_CENTRAL" in LOGISTICS_NODES:
        return list(LOGISTICS_NODES["HUB_CENTRAL"])
    return [target_lat, target_lon]


# --- THE GANGES GEOFENCE & LAND MASK ---
async def get_valid_land_coord(session: aiohttp.ClientSession) -> tuple[float, float]:
    if OSRM_CIRCUIT_BREAKER.can_execute():
        for _ in range(6):
            cand_lat = random.uniform(CITY_BOUNDS[0], CITY_BOUNDS[1])
            cand_lon = random.uniform(CITY_BOUNDS[2], CITY_BOUNDS[3])
            snapped = await snap_to_drivable_land(session, cand_lat, cand_lon)
            if snapped is not None:
                return snapped

    if LOGISTICS_NODES:
        _, hub_coords = random.choice(list(LOGISTICS_NODES.items()))
        return (
            hub_coords[0] + random.uniform(-0.002, 0.002),
            hub_coords[1] + random.uniform(-0.002, 0.002),
        )
    return CITY_CENTER[0], CITY_CENTER[1]


class Rider:
    def __init__(self, rider_id: int, is_qrt: bool = False):
        self.rider_id = rider_id
        self.is_qrt = is_qrt
        self.current_lat = 0.0
        self.current_lon = 0.0

    async def drive_route(self, route_coords: list[list[float]], is_premium: bool = False, tier_override: str | None = None) -> None:
        self.current_lat, self.current_lon = route_coords[0][1], route_coords[0][0]
        route_string = ";".join([f"{wp[1]:.5f},{wp[0]:.5f}" for wp in route_coords])

        await send_to_db(f"SET R-{self.rider_id}_route {route_string}\n")

        base_sleep = 0.05 if is_premium else 0.1
        tier_flag = tier_override if tier_override else ("PRM" if is_premium else "STD")

        for i in range(len(route_coords) - 1):
            start_lon, start_lat = route_coords[i]
            end_lon, end_lat = route_coords[i + 1]
            distance = math.sqrt((end_lat - start_lat) ** 2 + (end_lon - start_lon) ** 2)
            steps = max(1, int(distance / 0.00003))
            lat_step = (end_lat - start_lat) / steps
            lon_step = (end_lon - start_lon) / steps
            self.current_lat = start_lat
            self.current_lon = start_lon

            for _ in range(steps):
                self.current_lat += lat_step
                self.current_lon += lon_step

                dist_to_traffic = math.sqrt(
                    (self.current_lat - TRAFFIC_ZONE["lat"]) ** 2
                    + (self.current_lon - TRAFFIC_ZONE["lon"]) ** 2
                )
                in_traffic = dist_to_traffic < TRAFFIC_ZONE["radius"]

                status_flag = "TRAFFIC" if in_traffic else "CLEAR"
                await send_to_db(
                    f"SET R-{self.rider_id}_loc {self.current_lat:.5f},{self.current_lon:.5f},{status_flag},{tier_flag}\n"
                )

                actual_sleep = base_sleep * 3 if in_traffic else base_sleep
                await asyncio.sleep(actual_sleep)

        self.current_lat, self.current_lon = route_coords[-1][1], route_coords[-1][0]

    async def update_loop(self, session: aiohttp.ClientSession) -> None:
        # Stagger engine starts to prevent OSRM DDoS
        await asyncio.sleep(random.uniform(0.1, 3.0))

        if self.is_qrt:
            _, hub_coords = random.choice(list(LOGISTICS_NODES.items()))
            self.current_lat, self.current_lon = hub_coords[0], hub_coords[1]
        else:
            self.current_lat, self.current_lon = await get_valid_land_coord(session)

        while True:
            state: GlobalState = await fetch_global_state()

            # --- QRT/PRM RALLY OVERRIDE & PRE-POSITIONING ---
            is_prm = getattr(self, "tier", None) == "PRM"
            has_rally = (state.rally_lat is not None and state.rally_lon is not None)

            if (self.is_qrt or is_prm) and has_rally:
                # Rally point exists: override everything and go instantly
                target_lat, target_lon = state.rally_lat, state.rally_lon
                dist = math.sqrt((self.current_lat - target_lat) ** 2 + (self.current_lon - target_lon) ** 2)

                if dist > 0.002:
                    route_to_rally, _ = await get_smart_route(
                        session, self.current_lat, self.current_lon, target_lat, target_lon
                    )
                    if route_to_rally:
                        tier_lbl = "QRT" if self.is_qrt else "PRM"
                        await self.drive_route(route_to_rally, False, tier_lbl)
                        await send_to_db(f"SET R-{self.rider_id}_route CLEAR\n")

                await send_to_db(
                    f"SET R-{self.rider_id}_loc {self.current_lat:.5f},{self.current_lon:.5f},IDLE,{'QRT' if self.is_qrt else 'PRM'}\n"
                )
                await asyncio.sleep(1)
                continue

            elif self.is_qrt and len(state.unclaimed_grid.orders) == 0:
                # Normal pre-positioning to hotzones if absolutely idle
                target_lat, target_lon = self.current_lat, self.current_lon
                if state.hotzone_lat is not None:
                    target_lat = state.hotzone_lat + random.uniform(-0.003, 0.003)
                    target_lon = state.hotzone_lon + random.uniform(-0.003, 0.003)

                dist = math.sqrt((self.current_lat - target_lat) ** 2 + (self.current_lon - target_lon) ** 2)
                if dist > 0.002:
                    route_to_rally, _ = await get_smart_route(
                        session, self.current_lat, self.current_lon, target_lat, target_lon
                    )
                    if route_to_rally:
                        await self.drive_route(route_to_rally, False, "QRT")
                        await send_to_db(f"SET R-{self.rider_id}_route CLEAR\n")

                await send_to_db(
                    f"SET R-{self.rider_id}_loc {self.current_lat:.5f},{self.current_lon:.5f},IDLE,QRT\n"
                )
                await asyncio.sleep(1)
                continue

            # --- THE BACKPACK LOGIC ---
            backpack: list[DeliveryOrder] = []
            all_orders = list(state.unclaimed_grid.orders.values())

            manual_orders = [o for o in all_orders if o.id.startswith("MANUAL-")]
            target_orders = manual_orders if manual_orders else all_orders

            if target_orders:
                # 1. Claim primary order
                primary_order = random.choice(target_orders)
                await send_to_db(f"SET {primary_order.id} {primary_order.lat:.5f},{primary_order.lon:.5f},{primary_order.cargo},CLAIMED\n")
                backpack.append(primary_order)

                # 2. Wait for Proximity Batching
                await asyncio.sleep(1.5)
                new_state = await fetch_global_state()

                nearby_orders = new_state.unclaimed_grid.get_nearby_orders(primary_order.lat, primary_order.lon)

                for nearby_order in nearby_orders:
                    if nearby_order.id != primary_order.id:
                        dist_between_orders = math.sqrt(
                            (primary_order.lat - nearby_order.lat) ** 2
                            + (primary_order.lon - nearby_order.lon) ** 2
                        )
                        if dist_between_orders < 0.015:
                            backpack.append(nearby_order)
                            await send_to_db(
                                f"SET {nearby_order.id} {nearby_order.lat:.5f},{nearby_order.lon:.5f},{nearby_order.cargo},CLAIMED\n"
                            )
                            break

            # --- ROUTE TO HUB ---
            route_to_hub = []
            while not route_to_hub:
                if self.is_qrt and not backpack:
                    break

                if backpack:
                    _, hub_coords = min(
                        LOGISTICS_NODES.items(),
                        key=lambda x: math.sqrt(
                            (self.current_lat - x[1][0]) ** 2 + (self.current_lon - x[1][1]) ** 2
                        ),
                    )
                elif state.hotzone_lat and random.random() > 0.5:
                    hub_coords = [state.hotzone_lat, state.hotzone_lon] # type: ignore
                else:
                    _, hub_coords = random.choice(list(LOGISTICS_NODES.items()))

                route_to_hub, _ = await get_smart_route(
                    session, self.current_lat, self.current_lon, hub_coords[0], hub_coords[1]
                )
                if not route_to_hub:
                    self.current_lat, self.current_lon = await get_valid_land_coord(session)

            if not self.is_qrt or backpack:
                await self.drive_route(route_to_hub, False)

            await asyncio.sleep(1)

            # --- MULTI-STOP DELIVERY ---
            if backpack:
                i = 0
                while i < len(backpack):
                    order = backpack[i]
                    is_premium_run = order.cargo == "MED" or random.random() < 0.25

                    # QRT/PRM Rally Intercept mid-delivery
                    is_prm = getattr(self, "tier", None) == "PRM" or is_premium_run
                    if (self.is_qrt or is_prm):
                        # RE-FETCH STATE TO CHECK FOR RALLY
                        check_state = await fetch_global_state()
                        if check_state.rally_lat is not None and check_state.rally_lon is not None:
                            # Abort remaining orders and return them to the available pool
                            for dropped_order in backpack[i:]:
                                await send_to_db(f"SET {dropped_order.id} {dropped_order.lat:.5f},{dropped_order.lon:.5f},{dropped_order.cargo},UNCLAIMED\n")
                            backpack.clear()

                            # Route directly to RALLY instantly
                            target_lat, target_lon = check_state.rally_lat, check_state.rally_lon
                            dist = math.sqrt((self.current_lat - target_lat) ** 2 + (self.current_lon - target_lon) ** 2)
                            if dist > 0.002:
                                route_to_rally, _ = await get_smart_route(
                                    session, self.current_lat, self.current_lon, target_lat, target_lon
                                )
                                if route_to_rally:
                                    tier_lbl = "QRT" if self.is_qrt else "PRM"
                                    await self.drive_route(route_to_rally, False, tier_lbl)
                            break

                    route_to_cust, duration = await get_smart_route(
                        session, self.current_lat, self.current_lon, order.lat, order.lon
                    )

                    if route_to_cust:
                        eta_minutes = max(1, int(duration / 60))
                        await send_to_db(f"SET {order.id}_ETA {eta_minutes}\n")
                        await self.drive_route(route_to_cust, is_premium_run)

                    await send_to_db(
                        f"SET {order.id} {order.lat},{order.lon},{order.cargo},DONE\n"
                    )
                    await asyncio.sleep(1)
                    i += 1

                await send_to_db(f"SET R-{self.rider_id}_route CLEAR\n")

            if not backpack and not self.is_qrt:
                await send_to_db(
                    f"SET R-{self.rider_id}_loc {self.current_lat:.5f},{self.current_lon:.5f},IDLE,STD\n"
                )
                await asyncio.sleep(1)


async def simulate_heatmap() -> None:
    try:
        import numpy as np
        from sklearn.cluster import DBSCAN
    except ImportError:
        print("Scikit-learn or numpy missing. Heatmap clustering disabled.")
        return

    while True:
        try:
            state = await fetch_global_state()
            active_orders = list(state.unclaimed_grid.orders.values())

            if len(active_orders) > 0:
                coords = [[order.lat, order.lon] for order in active_orders]
                heatmap_str = ";".join([f"{o.lat:.5f},{o.lon:.5f}" for o in active_orders])
                await send_to_db(f"SET HEATMAP_DATA {heatmap_str}\n")

                # Single authoritative DBSCAN surge & hotzone controller
                points = np.array(coords)
                db = DBSCAN(eps=0.012, min_samples=3).fit(points)
                labels = db.labels_

                unique_labels = set(labels)
                unique_labels.discard(-1)

                if len(unique_labels) > 0:
                    largest_cluster = max(unique_labels, key=lambda lbl: list(labels).count(lbl))
                    cluster_points = points[labels == largest_cluster]
                    centroid = cluster_points.mean(axis=0)

                    await send_to_db('SET SURGE_STATE {"active": true, "multiplier": 1.8}\n')
                    await send_to_db(f"SET HOTZONE {centroid[0]:.5f},{centroid[1]:.5f}\n")
                else:
                    await send_to_db('SET SURGE_STATE {"active": false, "multiplier": 1.0}\n')
                    await send_to_db("SET HOTZONE CLEAR\n")
            else:
                await send_to_db("SET HEATMAP_DATA CLEAR\n")
                await send_to_db('SET SURGE_STATE {"active": false, "multiplier": 1.0}\n')
                await send_to_db("SET HOTZONE CLEAR\n")

        except (OSError, ValueError, RuntimeError) as e:
            print(f"[HEATMAP ERROR] Clustering failure: {e}")

        await asyncio.sleep(5)


async def auto_order_generator(session: aiohttp.ClientSession) -> None:
    """Spawns synthetic AUTO-SYS orders; SURGE_STATE is emitted exclusively by simulate_heatmap()."""
    while True:
        await asyncio.sleep(random.uniform(5.0, 10.0))

        auto_id = f"AUTO-SYS-{random.randint(1000, 9999)}"
        auto_lat, auto_lon = await get_valid_land_coord(session)
        await send_to_db(f"SET {auto_id} {auto_lat:.5f},{auto_lon:.5f},STD\n")


async def main() -> None:
    # --- DYNAMIC GEOLOCATION ---
    # Safe to block briefly before anything else starts
    env_city = os.getenv("SIM_CITY", "").strip()
    if env_city:
        city = env_city
    else:
        try:
            if sys.stdin.isatty():
                city = input("🌍 Enter a city name to simulate [Patna, India]: ").strip()
            else:
                city = "Patna, India"
        except EOFError:
            city = "Patna, India"
        if not city:
            city = "Patna, India"

    print(f"🛰️  Geolocating {city} via Nominatim OSINT...")
    
    global CITY_BOUNDS, CITY_CENTER, LAND_MASK_LOCK, ROUTE_CACHE_LOCK, TELEMETRY_QUEUE, TRAFFIC_ZONE
    ROUTE_CACHE_LOCK = asyncio.Lock()
    LAND_MASK_LOCK = asyncio.Lock()
    TELEMETRY_QUEUE = asyncio.Queue(maxsize=10000)

    async with aiohttp.ClientSession() as session:
        headers = {"User-Agent": "SwiftTrack-Agent/1.0"}
        async with session.get(f"https://nominatim.openstreetmap.org/search?q={city}&format=json", headers=headers) as resp:
            data = await resp.json()
            if not data:
                print("❌ City not found! Defaulting to Patna.")
                lat, lon = 25.618, 85.135
                CITY_BOUNDS = [25.59, 25.65, 85.10, 85.20]
                CITY_CENTER = [lat, lon]
            else:
                top = data[0]
                lat = float(top['lat'])
                lon = float(top['lon'])
                CITY_CENTER = [lat, lon]
                MAX_DELTA = 0.045
                CITY_BOUNDS = [lat - MAX_DELTA, lat + MAX_DELTA, lon - MAX_DELTA, lon + MAX_DELTA]
                print(f"✅ Anchored to {lat}, {lon}. Clamped bounds: {CITY_BOUNDS}")

            LOGISTICS_NODES.clear()
            hub_central = await resolve_land_hub(session, lat, lon, 0.0, 0.0)
            LOGISTICS_NODES["HUB_CENTRAL"] = hub_central
            hub_offsets = {
                "HUB_NORTH": (0.025, 0.0),
                "HUB_SOUTH": (-0.025, 0.0),
                "HUB_WEST": (0.0, -0.025),
                "HUB_EAST": (0.0, 0.025),
            }
            for hub_id, (dlat, dlon) in hub_offsets.items():
                LOGISTICS_NODES[hub_id] = await resolve_land_hub(session, lat, lon, dlat, dlon)
            print(f"🏭 Snapped land hubs: {LOGISTICS_NODES}")

            TRAFFIC_ZONE = {"lat": lat + 0.002, "lon": lon - 0.002, "radius": 0.012}

    print("🚦 Dispatching Fleet (15 Standard, 5 Quick Response)...")
    print("🔥 Igniting Predictive Demand Engine & AI Rebalancer...")
    print("🚧 Smart Choke-Point Routing Active...")
    
    # Flush database before new session starts
    await send_to_db("FLUSH\n")
    
    # Send city center config strictly immediately so frontend receives it
    await send_to_db(f"SET CITY_CENTER {CITY_CENTER[0]},{CITY_CENTER[1]}\n")
    await send_to_db(f"SET CITY_BOUNDS {CITY_BOUNDS[0]},{CITY_BOUNDS[1]},{CITY_BOUNDS[2]},{CITY_BOUNDS[3]}\n")
    await send_to_db(f"SET TRAFFIC_ZONE {TRAFFIC_ZONE['lat']},{TRAFFIC_ZONE['lon']},{TRAFFIC_ZONE['radius']}\n")
    
    # Broadcast Hub positions
    for hub_id, coords in LOGISTICS_NODES.items():
        await send_to_db(f"SET {hub_id} {coords[0]:.5f},{coords[1]:.5f}\n")

    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()

    def signal_handler():
        print("\n🛑 Received termination signal! Commencing graceful shutdown...")
        if main_task and not main_task.done():
            main_task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, signal_handler)

    try:
        async with aiohttp.ClientSession() as session:
            active_riders = []
            for i in range(1, 16):
                active_riders.append(Rider(rider_id=i, is_qrt=False))
            for i in range(16, 21):
                active_riders.append(Rider(rider_id=i, is_qrt=True))

            background_tasks = []
            for rider in active_riders:
                background_tasks.append(asyncio.create_task(rider.update_loop(session)))

            background_tasks.append(asyncio.create_task(simulate_heatmap()))
            background_tasks.append(asyncio.create_task(auto_order_generator(session)))

            flusher_task = asyncio.create_task(telemetry_flusher(TELEMETRY_QUEUE))

            try:
                while True:
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                print("\n🛑 Halting Rider tasks & Predictor loop...")
                for task in background_tasks:
                    task.cancel()

                await asyncio.gather(*background_tasks, return_exceptions=True)

                print("⏳ Draining telemetry buffer... (preventing zombie packets)")
                if TELEMETRY_QUEUE:
                    try:
                        await asyncio.wait_for(TELEMETRY_QUEUE.join(), timeout=3.0)
                    except asyncio.TimeoutError:
                        print("⚠️ Telemetry queue drain timed out.")

                flusher_task.cancel()
                try:
                    await flusher_task
                except asyncio.CancelledError:
                    pass

                print("🔌 Closing network sessions seamlessly.")
                raise
    except asyncio.CancelledError:
        print("✅ Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
