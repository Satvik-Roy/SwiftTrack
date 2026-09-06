import asyncio
import math
import random
from dataclasses import dataclass
from typing import Optional, List, Tuple, Dict, Any

import aiohttp

HOST = "127.0.0.1"
PORT = 8080

MIN_LAT, MAX_LAT = 25.5900, 25.6500
MIN_LON, MAX_LON = 85.1000, 85.2000

TRAFFIC_ZONE = {"lat": 25.6100, "lon": 85.1300, "radius": 0.012}

LOGISTICS_NODES = {
    "North Hub": [25.6180, 85.1354],
    "Central Hub": [25.6181, 85.1350],
    "South Node": [25.6119, 85.1189],
    "West Node": [25.6114, 85.1158],
    "East Hub": [25.6250, 85.1200],
    "City Center Hub": [25.6050, 85.1450],
}

# --- THE OSRM RATE LIMIT FIX ---
ROUTE_CACHE: Dict[str, Dict[str, Any]] = {}


@dataclass
class GlobalState:
    order_id: Optional[str] = None
    order_lat: Optional[float] = None
    order_lon: Optional[float] = None
    cargo_type: Optional[str] = None
    rally_lat: Optional[float] = None
    rally_lon: Optional[float] = None
    hotzone_lat: Optional[float] = None
    hotzone_lon: Optional[float] = None


@dataclass
class DeliveryOrder:
    id: str
    lat: float
    lon: float
    cargo: str


async def send_to_db(message: str) -> None:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(HOST, PORT), timeout=1.0)
        writer.write(message.encode())
        await writer.drain()
        await asyncio.wait_for(reader.read(1024), timeout=1.0)
        writer.close()
        await writer.wait_closed()
    except asyncio.TimeoutError:
        print(f"[DB ERROR] Connection timeout while sending message: {message.strip()}")
    except OSError as e:
        print(f"[DB ERROR] OS connection error: {e}")


async def fetch_global_state() -> GlobalState:
    state = GlobalState()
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
            # End of stream chunking via timeout if server keeps socket open
            pass
        finally:
            writer.close()
            await writer.wait_closed()

        snapshot = data.decode("utf-8", errors="ignore")
        entries = snapshot.split("|")

        for entry in entries:
            parts = entry.split(" ")
            if len(parts) >= 2:
                if parts[0].startswith("MANUAL-"):
                    order_id = parts[0]
                    data_str = parts[1].strip()

                    if "CLAIMED" not in data_str and "DONE" not in data_str:
                        coords = data_str.split(",")
                        if len(coords) >= 2:
                            await send_to_db(f"SET {order_id} {data_str},CLAIMED\n")
                            state.order_id = order_id
                            state.order_lat = float(coords[0])
                            state.order_lon = float(coords[1])
                            state.cargo_type = (
                                coords[2] if len(coords) > 2 else "STD"
                            )

                elif parts[0] == "RALLY":
                    coords_str = parts[1].strip()
                    coords = coords_str.split(",")
                    if len(coords) == 2:
                        state.rally_lat = float(coords[0])
                        state.rally_lon = float(coords[1])

                elif parts[0] == "HOTZONE":
                    coords_str = parts[1].strip()
                    coords = coords_str.split(",")
                    if len(coords) == 2:
                        state.hotzone_lat = float(coords[0])
                        state.hotzone_lon = float(coords[1])
    except asyncio.TimeoutError:
        print("[DB ERROR] Timeout connecting to database for GET_ALL")
    except OSError as e:
        # Avoid spamming massive generic errors if DB is just down temporarily
        print(f"[DB ERROR] Global state fetch OS error: {e}")
    return state


async def get_osrm_route(session: aiohttp.ClientSession, start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> Tuple[List[List[float]], float]:
    cache_key = f"{start_lat:.3f},{start_lon:.3f}-{end_lat:.3f},{end_lon:.3f}"
    if cache_key in ROUTE_CACHE:
        return ROUTE_CACHE[cache_key]["route"], ROUTE_CACHE[cache_key]["duration"]

    url = f"http://router.project-osrm.org/route/v1/driving/{start_lon},{start_lat};{end_lon},{end_lat}?overview=full&geometries=geojson"
    try:
        async with session.get(url, timeout=3.0) as response:
            if response.status == 200:
                data = await response.json()
                if data.get("code") == "Ok":
                    route = data["routes"][0]
                    coords = route["geometry"]["coordinates"]
                    duration = route["duration"]

                    ROUTE_CACHE[cache_key] = {"route": coords, "duration": duration}
                    return coords, duration
            else:
                print(f"[OSRM ERROR] Bad response status {response.status}")
    except asyncio.TimeoutError:
        print(f"[OSRM ERROR] Connection timeout for route {start_lat},{start_lon} to {end_lat},{end_lon}")
    except aiohttp.ClientError as e:
        print(f"[OSRM ERROR] Client error fetching route: {e}")

    # Fallback to straight-line euclidian distance
    dist = math.sqrt((end_lat - start_lat) ** 2 + (end_lon - start_lon) ** 2)
    duration = (dist / 0.00003) * 0.1
    return [[start_lon, start_lat], [end_lon, end_lat]], duration


async def get_smart_route(session: aiohttp.ClientSession, start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> Tuple[List[List[float]], float]:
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


# --- THE GANGES GEOFENCE ---
def get_valid_land_coord() -> Tuple[float, float]:
    while True:
        lat = random.uniform(MIN_LAT, MAX_LAT)
        lon = random.uniform(MIN_LON, MAX_LON)
        # Mathematical approximation of the Ganges southern bank curve in Patna
        river_bank_lat = 25.6400 - (lon - 85.1000) * 0.25
        if lat < river_bank_lat:
            return lat, lon


class Rider:
    def __init__(self, rider_id: int, is_qrt: bool = False):
        self.rider_id = rider_id
        self.is_qrt = is_qrt
        self.current_lat = 0.0
        self.current_lon = 0.0

    async def drive_route(self, route_coords: List[List[float]], is_premium: bool = False, tier_override: Optional[str] = None) -> None:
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
            hub_name, hub_coords = random.choice(list(LOGISTICS_NODES.items()))
            self.current_lat, self.current_lon = hub_coords[0], hub_coords[1]
        else:
            self.current_lat, self.current_lon = get_valid_land_coord()

        while True:
            state: GlobalState = await fetch_global_state()

            # --- QRT PRE-POSITIONING ---
            if self.is_qrt and state.order_id is None:
                rally_lat, rally_lon = state.rally_lat, state.rally_lon

                if rally_lat is not None and rally_lon is not None:
                    target_lat, target_lon = rally_lat, rally_lon
                elif state.hotzone_lat is not None:
                    target_lat = state.hotzone_lat + random.uniform(-0.003, 0.003)
                    target_lon = state.hotzone_lon + random.uniform(-0.003, 0.003)
                else:
                    target_lat, target_lon = self.current_lat, self.current_lon

                dist = math.sqrt(
                    (self.current_lat - target_lat) ** 2 + (self.current_lon - target_lon) ** 2
                )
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

            # --- THE BACKPACK LOGIC (Manual & Auto Swarm) ---
            backpack: List[DeliveryOrder] = []

            if state.order_id is not None and state.order_lat is not None and state.order_lon is not None and state.cargo_type is not None:
                # 1. Claim Manual Order
                backpack.append(
                    DeliveryOrder(
                        id=state.order_id,
                        lat=state.order_lat,
                        lon=state.order_lon,
                        cargo=state.cargo_type,
                    )
                )
                await send_to_db(
                    f"SET {state.order_id} {state.order_lat},{state.order_lon},{state.cargo_type},CLAIMED\n"
                )

                # 2. Wait for Proximity Batching
                await asyncio.sleep(1.5)
                new_state = await fetch_global_state()
                if (
                    new_state.order_id is not None
                    and new_state.order_lat is not None
                    and new_state.order_lon is not None
                    and new_state.cargo_type is not None
                    and new_state.order_id != state.order_id
                ):
                    dist_between_orders = math.sqrt(
                        (state.order_lat - new_state.order_lat) ** 2
                        + (state.order_lon - new_state.order_lon) ** 2
                    )
                    if dist_between_orders < 0.015:
                        backpack.append(
                            DeliveryOrder(
                                id=new_state.order_id,
                                lat=new_state.order_lat,
                                lon=new_state.order_lon,
                                cargo=new_state.cargo_type,
                            )
                        )
                        await send_to_db(
                            f"SET {new_state.order_id} {new_state.order_lat},{new_state.order_lon},{new_state.cargo_type},CLAIMED\n"
                        )

            elif not self.is_qrt:
                # 3. SWARM BLIPS: Generate an ambient Ghost Order so the rider isn't invisible
                auto_id = f"AUTO-{self.rider_id}-{random.randint(100, 999)}"
                auto_lat, auto_lon = get_valid_land_coord()
                # Broadcast creation to the map
                await send_to_db(f"SET {auto_id} {auto_lat:.5f},{auto_lon:.5f},STD\n")
                await asyncio.sleep(0.5)
                # Claim it immediately
                await send_to_db(f"SET {auto_id} {auto_lat:.5f},{auto_lon:.5f},STD,CLAIMED\n")

                backpack.append(
                    DeliveryOrder(id=auto_id, lat=auto_lat, lon=auto_lon, cargo="STD")
                )

            # --- ROUTE TO HUB ---
            route_to_hub = []
            while not route_to_hub:
                if self.is_qrt and not backpack:
                    break

                if backpack:
                    hub_name, hub_coords = min(
                        LOGISTICS_NODES.items(),
                        key=lambda x: math.sqrt(
                            (self.current_lat - x[1][0]) ** 2 + (self.current_lon - x[1][1]) ** 2
                        ),
                    )
                elif state.hotzone_lat and random.random() > 0.5:
                    hub_coords = [state.hotzone_lat, state.hotzone_lon] # type: ignore
                else:
                    hub_name, hub_coords = random.choice(list(LOGISTICS_NODES.items()))

                route_to_hub, _ = await get_smart_route(
                    session, self.current_lat, self.current_lon, hub_coords[0], hub_coords[1]
                )
                if not route_to_hub:
                    self.current_lat, self.current_lon = (
                        random.uniform(MIN_LAT, MAX_LAT),
                        random.uniform(MIN_LON, MAX_LON),
                    )

            if not self.is_qrt or backpack:
                await self.drive_route(route_to_hub, False)

            await asyncio.sleep(1)

            # --- MULTI-STOP DELIVERY ---
            if backpack:
                for order in backpack:
                    is_premium_run = order.cargo == "MED" or random.random() < 0.25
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

                await send_to_db(f"SET R-{self.rider_id}_route CLEAR\n")

            if not backpack and not self.is_qrt:
                await send_to_db(
                    f"SET R-{self.rider_id}_loc {self.current_lat:.5f},{self.current_lon:.5f},IDLE,STD\n"
                )
                await asyncio.sleep(1)


async def simulate_heatmap() -> None:
    centers = list(LOGISTICS_NODES.values())
    while True:
        active_centers = random.sample(centers, k=random.randint(1, 3))
        points = []

        primary_hotzone = active_centers[0]
        await send_to_db(f"SET HOTZONE {primary_hotzone[0]:.5f},{primary_hotzone[1]:.5f}\n")

        if len(active_centers) > 1:
            await send_to_db("SET SURGE_STATE ON\n")
        else:
            await send_to_db("SET SURGE_STATE OFF\n")

        for center in active_centers:
            for _ in range(40):
                lat = random.gauss(center[0], 0.008)
                lon = random.gauss(center[1], 0.008)
                points.append(f"{lat:.5f},{lon:.5f}")
        heatmap_str = ";".join(points)
        await send_to_db(f"SET HEATMAP_DATA {heatmap_str}\n")
        await asyncio.sleep(15)


async def main() -> None:
    print("🚦 Dispatching Fleet (15 Standard, 5 Quick Response)...")
    print("🔥 Igniting Predictive Demand Engine & AI Rebalancer...")
    print("🚧 Smart Choke-Point Routing Active...")

    async with aiohttp.ClientSession() as session:
        active_riders = []
        for i in range(1, 16):
            active_riders.append(Rider(rider_id=i, is_qrt=False))
        for i in range(16, 21):
            active_riders.append(Rider(rider_id=i, is_qrt=True))

        tasks = []
        for rider in active_riders:
            tasks.append(asyncio.create_task(rider.update_loop(session)))
        
        tasks.append(asyncio.create_task(simulate_heatmap()))
        
        while True:
            await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n🛑 Shutting down Command Center...")