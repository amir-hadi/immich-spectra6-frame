"""One-worker gallery sessions. The ESP32 never needs Home Assistant."""
import base64
import hashlib
import json
import os
import secrets
import time
from urllib.parse import urlencode, urlsplit

import requests
from starlette.responses import RedirectResponse, Response
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

ORIGIN = os.getenv("GALLERY_ORIGIN", "").rstrip("/")
HA = os.getenv("HA_ORIGIN", "").rstrip("/")
if ORIGIN or HA:
    for origin in (ORIGIN, HA):
        url = urlsplit(origin)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path or url.query or url.fragment):
            raise ValueError("Set both GALLERY_ORIGIN and HA_ORIGIN to HTTPS origins, or leave both empty")
SESSION = "__Host-gallery"
VERIFIER = "__Host-verifier"
TTL = 7 * 86400
sessions = {}


def authorized(request):
    return sessions.get(request.cookies.get(SESSION), 0) > time.time()


def digest(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).decode().rstrip("=")


def login(request):
    verifier = secrets.token_urlsafe(48)
    params = urlencode(dict(client_id=ORIGIN + "/", redirect_uri=ORIGIN + "/callback",
                            response_type="code", state=digest("state:" + verifier),
                            code_challenge=digest(verifier), code_challenge_method="S256"))
    response = RedirectResponse(HA + "/auth/authorize?" + params, 303)
    response.set_cookie(VERIFIER, verifier, max_age=600, secure=True, httponly=True, samesite="lax")
    return response


def is_admin(code, verifier):
    token = requests.post(HA + "/auth/token", data=dict(grant_type="authorization_code",
                          client_id=ORIGIN + "/", code=code, code_verifier=verifier),
                          timeout=8, allow_redirects=False)
    token.raise_for_status()
    tokens = token.json()
    try:
        with connect("wss://" + HA.removeprefix("https://") + "/api/websocket",
                     open_timeout=6, close_timeout=2, proxy=None) as ws:
            if json.loads(ws.recv(timeout=5))["type"] != "auth_required":
                return False
            ws.send(json.dumps(dict(type="auth", access_token=tokens["access_token"])))
            if json.loads(ws.recv(timeout=5))["type"] != "auth_ok":
                return False
            ws.send(json.dumps(dict(id=1, type="auth/current_user")))
            return json.loads(ws.recv(timeout=5))["result"]["is_admin"] is True
    finally:
        revoke = requests.post(HA + "/auth/revoke", data={"token": tokens["refresh_token"]},
                               timeout=6, allow_redirects=False)
        revoke.raise_for_status()


def callback(request):
    verifier = request.cookies.get(VERIFIER)
    state = request.query_params.get("state", "")
    code = request.query_params.get("code")
    response = RedirectResponse("/?login=error", 303)
    response.delete_cookie(VERIFIER, secure=True, httponly=True)
    if not (code and verifier and secrets.compare_digest(state.encode(), digest("state:" + verifier).encode())):
        return response
    try:
        if not is_admin(code, verifier):
            return response
    except (OSError, ValueError, KeyError, TypeError, WebSocketException) as exc:
        print("Gallery login failed:", type(exc).__name__, flush=True)
        return response
    for key, expiry in sessions.copy().items():
        if expiry <= time.time():
            sessions.pop(key, None)
    sid = secrets.token_urlsafe()
    sessions[sid] = time.time() + TTL
    response.headers["location"] = "/"
    response.set_cookie(SESSION, sid, max_age=TTL, secure=True, httponly=True, samesite="lax")
    return response


def logout(request):
    sessions.pop(request.cookies.get(SESSION), None)
    response = Response(status_code=204)
    response.delete_cookie(SESSION, secure=True, httponly=True)
    return response
