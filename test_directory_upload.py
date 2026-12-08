import io
import re
import unittest
from unittest.mock import patch

import test_social
from app import FILE_LIMIT, MIB, TOTAL_LIMIT, StoreError, clean_uploads
from social import DB
from werkzeug.datastructures import FileStorage


class DirectoryUploads(test_social.SocialFlow):
    def test_create_publish_interact_and_moderate(self):
        self.skipTest("The public flow is covered in test_social.")

    def test_owner_directory_and_upload_above_old_cap(self):
        owner=self.register("steve",owner=True)
        member=self.register("ben")
        self.assertEqual(self.get(member,"/admin").status_code,403)
        store=DB(self.location,StoreError)
        with store.transaction() as sql:
            for i in range(26):
                sql("INSERT INTO members(username, secret_hash,display_name,role) VALUES(?,?,?,'member')",
                    (f"sample_{i:02d}", "not-a-real-password-hash", f"Test maker {i}"))
        directory=self.get(owner,"/admin")
        self.assertIn("28",directory.text)
        self.assertIn("Next",directory.text)
        self.assertIn("Make admin: @ben",directory.text)
        self.assertIn("Owner role is locked",directory.text)
        self.assertNotIn("not-a-real-password-hash",directory.text)
        self.assertNotIn("sample_25",directory.text)
        self.assertIn("sample_25",self.get(owner,"/admin?page=2").text)
        self.assertIn("sample_25",self.get(owner,"/admin?q=Test+maker+25").text)
        self.assertIn("No users match",self.get(owner,"/admin?q=%25").text)
        self.assertEqual(self.post(owner,"/admin",{"username":"steve","role":"member"}).status_code,400)
        changed=self.post(owner,"/admin",{"username":"ben","role":"admin"})
        self.assertEqual(changed.status_code,303)
        self.assertIn("Remove admin: @ben",self.get(owner,changed.location).text)
        self.assertIn("@ben</strong> is now an admin.",self.get(owner,changed.location).text)
        self.assertEqual(self.get(member,"/workbench").status_code,200)
        self.assertEqual(self.get(member,"/admin").status_code,403)
        self.assertEqual(self.post(owner,"/admin",{"username":"ben","role":"member"}).status_code,303)
        self.assertEqual(self.get(member,"/workbench").status_code,404)

        self.assertIn("50 MB each, 70 MB total",self.get(member,"/upload").text)
        data=b"test shape " * (24*MIB//11)
        self.assertGreater(len(data),20*MIB)
        resp=self.post(member,"/upload",{"title":"Larger test model","description":"Test only",
                        "category":"Other","license":"Personal use only","public":"yes",
                        "models":(io.BytesIO(data),"larger.stl")})
        self.assertEqual(resp.status_code,303,resp.text)
        result=self.get(self.guest,resp.location)
        download=re.search(r'href="(/file/[^"]+/model-[^"]+)"',result.text).group(1)
        for _ in range(2):
            fetched=self.get(self.guest,download)
            self.assertEqual(fetched.status_code,200)
            try:
                self.assertEqual(fetched.data,data)
            finally:
                fetched.close()

    def test_reports_offending_file_and_combined_limit(self):
        with patch("app.FILE_LIMIT",6), patch("app.TOTAL_LIMIT",10):
            with self.assertRaisesRegex(ValueError,"shape.stl is larger"):
                clean_uploads([FileStorage(io.BytesIO(b"x"*7),filename="shape.stl")],[])
            with self.assertRaisesRegex(ValueError,"per project"):
                clean_uploads([FileStorage(io.BytesIO(b"x"*6),filename=f"model{i}.stl") for i in range(2)],[])
        self.assertEqual((FILE_LIMIT//MIB,TOTAL_LIMIT//MIB),(50,70))

if __name__ == "__main__":
    unittest.main()
