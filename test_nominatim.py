import asyncio
import aiohttp

async def main():
    async with aiohttp.ClientSession() as session:
        headers = {"User-Agent": "SwiftTrack-Agent/1.0"}
        async with session.get("https://nominatim.openstreetmap.org/search?q=Patna,%20India&format=json", headers=headers) as resp:
            data = await resp.json()
            print(data[0]['lat'], data[0]['lon'])
            print(data[0]['boundingbox'])

asyncio.run(main())
