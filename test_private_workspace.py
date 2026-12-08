import io
import re
import sqlite3
import unittest
from pathlib import Path


from PIL import Image
import test_social
from social import SCHEMA
from app import create_app


class PrivateWorkspace(test_social.SocialFlow):
    def test_create_publish_interact_and_moderate(self):
        self.skipTest("Public suite already covers this.")

    def test_owner_admin_and_public_boundaries(self):
        owner=self.register("steve",owner=True)
        normal=self.register("regular")
        admin=self.register("cohost")
        self.assertEqual(self.post(owner,"/admin",{"username":"cohost","role":"admin"}).status_code,303)
        self.assertEqual(self.get(self.guest,"/workbench").status_code,404)
        self.assertEqual(self.get(normal,"/workbench/new").status_code,404)
        self.assertEqual(self.post(normal,"/workbench/new",{},from_path="/upload").status_code,404)
        self.assertIn("New private project",self.get(owner,"/workbench").text)
        self.assertIn("New private project",self.get(admin,"/workbench").text)
        img=io.BytesIO()
        Image.new("RGB",(12,12),"green").save(img,"PNG")
        img.seek(0)
        title="Private RC limit jig"
        new=self.post(admin,"/workbench/new",{"title":title,"description":"PRIVATE-TEXT","category":"RC & Scale",
                       "license":"Personal use only","public":"yes","models":(io.BytesIO(b"test-model"),"concept.stl"),
                       "photos":(img,"concept.png")})
        self.assertEqual(new.status_code,303,new.text)
        page = new.location
        details = self.get(owner,page)
        self.assertEqual(details.status_code,200)
        self.assertIn(title,details.text)
        self.assertIn("no-store",details.headers["Cache-Control"])
        self.assertIn("Cookie",details.headers["Vary"])
        self.assertIn(title,self.get(owner,"/workbench").text)
        file, photo = [re.search(r'href="(/file/[^"]+/'+marker+r'[^"]+)"',details.text).group(1)
                       for marker in ("model-", "photo-")]
        for client in (self.guest,normal,owner,admin):
            for listing in ("/","/?q=Private", "/?maker=cohost", "/makers/cohost"):
                r=self.get(client,listing)
                self.assertNotIn(title,r.text)
                self.assertNotIn("PRIVATE-TEXT",r.text)
        comment=self.post(owner,page+"/comments",{"body":"internal review"},from_path=page)
        self.assertEqual(comment.status_code,303)
        comment_link=re.search(r'action="([^"]+/comments/[a-f0-9]+/remove)"',self.get(admin,page).text).group(1)
        for url in (page,file,photo):
            for client in (self.guest,normal):
                response=self.get(client,url)
                self.assertEqual(response.status_code,404,url)
                self.assertIn("no-store",response.headers["Cache-Control"])
            self.assertEqual(self.get(owner,url).status_code,200)
            self.assertIn("no-store",self.get(owner,url).headers["Cache-Control"])
        self.assertEqual(self.get(owner,file).data,b"test-model")
        # Even knowing a POST path does not grant access.
        for path in (page+"/comments",page+"/hide",comment_link):
            self.assertEqual(self.post(normal,path,{"body":"unwanted"},from_path="/upload").status_code,404)
        # Demotion applies to a session that's still logged in, including its own upload.
        self.assertEqual(self.post(owner,"/admin",{"username":"cohost","role":"member"}).status_code,303)
        for url in ("/workbench","/workbench/new",page,file,photo):
            self.assertEqual(self.get(admin,url).status_code,404,url)
        self.assertIn("internal review",self.get(owner,page).text)
        self.assertEqual(self.post(owner,page+"/hide",from_path=page).location,"/workbench")
        self.assertEqual(self.get(owner,file).status_code,404)

    def test_migrates_existing_public_rows(self):
        if not self.location.startswith("sqlite:"):
            self.skipTest("Uses a separate old SQLite schema.")
        path=Path(self.dir.name)/"old.db"
        db=sqlite3.connect(path)
        db.executescript(SCHEMA.replace(",\n  is_private INT NOT NULL DEFAULT 0",""))
        db.execute("INSERT INTO members(username,secret_hash,display_name,role) VALUES('olduser','x','Old user','member')")
        db.execute("INSERT INTO projects(id,username,info,published) VALUES('benchprint-old','olduser',?,?)",(
            '{"title":"Existing public print","maker":"Old user","category":"Other","asset_info":[]}',
            "2026-12-08"))
        db.commit();db.close()
        client=create_app(config={**self.config,"DATABASE_URL":"sqlite:"+str(path)}).test_client()
        self.assertIn("Existing public print",self.get(client,"/").text)
        self.assertEqual(self.get(client,"/workbench").status_code,404)

if __name__ == "__main__":
    unittest.main()
