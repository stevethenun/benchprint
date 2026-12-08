import io
import re
import unittest

from PIL import Image
import test_social


class ProjectPhotos(test_social.SocialFlow):
    def test_create_publish_interact_and_moderate(self):
        self.skipTest("Covered in test_social.")

    @staticmethod
    def image(color):
        b = io.BytesIO()
        Image.new("RGB",(18,12),color).save(b,"PNG")
        b.seek(0)
        return b,"build.png"

    def publish(self, user, title, path="/upload"):
        return self.post(user,path,{"title":title,"description":"Original prototype jig.",
                        "category":"Other","license":"Personal use only","public":"yes",
                        "models":(io.BytesIO(b"test-only model"),"jig.stl")})

    def test_separate_cover_upload_and_visibility(self):
        owner=self.register("steve",owner=True)
        author=self.register("rae")
        other=self.register("bob")
        self.assertNotIn('name="photos"',self.get(author,"/upload").text)
        self.assertIn("Photos aren’t required",self.get(author,"/upload").text)
        saved=self.publish(author,"No photo needed")
        self.assertEqual(saved.status_code,303)
        project=self.get(author,saved.location)
        self.assertIn("Add project photo",project.text)
        self.assertNotIn("build photo 1",project.text)
        file=re.search(r'href="(/file/[^"]+/model-[^"]+)"',project.text).group(1)
        target=saved.location+"/photos"
        for viewer in (self.guest,other):
            self.assertEqual(self.get(viewer,target).status_code,404)
            self.assertEqual(self.post(viewer,target,{},use_token=False).status_code,404)
        self.assertEqual(self.post(author,target,{"photo":self.image("blue"),"action":"add"}).status_code,400)
        added=self.post(author,target,{"photo":self.image("blue"),"action":"add","permission":"yes"})
        self.assertEqual(added.status_code,303,added.text)
        page=self.get(self.guest,saved.location)
        self.assertNotIn("Manage photos",page.text)
        self.assertIn("build photo 1",page.text)
        old=re.search(r'href="(/file/[^"]+/photo-[^"]+)"',page.text).group(1)
        self.assertEqual(self.get(self.guest,old).mimetype,"image/jpeg")
        second=self.post(author,target,{"photo":self.image("green"),"action":"add","permission":"yes"})
        self.assertEqual(second.status_code,303)
        prim=self.get(author,target).text
        cover=re.search(r'name="cover" value="([^"]+)"',prim).group(1)
        replaced=self.post(owner,target,{"photo":self.image("red"),"action":"replace","cover":cover,"permission":"yes"})
        self.assertEqual(replaced.status_code,303,replaced.text)
        self.assertEqual(self.get(self.guest,old).status_code,404)
        stale=self.post(owner,target,{"photo":self.image("red"),"action":"replace","cover":cover,"permission":"yes"})
        self.assertEqual(stale.status_code,400)
        self.assertIn("The cover changed",stale.text)
        page=self.get(self.guest,saved.location)
        self.assertIn("build photo 2",page.text)
        self.assertEqual(self.get(self.guest,file).data,b"test-only model")
        self.assertEqual(self.post(owner,target,{"photo":(io.BytesIO(b"x"*(9*1024*1024+1)),"large.jpg"),
                            "action":"add","permission":"yes"}).status_code,413)
        self.assertEqual(self.post(owner,"/admin",{"username":"rae","role":"admin"}).status_code,303)
        hidden=self.publish(author,"Private photo fixture","/workbench/new")
        self.assertEqual(hidden.status_code,303)
        self.assertEqual(self.post(author,hidden.location+"/photos",{"photo":self.image("green"),
                               "action":"add","permission":"yes"}).status_code,303)
        private=self.get(author,hidden.location)
        pic=re.search(r'href="(/file/[^"]+/photo-[^"]+)"',private.text).group(1)
        self.assertEqual(self.get(self.guest,pic).status_code,404)
        self.assertEqual(self.post(owner,"/admin",{"username":"rae","role":"member"}).status_code,303)
        self.assertEqual(self.get(author,hidden.location+"/photos").status_code,404)
        self.assertEqual(self.get(author,pic).status_code,404)

if __name__=="__main__":
    unittest.main()
