"""Read a Linux joystick (/dev/input/jsN) without extra libraries."""
import asyncio, glob, os, struct

JS_EVENT_BUTTON, JS_EVENT_AXIS, JS_EVENT_INIT = 0x01, 0x02, 0x80


def find_device(prefer=("gamepad", "controller", "joystick", "x-box", "xbox")):
    devs = []
    for path in sorted(glob.glob("/dev/input/js*")):
        try:
            name = open(f"/sys/class/input/{os.path.basename(path)}/device/name").read().strip()
        except OSError:
            name = "?"
        devs.append((path, name))
    devs = [(p, n) for p, n in devs if not any(x in n.lower() for x in ("led", "rgb", "aura"))]
    for want in prefer:                      # in order of preference
        for path, name in devs:
            if want in name.lower():
                return path, name
    return (None, None)


class Gamepad:
    """Keeps .axes (floats -1..1) and .buttons (bools) up to date; calls on_button(n, pressed)."""

    def __init__(self, on_button=None, on_change=None):
        self.axes, self.buttons = {}, {}
        self.name, self.path, self.connected = None, None, False
        self.on_button, self.on_change = on_button, on_change

    async def run(self):
        loop = asyncio.get_running_loop()
        while True:
            self.path, self.name = find_device()
            if not self.path:
                self.connected = False
                await asyncio.sleep(2)
                continue
            try:
                fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                await asyncio.sleep(2)
                continue
            self.connected = True
            q = asyncio.Queue()
            loop.add_reader(fd, lambda: q.put_nowait(None))
            try:
                while True:
                    await q.get()
                    while True:
                        try:
                            data = os.read(fd, 8 * 64)
                        except BlockingIOError:
                            break
                        if not data:
                            raise OSError("closed")
                        for i in range(0, len(data) - 7, 8):
                            _, val, typ, num = struct.unpack_from("IhBB", data, i)
                            init = typ & JS_EVENT_INIT
                            typ &= ~JS_EVENT_INIT
                            if typ == JS_EVENT_AXIS:
                                self.axes[num] = val / 32767.0
                            elif typ == JS_EVENT_BUTTON:
                                self.buttons[num] = bool(val)
                                if not init and self.on_button:
                                    await self.on_button(num, bool(val))
                    if self.on_change:
                        await self.on_change()
            except OSError:
                pass
            finally:
                loop.remove_reader(fd)
                os.close(fd)
                self.connected = False
                self.axes, self.buttons = {}, {}
            await asyncio.sleep(1)
