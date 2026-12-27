import json
import os
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from zlib import crc32

from PIL import Image

with patch.dict(os.environ, IMMICH_BASE_URL="https://immich.test", IMMICH_ALBUM_ID="album",
                IMMICH_API_KEY="test", FRAME_TOKEN="x"*32, FRAME_MODE="photo",
                INTERVAL_MINUTES="1440", CHECK_MINUTES="15", GALLERY_ORIGIN="", HA_ORIGIN=""):
    from app import portrait as p


class PortraitTest(unittest.TestCase):
    @patch.object(p, "MODE", "dev")
    @patch.object(p.time, "time", return_value=2000000000)
    @patch.object(p, "portrait", return_value=("new", b"packed"))
    def test_check_touch_and_ota(self, portrait, clock):
        req = SimpleNamespace(headers={"x-frame-key": "x"*32, "x-last-photo": "1999999100"})
        with patch.object(p, "last", None):
            check = p.frame(req)
            self.assertEqual((check.status_code, check.body, check.headers["X-Sleep-Minutes"]), (204, b"", "15"))
            with patch.object(p, "MODE", "photo"):
                self.assertEqual(p.frame(req).headers["X-Sleep-Minutes"], "1425")
            with patch.object(p, "MODE", "ota"):
                self.assertNotIn("X-Sleep-Minutes", p.frame(req).headers)
            req.headers["x-frame-touch"] = "1"
            req.headers["x-last-photo"] = "1999999900"
            self.assertEqual(p.frame(req).status_code, 204)
            portrait.assert_not_called()
            req.headers["x-last-photo"] = "1999999700"
            self.assertEqual(p.frame(req).body, b"packed")
            req.headers["x-frame-touch"] = "0"
            req.headers["x-last-photo"] = "1999913600"
            self.assertEqual(p.frame(req).headers["X-Sleep-Minutes"], "15")
            self.assertEqual(portrait.call_count, 2)
            req.headers["x-last-photo"] = "bad"
            self.assertEqual(p.frame(req).status_code, 400)

    @patch.dict(os.environ, IMMICH_API_KEY="test")
    @patch.object(p, "last", "interrupted")
    @patch.object(p.requests, "Session")
    def test_exclude_displayed_photo_after_interrupted_download(self, session):
        client = session.return_value.__enter__.return_value
        assets = [dict(type="IMAGE", id=i, width=3, height=4) for i in ("shown", "interrupted")]
        client.post.return_value.json.return_value = {"assets": {"items": assets}}
        file = BytesIO()
        Image.new("RGB", (3, 4), "white").save(file, format="PNG")
        client.get.return_value.content = file.getvalue()
        req = SimpleNamespace(headers={"x-frame-key": "x"*32, "x-last-crc32": str(crc32(b"shown"))})
        with patch.object(p, "pack", side_effect=[b"shown", b"other", b"shown"]):
            self.assertEqual(p.frame(req).body, b"other")
            assets.pop()
            self.assertEqual(p.frame(req).body, b"shown")

    def test_controller_halves_and_order(self):
        image = Image.new("RGB", p.SIZE, p.PALETTE_RGB[3])
        image.paste(p.PALETTE_RGB[4], (600, 0, 1200, 1600))
        image.putpixel((0, 0), p.PALETTE_RGB[2])
        self.assertEqual(p.pack(image), b"\x23" + b"\x33"*479999 + b"\x55"*480000)
        with self.assertRaises(ValueError):
            p.pack(image.transpose(Image.Transpose.ROTATE_90))

    @patch.dict(os.environ, IMMICH_API_KEY="test")
    @patch.object(p.requests, "Session")
    def test_album_and_auth(self, session):
        client = session.return_value.__enter__.return_value
        self.assertEqual(p.frame(SimpleNamespace(headers={})).status_code, 401)
        session.assert_not_called()
        req = SimpleNamespace(headers={"x-frame-key": "x"*32})
        with patch.object(p, "MODE", "ota"):
            self.assertEqual(p.frame(req).status_code, 204)
        session.assert_not_called()
        pages = [{"items": [dict(type="IMAGE", id="landscape", width=4, height=3)], "nextPage": "2"},
                 {"items": [dict(type="IMAGE", id=i, width=3, height=4) for i in ("a", "b")]}]
        client.post.return_value.json.side_effect = [{"assets": page} for page in pages]
        file = BytesIO()
        Image.new("RGB", (3, 4), "white").save(file, format="PNG")
        client.get.return_value.content = file.getvalue()
        with patch.object(p, "last", "a"):
            response = p.frame(req)
            self.assertEqual(p.last, "b")
        self.assertEqual(client.post.call_args.kwargs["json"]["albumIds"], ["album"])
        self.assertEqual(client.post.call_args.kwargs["json"]["page"], 2)
        self.assertIn("/assets/b/", client.get.call_args.args[0])
        self.assertEqual(response.headers["X-Sleep-Minutes"], "1440")
        self.assertEqual(len(response.body), 960000)
        self.assertEqual(response.headers["X-Frame-CRC32"], str(crc32(response.body)))


class GalleryTest(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from app import gallery_settings
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(gallery_settings, "FILE", Path(tmp) / "settings.json"))
        self.enterContext(patch.object(p, "MODE", "dev"))
        self.enterContext(patch.object(p.auth, "ORIGIN", "https://frame.test"))
        self.enterContext(patch.object(p, "last", None))
        self.enterContext(patch.dict(os.environ, IMMICH_API_KEY="test"))
        self.enterContext(patch.object(p.time, "time", return_value=2000000000))
        self.req = SimpleNamespace(headers={"x-frame-key": "x"*32, "x-last-photo": "1999999700"},
                                   path_params={}, url=SimpleNamespace(path="/gallery"))

    @patch.object(p, "portrait", return_value=("new", b"packed"))
    def test_estimate_obeys_sleep_and_updates_after_wake(self, portrait):
        now = int(p.time.time())
        self.req.url.path = "/gallery/status"

        def estimate():
            return json.loads(p.gallery_data(self.req, None).body)["next_change"]

        self.assertIsNone(estimate())
        p.update(minutes=30)
        self.req.headers["x-last-photo"] = str(now - 1800)
        self.assertEqual(p.frame(self.req).status_code, 200)
        self.assertEqual(estimate(), now + 1800)
        p.update(minutes=5, check=5)
        self.assertEqual(estimate(), now + 900)
        p.update(minutes=60, selected="next")
        self.assertEqual(estimate(), now + 900)
        p.update(selected=None)
        self.assertEqual(estimate(), now + 3600)
        with patch.object(p.time, "time", return_value=now + 1100):
            self.assertIsNone(estimate())
        self.req.headers["x-last-photo"] = str(now - 3570)
        self.assertEqual(p.frame(self.req).status_code, 204)
        self.assertEqual(estimate(), now + 60)
        portrait.assert_called_once()

    def test_estimate_respects_cooldown(self):
        p.update(selected="next")
        self.req.headers["x-last-photo"] = "1999999900"
        self.assertEqual(p.frame(self.req).status_code, 204)
        self.assertEqual(json.loads(p.gallery_state(p.settings()).body)["next_change"], 2000000180)

    @patch.object(p, "album", return_value=["a", "b"])
    @patch.object(p, "read_photo", return_value=Image.new("RGB", (3, 4), "red"))
    def test_selection_until_device_confirmation(self, read, album):
        self.assertEqual(p.gallery_data(self.req, {"selected": "other"}).status_code, 404)
        self.req.path_params["asset"] = "other"
        self.assertEqual(p.gallery_data(self.req, None).status_code, 404)
        read.assert_not_called()
        self.req.path_params["asset"] = "b"
        preview = p.gallery_data(self.req, None)
        self.assertEqual(Image.open(BytesIO(preview.body)).size, (540, 720))
        self.assertEqual(p.gallery_data(self.req, {"selected": "b"}).status_code, 200)
        for minutes in (-1, 0, 4, 43201, 5.5, True, "30"):
            self.assertEqual(p.gallery_data(self.req, {"minutes": minutes, "check": 15}).status_code, 400)
        self.assertEqual(p.gallery_data(self.req, {"minutes": 30, "check": 10}).status_code, 200)
        self.req.headers["x-last-photo"] = "1999999900"
        self.assertEqual(p.frame(self.req).status_code, 204)
        self.req.headers["x-last-photo"] = "1999999700"
        result = p.frame(self.req)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["x-sleep-minutes"], "10")
        self.assertEqual(p.last, "b")
        self.req.headers["x-last-crc32"] = "42"
        self.assertEqual(p.frame(self.req).status_code, 204)
        self.assertEqual(p.settings()["selected"], "b")
        self.req.headers["x-last-crc32"] = result.headers["x-frame-crc32"]
        self.assertEqual(p.frame(self.req).status_code, 204)
        self.assertIsNone(p.settings()["selected"])
        self.req.headers["x-last-photo"] = "1999998300"
        self.assertEqual(p.frame(self.req).headers["x-sleep-minutes"], "2")
        self.req.headers["x-last-photo"] = "1999998200"
        self.assertEqual(p.frame(self.req).status_code, 200)

    def test_replace_during_download_and_cancel(self):
        p.update(selected="a")
        p.update(selected="b")
        p.update(expected="a", crc="123")
        self.assertEqual(p.settings()["selected"], "b")
        self.assertIsNone(p.settings()["crc"])
        self.assertEqual(p.gallery_data(self.req, {"selected": None}).status_code, 200)
        self.assertIsNone(p.settings()["selected"])

    @patch.object(p.auth, "ORIGIN", "https://frame.test")
    @patch.object(p.auth, "is_admin")
    def test_auth_state_and_cross_site_writes(self, admin):
        import asyncio
        from http.cookies import SimpleCookie
        from urllib.parse import parse_qs, urlsplit
        auth = p.auth
        login = auth.login(self.req)
        verifier = SimpleCookie(login.headers["set-cookie"])[auth.VERIFIER].value
        query = parse_qs(urlsplit(login.headers["location"]).query)
        self.assertEqual(query["code_challenge"], [auth.digest(verifier)])
        self.req.cookies = {auth.VERIFIER: verifier}
        self.req.query_params = {"code": "test", "state": "wrong"}
        self.assertNotEqual(auth.callback(self.req).headers["location"], "/")
        admin.assert_not_called()
        self.req.query_params["state"] = query["state"][0]
        admin.return_value = False
        self.assertNotEqual(auth.callback(self.req).headers["location"], "/")
        self.assertEqual(asyncio.run(p.gallery(self.req)).status_code, 401)
        admin.return_value = True
        result = auth.callback(self.req)
        self.assertEqual(result.headers["location"], "/")
        cookie = SimpleCookie(result.headers.getlist("set-cookie")[-1])[auth.SESSION]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.req.cookies = {auth.SESSION: cookie.value}
        self.req.method = "POST"
        self.req.headers = {"origin": "https://other.test"}
        self.assertEqual(asyncio.run(p.gallery(self.req)).status_code, 403)
        auth.logout(self.req)
        self.assertFalse(auth.authorized(self.req))

    @patch.object(p.auth, "HA", "https://ha.test")
    @patch.object(p.auth, "connect")
    @patch.object(p.auth.requests, "post")
    def test_temporary_token_revoked_also_on_failed_check(self, post, connect):
        post.return_value.json.return_value = {"access_token": "temporary", "refresh_token": "refresh"}
        ws = connect.return_value.__enter__.return_value
        ws.recv.side_effect = ['{"type":"auth_required"}', '{"type":"auth_ok"}',
                               '{"result":{"is_admin":true}}']
        self.assertTrue(p.auth.is_admin("code", "verifier"))
        self.assertEqual(post.call_args_list[0].kwargs["data"]["code_verifier"], "verifier")
        self.assertEqual(post.call_args.args[0], "https://ha.test/auth/revoke")
        self.assertEqual(post.call_args.kwargs["data"], {"token": "refresh"})
        ws.recv.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            p.auth.is_admin("code", "verifier")
        self.assertEqual(post.call_count, 4)
        self.assertEqual(post.call_args.args[0], "https://ha.test/auth/revoke")
