import io
import os
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from app import create_app

PW = "a-long-test-only-phrase"
OWNER_CODE = "single-use-test-owner-activation-code"
ROOT = "https://benchprint.test"

class SocialFlow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.location = os.environ.get("BENCHPRINT_TEST_DATABASE") or "sqlite:" + self.dir.name + "/social.db"
        self.config = {"TESTING":True,"SECRET_KEY":"test-key","DATABASE_URL":self.location,
                       "OWNER_USERNAME":"steve","OWNER_SETUP_CODE":OWNER_CODE,
                       "OWNER_PROFILE_PRESET":"k2-blue-green"}
        self.app = create_app(config=self.config)
        self.guest = self.app.test_client()

    def get(self, client, path):
        return client.get(path,base_url=ROOT)

    def post(self, client, path, form=None, from_path=None, use_token=True):
        data = dict(form or {})
        if use_token:
            html = self.get(client, from_path or path).text
            data["csrf"] = re.search(r'name="csrf" value="([^"]+)',html).group(1)
        return client.post(path,base_url=ROOT,data=data)

    def register(self, username, owner=False):
        c = self.app.test_client()
        form = {"username":username,"password":PW,"repeat":PW}
        if owner:
            form["setup_code"] = OWNER_CODE
        self.assertEqual(self.post(c,"/owner-setup" if owner else "/join",form).status_code,303)
        return c

    def test_create_publish_interact_and_moderate(self):
        self.assertEqual(self.post(self.guest,"/owner-setup",{"setup_code":"incorrect"}).status_code,403)
        self.assertEqual(self.get(self.guest,"/join").status_code,503)
        owner = self.register("steve",owner=True)
        profile_owner=self.get(self.guest,"/makers/steve").text
        self.assertIn("Creality K2 Combo",profile_owner)
        self.assertIn("theme-blue-green",profile_owner)
        self.assertNotIn("K2 Plus",profile_owner)
        self.assertEqual(self.post(self.guest,"/join",{"username":"steve","password":PW,"repeat":PW}).status_code,400)
        self.assertIn('href="/join"',self.get(self.guest,"/sign-in").text)
        self.assertEqual(self.get(self.guest,"/owner-setup").status_code,404)
        maker = self.register("kelly")
        self.assertNotIn("Creality K2 Combo",self.get(self.guest,"/makers/kelly").text)
        self.assertEqual(self.get(maker,"/admin").status_code,403)
        self.assertEqual(self.post(maker,"/profile/edit",{
            "display_name":"Kelly Bench","bio":"I print RC scale parts.","theme":"blueprint"}).status_code,303)
        self.assertEqual(self.post(maker,"/profile/printers",{
            "model":"Creality K2","nickname":"Shop K2","color":"hot-end"},from_path="/profile/edit").status_code,303)
        picture = io.BytesIO()
        Image.new("RGB",(100,75),"green").save(picture,"PNG")
        payload = picture.getvalue()
        self.assertEqual(self.post(maker,"/profile/printers",{
            "model":"Bambu Lab P1S","color":"lavender","photo":(io.BytesIO(payload),"printer.png")},from_path="/profile/edit").status_code,303)
        profile = self.get(self.guest,"/makers/kelly")
        self.assertIn("theme-blueprint",profile.text)
        self.assertIn("Creality K2",profile.text)
        self.assertIn("printer-enclosed.svg",profile.text)
        pic_path = re.search(r'src="(/printer-photo/[a-z0-9]+)"',profile.text).group(1)
        self.assertEqual(self.get(self.guest,pic_path).mimetype,"image/jpeg")
        self.assertEqual(self.post(self.guest,"/upload",{},use_token=False).status_code,403)
        project = self.post(maker,"/upload",{"title":"TRX-4 Tool Box","category":"RC & Scale","license":"CC BY 4.0",
            "description":"Fits a 1/10 crawler.","material":"PETG","settings":"4 walls","public":"yes",
            "maker":"Spoofed Name","models":(io.BytesIO(b"solid test\nendsolid test"),"track.stl"),
            "photos":(io.BytesIO(payload),"photo.png")})
        self.assertEqual(project.status_code,303,project.text)
        self.assertIn("TRX-4 Tool Box",self.get(self.guest,"/makers/kelly").text)
        self.assertIn("TRX-4 Tool Box",self.get(self.guest,"/?maker=kelly&q=petg").text)
        page = self.get(self.guest,project.location)
        self.assertIn("@kelly",page.text)
        self.assertNotIn("Spoofed Name",page.text)
        download = re.search(r'href="(/file/[^"]+/model-[^"]+)"',page.text).group(1)
        response = self.get(self.guest,download)
        self.assertEqual(response.data,b"solid test\nendsolid test")
        self.assertIn("attachment",response.headers["Content-Disposition"])
        self.assertEqual(self.post(owner,project.location + "/comments",{"body":"<script>Fitment?</script>"},project.location).status_code,303)
        comments = self.get(self.guest,project.location).text
        self.assertIn("&lt;script&gt;Fitment?&lt;/script&gt;",comments)
        delete = re.search(r'action="([^"]+/comments/[a-f0-9]+/remove)"',self.get(owner,project.location).text).group(1)
        self.post(maker,delete,from_path=project.location)
        self.assertIn("Fitment?",self.get(self.guest,project.location).text)
        self.assertEqual(self.post(owner,"/admin",{"username":"kelly","role":"admin"}).status_code,303)
        self.assertEqual(self.get(maker,"/admin").status_code,403)
        self.post(maker,delete,from_path=project.location)
        self.assertNotIn("Fitment?",self.get(self.guest,project.location).text)
        self.post(owner,"/admin",{"username":"kelly","role":"member"})
        self.assertNotIn("/ admin",self.get(self.guest,"/makers/kelly").text.lower())
        self.assertEqual(self.post(maker,project.location + "/hide",from_path=project.location).status_code,303)
        self.assertEqual(self.get(self.guest,download).status_code,404)
        self.assertEqual(self.get(self.guest,project.location).status_code,404)
        restarted = create_app(config=self.config).test_client()
        self.assertIn("Creality K2",self.get(restarted,"/makers/kelly").text)
        self.assertEqual(self.post(restarted,"/sign-in",{"username":"kelly","password":PW}).status_code,303)
        if self.location.startswith("sqlite:"):
            self.assertNotIn(PW.encode(),Path(self.location[7:]).read_bytes())

if __name__ == "__main__":
    unittest.main()
