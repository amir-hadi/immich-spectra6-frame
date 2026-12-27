"""One private frame, one Immich album, two consecutive panel buffers."""
from contextlib import contextmanager
import os
from pathlib import Path
import random
import secrets
import time
from io import BytesIO
from zlib import crc32

import requests
from PIL import Image, ImageDraw, ImageOps
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from . import gallery_auth as auth
from .gallery_settings import settings, update
from .palette import PALETTE_RGB, RGB_TO_EPD

SIZE = (1200, 1600)
BASE = os.environ["IMMICH_BASE_URL"].rstrip("/") + "/api"
ALBUM = os.environ["IMMICH_ALBUM_ID"]
TOKEN = os.environ["FRAME_TOKEN"].encode()
MODE = os.getenv("FRAME_MODE", "photo")
if not BASE.startswith("https://") or not ALBUM or len(TOKEN) < 32 or not os.environ["IMMICH_API_KEY"]:
    raise ValueError("Invalid frame configuration")
if MODE not in {"photo", "dev", "ota", "calibrate"}:
    raise ValueError("Invalid FRAME_MODE")
last = None


def pack(image):
    if image.width >= image.height:
        raise ValueError("Portrait required")
    image = ImageOps.fit(image.convert("RGB"), SIZE, Image.Resampling.LANCZOS)
    palette = Image.new("P", (1, 1))
    palette.putpalette(bytes(channel for color in PALETTE_RGB for channel in color))
    indices = image.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)
    codes = bytes(RGB_TO_EPD[c] for c in PALETTE_RGB)
    raw = b"".join(indices.crop((x, 0, x + 600, 1600)).tobytes() for x in (0, 600))
    return bytes(codes[a] << 4 | codes[b] for a, b in zip(raw[::2], raw[1::2]))


def calibration():
    image = Image.new("RGB", SIZE, PALETTE_RGB[1])
    pen = ImageDraw.Draw(image)
    pen.polygon([(600, 45), (1070, 530), (750, 530), (750, 950),
                 (450, 950), (450, 530), (130, 530)], fill=PALETTE_RGB[0])
    for i, color in enumerate(PALETTE_RGB):
        pen.rectangle((i*200, 1100, i*200+199, 1599), fill=color)
    return image


@contextmanager
def immich():
    with requests.Session() as client:
        client.headers["x-api-key"] = os.environ["IMMICH_API_KEY"]
        yield client


def album(client):
    page, ids = 1, []
    while page:
        result = client.post(BASE + "/search/metadata", timeout=7, allow_redirects=False,
                             json={"albumIds": [ALBUM], "type": "IMAGE", "size": 250,
                                   "page": int(page), "withExif": True})
        result.raise_for_status()
        assets = result.json()["assets"]
        ids.extend(a["id"] for a in assets["items"]
                   if a["type"] == "IMAGE" and 0 < (a.get("width") or 0) < (a.get("height") or 0))
        page = assets.get("nextPage")
    return ids


def read_photo(client, asset):
    preview = client.get(f"{BASE}/assets/{asset}/thumbnail?size=preview",
                         timeout=7, allow_redirects=False)
    if preview.status_code == 404:
        return None
    preview.raise_for_status()
    with Image.open(BytesIO(preview.content)) as original:
        image = ImageOps.exif_transpose(original)
        if image.height > image.width:
            return image


def portrait(displayed_crc=None, selected=None):
    with immich() as client:
        ids = album(client)
        random.shuffle(ids)
        ids.sort(key=lambda i: (i != selected, i == last))
        repeat = None
        for asset in ids:
            image = read_photo(client, asset)
            if image is not None:
                data = pack(image)
                if selected == asset or str(crc32(data)) != displayed_crc:
                    return asset, data
                repeat = asset, data
        if repeat:  # A single-photo album still needs its daily refresh.
            return repeat
    raise ValueError("No portrait available")


UNAVAILABLE = (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError)


def interval(state):
    # A newly queued photo is eligible after the panel cooldown.
    return 4 if state["selected"] and not state["crc"] else state["minutes"]


def remember_timer(anchor, now, sleep):
    if not auth.ORIGIN:
        return
    try:
        update(anchor=anchor, wake=now + sleep * 60)
    except UNAVAILABLE as exc:
        print("Timer estimate unavailable:", type(exc).__name__, flush=True)


def gallery_state(state, **extra):
    wake = state.get("wake")
    change = None
    if MODE in {"dev", "photo"} and wake and wake + 180 >= time.time():
        # A settings change cannot shorten the sleep already programmed into the ESP.
        due = state["anchor"] + interval(state) * 60
        change = wake + max(0, (due - wake + 59) // 60) * 60
    return JSONResponse(dict(**state, next_change=change, **extra))


def frame(request):
    global last
    if not secrets.compare_digest(request.headers.get("x-frame-key", "").encode(), TOKEN):
        return Response(status_code=401)
    headers = {"Cache-Control": "private, no-store"}
    if MODE == "ota":
        print("Frame OTA window", flush=True)
        return Response(status_code=204, headers=headers)
    # Older firmware always requests a full photo and treats every 204 as OTA.
    previous = request.headers.get("x-last-photo")
    displayed_crc = request.headers.get("x-last-crc32", "")
    if previous is not None and (not previous.isdecimal() or len(previous) > 10):
        return Response(status_code=400)
    try:
        state = settings()
        if state["selected"] and displayed_crc == state["crc"]:
            state = update(expected=state["selected"], selected=None, crc=None)
    except UNAVAILABLE as exc:
        print("Frame settings unavailable:", type(exc).__name__, flush=True)
        return Response(status_code=503, headers=headers)
    selected = state["selected"]
    minutes = sleep = state["minutes"]
    now = int(time.time())
    if previous is not None and MODE in {"dev", "photo"}:
        age = now - int(previous)
        if MODE == "dev":
            sleep = min(state["check"], minutes)
        touched = request.headers.get("x-frame-touch") == "1"
        print(f"Frame check mode={MODE} touch={int(touched)} age_s={age}", flush=True)
        # After delivery, wait for the next regular change or touch before retrying.
        due = interval(state)
        if 0 <= age < due * 60 and not (touched and age >= 240):
            sleep = min(sleep, due - age // 60)
            headers["X-Sleep-Minutes"] = str(sleep)
            remember_timer(int(previous), now, sleep)
            print("Frame skipped", "cooldown" if touched else "not due", flush=True)
            return Response(status_code=204, headers=headers)
    try:
        if MODE == "calibrate":
            data = pack(calibration())
        else:
            last, data = portrait(displayed_crc, selected)
            if selected:
                if last == selected:
                    update(expected=selected, crc=str(crc32(data)))
                else:  # Photo was removed from the album.
                    update(expected=selected, selected=None, crc=None)
    except UNAVAILABLE as exc:
        print("Frame unavailable:", type(exc).__name__, flush=True)
        return Response(status_code=503, headers=headers)
    headers.update({"X-Sleep-Minutes": str(sleep), "X-Frame-CRC32": str(crc32(data))})
    if previous is not None and MODE in {"dev", "photo"}:
        remember_timer(now, now, sleep)
    changed = int(displayed_crc != headers["X-Frame-CRC32"]) if displayed_crc.isdecimal() else "unknown"
    print(f"Frame prepared bytes={len(data)} changed={changed}", flush=True)
    return Response(data, headers=headers, media_type="application/octet-stream")


def gallery_data(request, changes):
    if changes is not None:
        if not isinstance(changes, dict):
            return Response(status_code=400)
        if changes.keys() == {"minutes", "check"}:
            if not all(type(v) is int and 5 <= v <= 43200 for v in changes.values()):
                return Response(status_code=400)
            return gallery_state(update(**changes))
        if changes.keys() != {"selected"}:
            return Response(status_code=400)
        asset = changes["selected"]
        if asset is not None:
            with immich() as client:
                if asset not in album(client) or read_photo(client, asset) is None:
                    return Response(status_code=404)
        return gallery_state(update(selected=asset, crc=None))

    if request.url.path == "/gallery/status":
        return gallery_state(settings())
    with immich() as client:
        ids = album(client)
        asset = request.path_params.get("asset")
        if asset is None:
            return gallery_state(settings(), ids=ids, mode=MODE)
        if asset not in ids or (image := read_photo(client, asset)) is None:
            return Response(status_code=404)
        buf = BytesIO()
        ImageOps.fit(image.convert("RGB"), (540, 720), Image.Resampling.LANCZOS).save(
            buf, "JPEG", quality=86)
        return Response(buf.getvalue(), media_type="image/jpeg")


async def gallery(request):
    if not auth.authorized(request):
        return Response(status_code=401)
    changes = None
    if request.method == "POST":
        if request.headers.get("origin") != auth.ORIGIN:
            return Response(status_code=403)
        if request.url.path == "/logout":
            return auth.logout(request)
        if request.headers.get("content-type") != "application/json":
            return Response(status_code=415)
        try:
            changes = await request.json()
        except ValueError:
            return Response(status_code=400)
        if changes is None:
            return Response(status_code=400)
    try:
        return await run_in_threadpool(gallery_data, request, changes)
    except UNAVAILABLE as exc:
        print("Gallery unavailable:", type(exc).__name__, flush=True)
        return Response(status_code=503)


def page(request):
    if request.url.path == "/gallery.js":
        return Response(Path(__file__).with_name("gallery.js").read_bytes(), media_type="text/javascript")
    return Response(Path(__file__).with_name("gallery.html").read_bytes(), media_type="text/html")


async def privacy(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
    return response


routes = [Route("/v1/frame", frame, methods=["GET"])]
if auth.ORIGIN:
    ui = Starlette(routes=[
        Route("/", page), Route("/gallery.js", page), Route("/login", auth.login),
        Route("/callback", auth.callback), Route("/logout", gallery, methods=["POST"]),
        Route("/gallery", gallery, methods=["GET", "POST"]), Route("/gallery/status", gallery),
        Route("/photos/{asset}", gallery),
    ])
    ui.add_middleware(BaseHTTPMiddleware, dispatch=privacy)
    routes.append(Mount("/", app=ui))
app = Starlette(routes=routes)
