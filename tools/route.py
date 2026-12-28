"""Emit saart_run arguments for the scripted test route (save fixture build/fixtures/m10_save: title ->
Resume World Tour -> Event 1 -> Easy -> Tails -> Tumbler loading -> race) at any window size.

Menu clicks were recorded at 1280x720 and are mapped through the SumoTool UI canvas (1024x768) transform
the game uses at each size (SiffRendererEm::Initialise with the ui_fit override, runtime/overrides.cpp).

usage: python tools/route.py WxH          (prints the argument list)
"""
import sys


def canvas_map(w, h):
    scale = min(h / 768 + 0.1, w / 1024)
    off_x = (w - 1024 * scale) / 2
    off_y = (h - 768 * scale) / 2
    return scale, off_x, off_y


def route(w, h):
    s0, ox0, oy0 = canvas_map(1280, 720)
    s1, ox1, oy1 = canvas_map(w, h)

    def pt(x, y):  # 1280x720 screen -> canvas -> target screen
        cx, cy = (x - ox0) / s0, (y - oy0) / s0
        return f"{round(ox1 + cx * s1)},{round(oy1 + cy * s1)}"

    args = ["--click", f"1500:{w // 2},{h // 2}"]  # title: anywhere
    for frame, x, y in [(2000, 360, 585), (2500, 320, 580), (2900, 320, 580), (3300, 533, 580), (3700, 533, 580),
                        (4200, 640, 513)]:
        args += ["--click", f"{frame}:{pt(x, y)}:10"]
    for f in range(5900, 8000, 150):  # loading screens / race help: gamepad A
        args += ["--vk", f"{f}:Z:6"]
    return args


if __name__ == "__main__":
    w, h = (int(v) for v in sys.argv[1].lower().split("x"))
    print(" ".join(route(w, h)))
