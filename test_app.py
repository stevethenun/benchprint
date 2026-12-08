import io
import re
import unittest
from unittest.mock import patch

from PIL import Image
from app import GitHubStore, MARKER, StoreError, create_app
from werkzeug.datastructures import MultiDict

CODE = "local-test-access-code-only"
TAG = "benchprint-trx4-toolbox-sample"


class FakeStore:
    def __init__(self):
        self.items = {}
        self.uploads = []
    def list(self):
        return list(self.items.values())
    def get(self, tag):
        return self.items.get(tag)
    def publish(self, data, assets):
        self.uploads.extend(assets)
        self.items[TAG] = {**data, "id": TAG, "date":"2026-12-08",
            "photos":[{"url":"/static/bench.svg"}],
            "files":[{"name":name, "url":"https://github.com/owner/benchprint/releases/download/test/" + asset,
                      "size":64} for asset, name in data["files"].items()]}
        return TAG


class Flow(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.client = create_app(self.store, {"TESTING":True, "CREATOR_CODE":CODE}).test_client()
        self.url = "https://benchprint.test"
    def token(self, route):
        html = self.client.get(route, base_url=self.url).text
        return re.search(r'name="csrf" value="([^"]+)', html).group(1)
    def sign_in(self):
        result = self.client.post("/creator", base_url=self.url,
                                  data={"csrf": self.token("/creator"), "code": CODE})
        self.assertEqual(result.status_code, 303)
        self.assertIn("HttpOnly", result.headers.get("Set-Cookie"))
    def payload(self, filename="box.stl"):
        photo = io.BytesIO()
        Image.new("RGB", (25,20), "green").save(photo, format="PNG")
        photo.seek(0)
        return MultiDict({"csrf":self.token("/upload"), "title":"TRX-4 Toolbox", "maker":"Trail builder",
            "description":"For a 1/10 crawler.", "category":"RC & Scale", "license":"CC BY 4.0",
            "material":"PETG", "settings":"No supports", "public":"yes",
            "models":[(io.BytesIO(b"solid box\nendsolid box"),filename)],"photos":[(photo,"test.png")]})
    def test_round_trip_public_project(self):
        self.assertIn("Room for the first build", self.client.get("/").text)
        self.sign_in()
        result = self.client.post("/upload", data=self.payload(), base_url=self.url)
        self.assertEqual(result.status_code,303)
        self.assertEqual(result.location,"/projects/" + TAG)
        self.assertEqual([f[0] for f in self.store.uploads], ["model-1-box.stl","photo-1.jpg"])
        self.assertEqual(Image.open(io.BytesIO(self.store.uploads[1][2])).format,"JPEG")
        guest = self.client.application.test_client()
        detail = guest.get(result.location)
        self.assertEqual(detail.status_code,200)
        self.assertIn("box.stl",detail.text)
        self.assertIn("No supports", detail.text)
        self.assertIn("github.com/owner/benchprint",detail.text)
        self.assertIn("TRX-4 Toolbox", guest.get("/?q=crawler+petg").text)
        self.assertIn("No matching projects", guest.get("/?q=bracket").text)
    def test_upload_guards(self):
        self.assertEqual(self.client.post("/upload").status_code,403)
        self.sign_in()
        self.assertEqual(self.client.post("/upload",data={"csrf":"wrong"},base_url=self.url).status_code,403)
        self.assertEqual(self.client.post("/upload",data=self.payload(),base_url=self.url,
                        headers={"Sec-Fetch-Site":"cross-site"}).status_code,403)
        self.assertEqual(self.client.post("/upload",data=self.payload("setup.exe"),base_url=self.url).status_code,400)
        self.assertFalse(self.store.items)
    def test_public_consent_and_bad_photo(self):
        self.sign_in()
        form = self.payload()
        del form["public"]
        self.assertEqual(self.client.post("/upload", data=form, base_url=self.url).status_code,400)
        form = self.payload()
        form["photos"] = (io.BytesIO(b"<svg></svg>"), "photo.png")
        self.assertEqual(self.client.post("/upload", data=form, base_url=self.url).status_code,400)
    def test_public_default_and_not_found(self):
        client = create_app(config={"TESTING":True,"CREATOR_CODE":""}).test_client()
        self.assertIn("Uploads aren’t open yet",client.get("/creator").text)
        self.assertEqual(client.get("/projects/not-real").status_code,404)
        self.assertEqual(client.get("/health").json,{"ok":True})


class ReleaseStorage(unittest.TestCase):
    def test_publishes_only_after_assets(self):
        store = GitHubStore("test/benchprint","fake","main")
        with patch.object(store,"call",side_effect=[{"id":44},{"id":45},{"id":44}]) as call:
            self.assertTrue(store.publish({"title":"Toolbox"}, [("test.stl","application/octet-stream",b"test")]).startswith("benchprint-toolbox-"))
            self.assertTrue(call.call_args_list[0].kwargs["json"]["draft"])
            self.assertEqual(call.call_args_list[1].kwargs["host"], "https://uploads.github.com")
            self.assertFalse(call.call_args_list[2].kwargs["json"]["draft"])
        with patch.object(store,"call",side_effect=[{"id":44},StoreError(),None]) as call:
            with self.assertRaises(StoreError):
                store.publish({"title":"Toolbox"}, [("test.stl","application/octet-stream",b"test")])
            self.assertEqual(call.call_args_list[2].args,("/releases/44","DELETE"))

if __name__ == "__main__":
    unittest.main()
