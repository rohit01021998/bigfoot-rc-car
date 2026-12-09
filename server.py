#!/usr/bin/env python3
"""Web controller for the Bigfoot car. Run: .venv/bin/python server.py  ->  http://localhost:8765"""
import asyncio, json, pathlib
from aiohttp import web
from bigfoot import BigfootCar

ROOT = pathlib.Path(__file__).parent / "web"
car = BigfootCar()
state = {"paired": False, "car_id": None, "busy": False}
lock = asyncio.Lock()
clients = set()


async def broadcast_status():
    msg = json.dumps({"type": "status", **state})
    for ws in list(clients):
        try: await ws.send_str(msg)
        except Exception: clients.discard(ws)


async def do_pair():
    if state["busy"]: return
    state["busy"] = True; await broadcast_status()
    try:
        async with lock:
            await car.stop_broadcast()
            cid = await car.pair(timeout=15)
            state.update(paired=True, car_id=cid.hex())
            await car.stop()
    except asyncio.TimeoutError:
        state["error"] = "No reply from car. Is it switched on?"
    finally:
        state["busy"] = False
        await broadcast_status(); state.pop("error", None)


async def ws_handler(req):
    ws = web.WebSocketResponse(heartbeat=10); await ws.prepare(req)
    clients.add(ws); await broadcast_status()
    try:
        async for m in ws:
            if m.type != web.WSMsgType.TEXT:
                continue
            try: d = json.loads(m.data)
            except ValueError: continue
            if d["type"] == "pair":
                asyncio.create_task(do_pair())
            elif d["type"] == "drive" and state["paired"] and not state["busy"]:
                async with lock:
                    await car.drive(forward=d.get("forward", 0), turn=d.get("turn", 0),
                                    speed=int(d.get("speed", 40)), steer=int(d.get("steer", 100)),
                                    funcs=int(d.get("funcs", 0)))
    finally:
        clients.discard(ws)
        if not clients and state["paired"]:
            async with lock: await car.stop()   # safety: stop when the page closes
    return ws


async def index(req): return web.FileResponse(ROOT / "index.html")


async def on_start(app): await car.open()


async def on_stop(app):
    try: await car.stop(); await asyncio.sleep(0.3); await car.stop_broadcast()
    except Exception: pass


app = web.Application()
app.router.add_get("/", index)
app.router.add_get("/ws", ws_handler)
app.on_startup.append(on_start); app.on_cleanup.append(on_stop)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8765)
