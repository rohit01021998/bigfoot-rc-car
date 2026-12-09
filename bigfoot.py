#!/usr/bin/env python3
"""
Control the "Bigfoot" mini RC car (app: com.DeliMiniChe.carapp) from Linux.

Protocol (reverse engineered from the app's IL2CPP code):
  The car is NOT a GATT device. The phone *broadcasts* non-connectable BLE
  advertisements carrying Manufacturer Specific Data, company ID 0x0000, with
  a 19-byte payload:

    [0]     machine_type      0x04 for this car family
    [1]     code              0x06 = pairing request, 0x07 = drive command
    [2..4]  car id            learned from the car's pairing reply (zeros while pairing)
    [5..7]  app id            any 3 bytes (the app uses 3 chars of the phone id)
    [8..17] 10-byte control frame (zeros while pairing)
              [0] direction bits: b0 forward, b1 backward, b2 / b3 turn (L/R)
              [1] speed (0..100; bit7 = sign in "gravity" mode)
              [2] function bits (lights / extra buttons)
              [3] steering amount (0..100)
              [4] 0  [5] 0
              [6] rolling counter 1..250 (changes when the frame changes)
              [7..9] 0
    [18]    checksum = 0xE9 ^ payload[0] ^ ... ^ payload[16]

  The car answers pairing by advertising manufacturer data whose payload is
    [0]=0x04  [1]=0x0A  [2..4]=car id  [5..7]=our app id ...

Requires: pip install bleak dbus-fast   (uses BlueZ over D-Bus, no root needed)
"""
import asyncio
import sys

from bleak import BleakScanner
from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method, PropertyAccess

MACHINE_TYPE = 0x04
CODE_PAIR = 0x06
CODE_DRIVE = 0x07
CODE_PAIR_REPLY = 0x0A
APP_ID = bytes([0x52, 0x50, 0x59])  # arbitrary 3 bytes ("RPY")

ADV_PATH = "/org/bluez/bigfoot/adv0"


def checksum(p: bytearray) -> int:
    c = 0xE9
    for b in p[:17]:
        c ^= b
    return c


def build_payload(code: int, car_id: bytes, frame: bytes) -> bytes:
    p = bytearray(19)
    p[0] = MACHINE_TYPE
    p[1] = code
    p[2:5] = car_id
    p[5:8] = APP_ID
    p[8:18] = frame
    p[18] = checksum(p)
    return bytes(p)


class _Advert(ServiceInterface):
    def __init__(self, payload: bytes):
        super().__init__("org.bluez.LEAdvertisement1")
        self.payload = payload

    @method()
    def Release(self):
        pass

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "broadcast"

    @dbus_property(access=PropertyAccess.READ)
    def ManufacturerData(self) -> "a{qv}":
        return {0x0000: Variant("ay", self.payload)}

    @dbus_property(access=PropertyAccess.READ)
    def MinInterval(self) -> "u":
        return 20

    @dbus_property(access=PropertyAccess.READ)
    def MaxInterval(self) -> "u":
        return 40


class BigfootCar:
    def __init__(self, adapter="hci0"):
        self.adapter = f"/org/bluez/{adapter}"
        self.bus = None
        self.mgr = None
        self.adv = None
        self.car_id = bytes(3)
        self.counter = 1
        self._last_frame = None

    async def open(self):
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await self.bus.introspect("org.bluez", self.adapter)
        obj = self.bus.get_proxy_object("org.bluez", self.adapter, intro)
        self.mgr = obj.get_interface("org.bluez.LEAdvertisingManager1")

    async def _broadcast(self, payload: bytes):
        if self.adv is not None:
            try:
                await self.mgr.call_unregister_advertisement(ADV_PATH)
            except Exception:
                pass
            self.bus.unexport(ADV_PATH)
        self.adv = _Advert(payload)
        self.bus.export(ADV_PATH, self.adv)
        await self.mgr.call_register_advertisement(ADV_PATH, {})

    async def pair(self, timeout=15.0) -> bytes:
        """Broadcast pairing requests until the car replies with its id."""
        found = asyncio.get_running_loop().create_future()

        def on_adv(dev, ad):
            for cid, data in ad.manufacturer_data.items():
                if (len(data) >= 8 and data[0] == MACHINE_TYPE and data[1] == CODE_PAIR_REPLY
                        and bytes(data[5:8]) == APP_ID and not found.done()):
                    print(f"[pair] reply from {dev.address}: {data.hex(' ')}")
                    found.set_result(bytes(data[2:5]))

        await self._broadcast(build_payload(CODE_PAIR, bytes(3), bytes(10)))
        async with BleakScanner(on_adv):
            try:
                self.car_id = await asyncio.wait_for(found, timeout)
            finally:
                await self.stop_broadcast()
        print(f"[pair] car id = {self.car_id.hex()}")
        return self.car_id

    async def _tx(self):
        # The app bumps the counter every ~200 ms even when nothing changes;
        # the car uses it as a heartbeat and drops the link if it goes stale.
        self.counter = 1 if self.counter >= 250 else self.counter + 1
        frame = bytearray(self._last_frame)
        frame[6] = self.counter
        await self._broadcast(build_payload(CODE_DRIVE, self.car_id, frame))

    async def _heartbeat(self, period):
        while True:
            await asyncio.sleep(period)
            try:
                async with self._lock:
                    await self._tx()
            except Exception as e:
                print("[heartbeat]", e)

    async def send(self, direction=0, speed=0, funcs=0, steer=0):
        frame = bytearray(10)
        frame[0] = direction & 0xFF
        frame[1] = speed & 0xFF
        frame[2] = funcs & 0xFF
        frame[3] = steer & 0xFF
        if not hasattr(self, "_lock"):
            self._lock = asyncio.Lock()
        async with self._lock:
            changed = bytes(frame) != self._last_frame
            self._last_frame = bytes(frame)
            if changed or self.adv is None:
                await self._tx()
        if getattr(self, "_hb", None) is None or self._hb.done():
            self._hb = asyncio.create_task(self._heartbeat(0.2))

    async def stop_broadcast(self):
        hb = getattr(self, "_hb", None)
        if hb: hb.cancel(); self._hb = None
        if self.adv is not None:
            try:
                await self.mgr.call_unregister_advertisement(ADV_PATH)
            except Exception:
                pass
            self.bus.unexport(ADV_PATH)
            self.adv = None

    # convenience ---------------------------------------------------------
    FWD, BACK, TURN_A, TURN_B = 1, 2, 4, 8

    async def drive(self, forward=0, turn=0, speed=100, steer=100, funcs=0):
        """forward: +1/0/-1, turn: +1/0/-1 (which side is left may need flipping)."""
        d = 0
        if forward > 0:
            d |= self.FWD
            funcs |= 0x01   # the app also sets func bit0 when going forward
        if forward < 0: d |= self.BACK
        if turn > 0: d |= self.TURN_A
        if turn < 0: d |= self.TURN_B
        await self.send(d, speed if forward else 0, funcs, steer if turn else 0)

    async def stop(self):
        await self.send(0, 0, 0, 0)


async def demo():
    car = BigfootCar()
    await car.open()
    print("Pairing... (turn the car on now)")
    await car.pair()
    for name, f, t in [("forward", 1, 0), ("stop", 0, 0), ("backward", -1, 0), ("stop", 0, 0),
                       ("turn A", 1, 1), ("turn B", 1, -1), ("stop", 0, 0)]:
        print(name)
        await car.drive(f, t)
        await asyncio.sleep(1.5)
    await car.stop()
    await asyncio.sleep(0.5)
    await car.stop_broadcast()


async def keyboard():
    import termios, tty
    car = BigfootCar()
    await car.open()
    print("Pairing...")
    await car.pair()
    print("w/s = fwd/back, a/d = turn, space = stop, q = quit")
    fd = sys.stdin.fileno(); old = termios.tcgetattr(fd); tty.setcbreak(fd)
    loop = asyncio.get_running_loop()
    try:
        while True:
            k = await loop.run_in_executor(None, sys.stdin.read, 1)
            m = {"w": (1, 0), "s": (-1, 0), "a": (1, 1), "d": (1, -1), " ": (0, 0)}
            if k == "q": break
            if k in m: await car.drive(*m[k])
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        await car.stop(); await asyncio.sleep(0.3); await car.stop_broadcast()


if __name__ == "__main__":
    asyncio.run(keyboard() if "-k" in sys.argv else demo())
