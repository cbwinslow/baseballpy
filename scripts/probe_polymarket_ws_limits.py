"""How many asset ids one Polymarket market socket accepts, and whether subscribing later works (market-recorder 2.1).

Run: uv run --with websockets python scripts/probe_polymarket_ws_limits.py
"""

import asyncio
import json
import time

import httpx
import websockets


async def main() -> None:
    """Try 100 to 2,000 asset ids on one socket, then a later subscribe."""
    toks = []
    for off in range(0, 2000, 500):
        r = httpx.get(
            "https://gamma-api.polymarket.com/markets",
            params={"active": "true", "closed": "false", "limit": 500, "offset": off},
            timeout=60,
        ).json()
        for m in r:
            ids = m.get("clobTokenIds")
            ids = json.loads(ids) if isinstance(ids, str) else ids
            toks += list(ids or [])
    print("tokens available", len(toks))
    for n in (100, 500, 1000, 2000):
        if n > len(toks):
            break
        try:
            async with websockets.connect(
                "wss://ws-subscriptions-clob.polymarket.com/ws/market",
                ping_interval=None,
                max_size=None,
            ) as ws:
                await ws.send(json.dumps({"assets_ids": toks[:n], "type": "market"}))
                t0 = time.time()
                c = 0
                b = 0
                try:
                    while time.time() - t0 < 6:
                        m = await asyncio.wait_for(ws.recv(), 6)
                        c += 1
                        b += len(m)
                except TimeoutError:
                    pass
                print(n, "ok msgs", c, "bytes", b)
        except Exception as e:
            print(n, "FAILED", type(e).__name__, str(e)[:150])
    # dynamic subscribe
    async with websockets.connect(
        "wss://ws-subscriptions-clob.polymarket.com/ws/market", ping_interval=None, max_size=None
    ) as ws:
        await ws.send(json.dumps({"assets_ids": toks[:2], "type": "market"}))
        await asyncio.sleep(2)
        await ws.send(json.dumps({"assets_ids": toks[2:4], "operation": "subscribe"}))
        seen = set()
        t0 = time.time()
        try:
            while time.time() - t0 < 8:
                m = json.loads(await asyncio.wait_for(ws.recv(), 8))
                for it in m if isinstance(m, list) else [m]:
                    seen.add(it.get("asset_id") or "pc")
        except TimeoutError:
            pass
        print(
            "dynamic subscribe saw assets from new tokens:",
            any(t in seen for t in toks[2:4]),
            len(seen),
        )


asyncio.run(main())
