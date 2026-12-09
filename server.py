#!/usr/bin/env python3
"""Web + gamepad controller for the Bigfoot car.  Run: .venv/bin/python -u server.py  ->  http://localhost:8765"""
import asyncio, json, pathlib, time
from aiohttp import web
from bigfoot import BigfootCar
from gamepad import Gamepad

ROOT = pathlib.Path(__file__).parent
CFG_FILE = ROOT / "gamepad.json"
DEFAULT_CFG = {  # EvoFox One S as seen by Linux (generic HID layout); re-bind from the UI
    "throttle_axis": 1, "invert_throttle": True,   # left stick up/down = forward/reverse
    "steer_axis": 2,                                # right stick left/right = steering
    "trigger_axes": [4, 5],                         # LT / RT analog (-1 rest .. +1 full) = speed
    "deadzone": 0.15,
    "buttons": {"speed": 6, "stop": 1, "record": 14, "retrace": 13, "f1": 0, "f2": 3, "f3": 4},
}
cfg = {**DEFAULT_CFG, **(json.loads(CFG_FILE.read_text()) if CFG_FILE.exists() else {})}
cfg["buttons"] = {**DEFAULT_CFG["buttons"], **cfg.get("buttons", {})}

car = BigfootCar()
state = {"paired": False, "car_id": None, "busy": False, "level": 2, "funcs": 0,
         "recording": False, "retracing": False, "path_len": 0, "path_secs": 0.0}
lock = asyncio.Lock()
clients = set()
learn = None                 # action name waiting for a button press
last_button = None
cur = {"forward": 0, "turn": 0, "speed": 0, "steer": 0}
gp_active = False
rec, path, retrace_task = None, [], None
STOP = {"forward": 0, "turn": 0, "speed": 0, "steer": 0}


# ---------------------------------------------------------------- driving core
async def apply(c, source="ui", force=False):
    """Single choke point for every drive command (records it if recording)."""
    global cur
    if not state["paired"] or state["busy"]:
        return
    if retrace_task and source != "retrace":
        return
    new = {k: int(c.get(k, 0)) for k in STOP}
    for k in ("speed", "steer"):                 # 5 % steps: kills analog jitter
        new[k] = 0 if new[k] <= 0 else max(5, round(new[k] / 5) * 5)
    if new == cur and not force:
        return                                   # nothing changed: don't send, don't record
    cur = new
    async with lock:
        await car.drive(cur["forward"], cur["turn"], cur["speed"], cur["steer"], state["funcs"])
    if rec is not None and source != "retrace":
        rec.append((time.monotonic(), dict(cur)))


def toggle_record():
    global rec, path
    if retrace_task:
        return
    if rec is None:
        rec = [(time.monotonic(), dict(STOP))]
        state["recording"] = True
    else:
        rec.append((time.monotonic(), dict(STOP)))
        path, rec = rec, None
        state.update(recording=False, path_len=len(path), path_secs=round(path[-1][0] - path[0][0], 1))


async def _retrace():
    global retrace_task
    try:
        # walk the recording backwards; each command lasts exactly as long as it did,
        # with the direction flipped. Scheduled against a fixed clock so delays never pile up.
        steps = [({**path[i][1], "forward": -path[i][1]["forward"]}, path[i + 1][0] - path[i][0])
                 for i in range(len(path) - 2, -1, -1)]
        t0, at = time.monotonic(), 0.0
        state["retrace_total"] = round(sum(d for _, d in steps), 1)
        for c, dur in steps:
            state["retrace_at"] = round(at, 1)
            wait = t0 + at - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            await apply(c, "retrace")
            at += dur
        await asyncio.sleep(max(0.0, t0 + at - time.monotonic()))
    finally:
        retrace_task = None
        state["retracing"] = False
        await apply(STOP)
        await push()


def toggle_retrace():
    global retrace_task
    if rec is not None:
        toggle_record()
    if retrace_task:
        retrace_task.cancel()
    elif len(path) >= 2:
        state["retracing"] = True
        retrace_task = asyncio.create_task(_retrace())


async def action(name):
    print(f"[action] {name} paired={state['paired']} rec={rec is not None} path={len(path)} retracing={bool(retrace_task)}", flush=True)
    if name == "speed":
        state["level"] = state["level"] % 4 + 1
    elif name == "stop":
        if retrace_task: retrace_task.cancel()
        await apply(STOP)
    elif name == "record":
        toggle_record()
    elif name == "retrace":
        toggle_retrace()
    elif name in ("f1", "f2", "f3"):
        state["funcs"] ^= 1 << int(name[1:]) - 1
        await apply(cur, force=True)
    await push()


# ---------------------------------------------------------------- gamepad
async def on_button(n, pressed):
    global learn, last_button
    if not pressed:
        return
    last_button = n
    if learn:
        cfg["buttons"][learn] = n
        CFG_FILE.write_text(json.dumps(cfg, indent=2))
        learn = None
        await push()
        return
    for name, b in cfg["buttons"].items():
        if b == n:
            await action(name)


async def on_axes():
    global gp_active
    dz = cfg["deadzone"]
    f = lambda v: 0.0 if abs(v) < dz else v
    thr = f(gp.axes.get(cfg["throttle_axis"], 0.0)) * (-1 if cfg["invert_throttle"] else 1)
    st = f(gp.axes.get(cfg["steer_axis"], 0.0))
    trig = max([(gp.axes.get(a, -1.0) + 1) / 2 for a in cfg["trigger_axes"]] + [0.0])
    trig = 0.0 if trig < 0.05 else trig
    active = bool(thr or st)
    if active or gp_active:          # only take over while a stick is moved
        gp_active = active
        maxs = state["level"] * 25
        amount = trig if trig else abs(thr)          # triggers set speed; else stick depth
        await apply({"forward": (thr > 0) - (thr < 0), "turn": (st < 0) - (st > 0),
                     "speed": max(1, round(amount * maxs)) if thr else 0,
                     "steer": max(10, round(abs(st) * 100)) if st else 0}, "gamepad")


gp = Gamepad(on_button=on_button, on_change=on_axes)


# ---------------------------------------------------------------- web
def status():
    return {"type": "status", **state, "speed_max": state["level"] * 25, "cmd": cur,
            "gamepad": {"connected": gp.connected, "name": gp.name,
                        "axes": {k: round(v, 2) for k, v in sorted(gp.axes.items())},
                        "pressed": [k for k, v in sorted(gp.buttons.items()) if v],
                        "map": {"throttle": cfg["throttle_axis"], "steer": cfg["steer_axis"], "triggers": cfg["trigger_axes"]},
                        "last_button": last_button, "learn": learn, "binds": cfg["buttons"]}}


async def push():
    msg = json.dumps(status())
    for ws in list(clients):
        try: await ws.send_str(msg)
        except Exception: clients.discard(ws)


async def ticker():                  # live gamepad view in the page
    while True:
        await asyncio.sleep(0.1)
        if clients: await push()


async def do_pair():
    if state["busy"]: return
    state["busy"] = True; await push()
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
        await push(); state.pop("error", None)


async def ws_handler(req):
    global learn
    ws = web.WebSocketResponse(heartbeat=10); await ws.prepare(req)
    clients.add(ws); await push()
    try:
        async for m in ws:
            if m.type != web.WSMsgType.TEXT: continue
            try: d = json.loads(m.data)
            except ValueError: continue
            t = d.get("type")
            if t == "pair": asyncio.create_task(do_pair())
            elif t == "drive" and not gp_active:
                await apply({**d, "speed": round(d.get("speed", 0) * state["level"] * 25 / 100)})
            elif t == "action": await action(d["name"])
            elif t == "learn": learn = d["name"]; await push()
            elif t == "level": state["level"] = max(1, min(4, int(d["level"]))); await push()
    finally:
        clients.discard(ws)
        if not clients and state["paired"] and not gp.connected:
            await apply(STOP)   # safety: page closed and no gamepad
    return ws


async def index(req): return web.FileResponse(ROOT / "web" / "index.html")


async def on_start(app):
    await car.open()
    app["tasks"] = [asyncio.create_task(gp.run()), asyncio.create_task(ticker())]


async def on_stop(app):
    for t in app["tasks"]: t.cancel()
    try: await car.stop(); await asyncio.sleep(0.3); await car.stop_broadcast()
    except Exception: pass


app = web.Application()
app.router.add_get("/", index)
app.router.add_get("/ws", ws_handler)
app.router.add_static("/static/", ROOT / "web")
app.on_startup.append(on_start); app.on_cleanup.append(on_stop)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8765)
