"""Private account database, public project catalog and download storage."""
import hmac
import io
import json
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

USERNAME = re.compile(r"[a-z0-9][a-z0-9_]{2,23}")
THEMES = ("shop-lime", "blueprint", "hot-end", "lavender", "blue-green")
PRINTERS = {
    "Creality K2": "enclosed", "Creality K2 Combo":"k2-combo", "Creality K2 Plus":"enclosed", "Creality K1 Max":"enclosed",
    "Creality Ender-3":"open", "Bambu Lab P1S":"enclosed", "Bambu Lab X1 Carbon":"enclosed",
    "Bambu Lab A1":"open", "Bambu Lab A1 mini":"open", "Prusa MK4S":"open",
    "Prusa CORE One":"enclosed", "Elegoo Saturn":"resin", "Other":"open"
}
STORAGE_MAX = 400 * 1024 * 1024  # leave space for account data, indexes and backups
PROJECT_LIMIT = 100
TRANSFER_MAX = 1_000_000_000
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(40))
PROFILE_FILTER = "username, display_name, bio, theme, role"

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
  username TEXT PRIMARY KEY, secret_hash TEXT NOT NULL, display_name TEXT NOT NULL,
  bio TEXT NOT NULL DEFAULT '', theme TEXT NOT NULL DEFAULT 'shop-lime',
  role TEXT NOT NULL CHECK (role IN ('member', 'admin', 'owner'))
);
CREATE UNIQUE INDEX IF NOT EXISTS single_owner ON members(role) WHERE role = 'owner';
CREATE TABLE IF NOT EXISTS printers (
  id TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES members(username),
  model TEXT NOT NULL, nickname TEXT NOT NULL, color TEXT NOT NULL, illustration TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES members(username),
  info TEXT NOT NULL, published TEXT NOT NULL, hidden INT NOT NULL DEFAULT 0,
  is_private INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS projects_by_member ON projects(username, published);
CREATE TABLE IF NOT EXISTS assets (
  project TEXT NOT NULL REFERENCES projects(id), name TEXT NOT NULL, kind TEXT NOT NULL,
  length INT NOT NULL, data BYTEA NOT NULL, PRIMARY KEY(project, name)
);
CREATE TABLE IF NOT EXISTS printer_pics (
  printer TEXT PRIMARY KEY REFERENCES printers(id) ON DELETE CASCADE,
  length INT NOT NULL, data BYTEA NOT NULL
);
CREATE TABLE IF NOT EXISTS comments (
  id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
  username TEXT NOT NULL REFERENCES members(username), body TEXT NOT NULL,
  posted TEXT NOT NULL, hidden INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS comments_by_project ON comments(project, posted);
CREATE TABLE IF NOT EXISTS transfer_budget (month TEXT PRIMARY KEY, bytes BIGINT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class CapacityError(ValueError):
    pass


class DB:
    def __init__(self, location, failure_type):
        self.location = location
        self.local = location.startswith("sqlite:")
        self.fail = failure_type
        self.started = False
        self.init_lock = Lock()
        if not self.local:
            if urlsplit(location).scheme not in {"postgres", "postgresql"}:
                raise RuntimeError("DATABASE_URL must be a PostgreSQL connection URL.")
            import psycopg
            from psycopg.rows import dict_row
            self.pg, self.dict_row = psycopg, dict_row

    def connect(self):
        if self.local:
            c = sqlite3.connect(self.location.removeprefix("sqlite:"), timeout=6)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            return c
        return self.pg.connect(self.location, connect_timeout=6, sslmode="require",
                               row_factory=self.dict_row, options="-c statement_timeout=8000")

    def query(self, c, statement, args=()):
        return c.execute(statement if self.local else statement.replace("?", "%s"), args)

    @contextmanager
    def transaction(self, serialize=False):
        c = None
        error = sqlite3.Error if self.local else self.pg.Error
        try:
            c = self.connect()
            if not self.started:
                with self.init_lock:
                    if not self.started:
                        with c:
                            if not self.local:
                                c.execute("SELECT pg_advisory_xact_lock(527507)")
                            for sql in SCHEMA.split(";"):
                                if sql.strip():
                                    c.execute(sql)
                            if self.local:
                                if not any(col["name"] == "is_private" for col in c.execute("PRAGMA table_info(projects)")):
                                    c.execute("ALTER TABLE projects ADD COLUMN is_private INT NOT NULL DEFAULT 0")
                            else:
                                c.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS is_private INT NOT NULL DEFAULT 0")
                        self.started = True
            # psycopg closes connections on leaving 'with c', unlike sqlite.
            if not self.local and c.closed:
                c = self.connect()
            with c:
                if serialize:
                    c.execute("BEGIN IMMEDIATE" if self.local else "SELECT pg_advisory_xact_lock(527508)")
                yield lambda statement, args=(): self.query(c, statement, args)
        except error as exc:
            raise self.fail("The private project database is temporarily unavailable.") from exc
        finally:
            if c is not None:
                c.close()

    def account(self, username, private=False):
        if not USERNAME.fullmatch(username):
            return None
        fields = PROFILE_FILTER + (", secret_hash" if private else "")
        with self.transaction() as sql:
            row = sql(f"SELECT {fields} FROM members WHERE username=?", (username,)).fetchone()
            return dict(row) if row else None

    def capacity(self, sql, additional):
        used = sql("SELECT COALESCE((SELECT SUM(length) FROM assets),0) + "
                   "COALESCE((SELECT SUM(length) FROM printer_pics),0) AS used").fetchone()["used"]
        if used + additional > STORAGE_MAX:
            raise CapacityError("Project storage is full. Contact the site owner.")

    def reserve_transfer(self, sql, size):
        month = now()[:7]
        updated = sql("INSERT INTO transfer_budget(month,bytes) VALUES(?,?) "
                      "ON CONFLICT(month) DO UPDATE SET bytes=transfer_budget.bytes + excluded.bytes "
                      "WHERE transfer_budget.bytes + excluded.bytes <= ?", (month,size,TRANSFER_MAX))
        if updated.rowcount != 1:
            abort(429, description="The project's download budget has been reached for this month.")

    def create_member(self, username, password, owner=False, starter=False):
        hashed = generate_password_hash(password)
        with self.transaction(serialize=True) as sql:
            if owner and sql("SELECT 1 FROM members WHERE role='owner'").fetchone():
                return False
            starter = owner and starter
            changed = sql("INSERT INTO members(username,secret_hash,display_name,role,theme) VALUES(?,?,?,?,?) "
                          "ON CONFLICT DO NOTHING", (username,hashed,"Steve" if starter else username,
                           "owner" if owner else "member","blue-green" if starter else "shop-lime"))
            created = changed.rowcount == 1
            if created and starter:
                sql("INSERT INTO printers(id,username,model,nickname,color,illustration) VALUES(?,?,?,?,?,?)",
                    (secrets.token_hex(10),username,"Creality K2 Combo","","blue-green","k2-combo"))
            return created

    def list(self, member=None, offset=0, limit=None, *, private_only=False):
        with self.transaction() as sql:
            terms, values = "WHERE hidden=0 AND is_private=?", (int(private_only),)
            if member is not None:
                terms += " AND username=?"
                values += (member,)
            paging = " LIMIT ? OFFSET ?" if limit is not None else ""
            if limit is not None:
                values += (limit, offset)
            return [self.record(row) for row in sql("SELECT id,username,info,published,is_private FROM projects "
                    + terms + " ORDER BY published DESC" + paging, values)]

    def get(self, tag, *, allow_private=False):
        with self.transaction() as sql:
            row = sql("SELECT id,username,info,published,is_private FROM projects "
                      "WHERE id=? AND hidden=0 AND (is_private=0 OR ?=1)",(tag,int(allow_private))).fetchone()
            return self.record(row) if row else None

    def record(self, row):
        p = json.loads(row["info"])
        photos, files = [], []
        for a in p.pop("asset_info"):
            local = url_for("social.asset", tag=row["id"], name=a["key"])
            if a["kind"] == "image/jpeg":
                photos.append({"url":local, "name":a["name"], "key":a["key"]})
            else:
                files.append({"url":local, "name":a["name"], "size":a["size"]})
        return {**p,"id":row["id"],"author":row["username"],"date":row["published"][:10],
                "photos":photos,"files":files,"is_private":bool(row["is_private"])}

    def publish(self, metadata, uploads, *, private=False):
        author = g.member
        if not author:
            raise CapacityError("Sign in to publish a project.")
        if private and not is_staff():
            abort(403)
        tag = "benchprint-" + secrets.token_hex(10)
        public_names = metadata["files"]
        info = {k:v for k,v in metadata.items() if k != "files"}
        info["maker"] = author["display_name"]
        info["asset_info"] = [{"key":key,"kind":kind,"name":public_names.get(key,key),"size":len(data)}
                              for key,kind,data in uploads]
        with self.transaction(serialize=True) as sql:
            if not self.local:
                sql("SET LOCAL statement_timeout = '30s'")
            count = sql("SELECT COUNT(*) AS n FROM projects WHERE username=?",(author["username"],)).fetchone()["n"]
            if count >= PROJECT_LIMIT:
                raise CapacityError("This maker account has reached the project limit.")
            self.capacity(sql, sum(len(data) for _,_,data in uploads))
            sql("INSERT INTO projects(id,username,info,published,is_private) VALUES(?,?,?,?,?)",
                (tag,author["username"],json.dumps(info),now(),int(private)))
            for key,kind,data in uploads:
                sql("INSERT INTO assets(project,name,kind,length,data) VALUES(?,?,?,?,?)",
                    (tag,key,kind,len(data),data))
        return tag


    def put_project_photo(self, tag, username, photo, action, expected_cover):
        """Atomically add/replace a photo without touching model files."""
        with self.transaction(serialize=True) as sql:
            item = sql("SELECT username,info,is_private FROM projects WHERE id=? AND hidden=0",(tag,)).fetchone()
            member = sql("SELECT username,role FROM members WHERE username=?",(username,)).fetchone()
            if not item or not can_manage_photos(member,item["username"],item["is_private"]):
                abort(404)
            info = json.loads(item["info"])
            assets = info["asset_info"]
            indices = [idx for idx,a in enumerate(assets) if a["kind"] == "image/jpeg"]
            old = None
            if action == "replace":
                if not indices or not hmac.compare_digest(assets[indices[0]]["key"].encode(),expected_cover.encode()):
                    raise CapacityError("The cover changed. Reload the photo page before replacing it.")
                old = assets[indices[0]]
            elif action == "add":
                if len(indices) >= 4:
                    raise CapacityError("This project already has four photos. Replace the cover instead.")
            else:
                raise ValueError("Choose whether to add a photo or replace the cover.")
            self.capacity(sql, max(0,len(photo)-(old["size"] if old else 0)))
            key = "photo-" + secrets.token_hex(10) + ".jpg"
            manifest_item = {"key":key,"kind":"image/jpeg","name":"Build photo","size":len(photo)}
            sql("INSERT INTO assets(project,name,kind,length,data) VALUES(?,?,?,?,?)",
                (tag,key,"image/jpeg",len(photo),photo))
            if old:
                assets[indices[0]] = manifest_item
                sql("DELETE FROM assets WHERE project=? AND name=?",(tag,old["key"]))
            else:
                assets.append(manifest_item)
            sql("UPDATE projects SET info=? WHERE id=?",(json.dumps(info),tag))


def can_manage_photos(member, author, private):
    if not member:
        return False
    if private and member["role"] not in ("owner","admin"):
        return False
    return member["role"] == "owner" or member["username"] == author


def is_staff():
    member = g.get("member")
    return bool(member and member["role"] in ("owner", "admin"))


def setup(app, db, csrf_check, photo_encoder):
    web = Blueprint("social", __name__)
    limits = defaultdict(deque)
    lock = Lock()
    large_download = BoundedSemaphore(1)

    def rate(group, maximum, identity="all"):
        t = time.monotonic()
        with lock:
            # Bound memory use even if an unauthenticated user sends many distinct names.
            for k,v in list(limits.items()):
                if not v or v[-1] < t - 600:
                    limits.pop(k,None)
            if len(limits) > 7000:
                abort(429)
            q = limits[group,identity]
            while q and q[0] < t - 300:
                q.popleft()
            if len(q) >= maximum:
                abort(429)
            q.append(t)

    @app.before_request
    def load_member():
        g.member = db.account(session.get("member","")) if db and session.get("member") else None

    @app.context_processor
    def social_context():
        return {"member":g.get("member"),"social_ready":bool(db),"staff_access":is_staff(),"themes":THEMES,"printer_models":PRINTERS}

    def require_db():
        if not db:
            abort(503)

    def logged_in():
        require_db()
        if not g.member:
            abort(403)
        return g.member["username"]

    @web.get("/workbench")
    def workbench():
        if not db or not is_staff():
            abort(404)
        return render_template("workbench.html", projects=db.list(private_only=True))

    @web.route("/join", methods=["GET","POST"])
    @web.route("/owner-setup", endpoint="owner_setup", methods=["GET","POST"])
    def join():
        require_db()
        owner = request.path == "/owner-setup"
        owner_name = current_app.config["OWNER_USERNAME"]
        secret = current_app.config["OWNER_SETUP_CODE"]
        with db.transaction() as sql:
            claimed = bool(sql("SELECT 1 FROM members WHERE role='owner'").fetchone())
        if owner and (len(secret) < 24 or not USERNAME.fullmatch(owner_name) or claimed):
            abort(404)
        if not owner and not claimed:
            if request.method == "POST":
                abort(503)
            return render_template("error.html", title="The shop is setting up",
                                   detail="You can join once the owner activates the shop."),503
        starter = owner and current_app.config["OWNER_PROFILE_PRESET"] == "k2-blue-green"
        error = None
        if request.method == "POST":
            csrf_check()
            rate("owner_setup" if owner else "signup", 22)
            username = request.form.get("username","").lower().strip()
            password = request.form.get("password","")
            if owner:
                if not hmac.compare_digest(request.form.get("setup_code","").encode(),secret.encode()):
                    abort(403)
                username = owner_name
            elif username == owner_name:
                error = "That username isn't available."
            if not error:
                if not USERNAME.fullmatch(username):
                    error = "Use 3–24 letters, numbers or underscores. Start with a letter or number."
                elif not 12 <= len(password) <= 128 or password != request.form.get("repeat"):
                    error = "Use 12–128 characters and make sure both passwords match."
                elif not db.create_member(username,password,owner=owner,starter=starter):
                    error = "That username isn't available."
                else:
                    session.clear()
                    session["member"] = username
                    return redirect(url_for("social.profile", username=username),code=303)
        return render_template("join.html", owner=owner, owner_name=owner_name, starter=starter, error=error), 400 if error else 200

    @web.route("/sign-in", methods=["GET","POST"])
    def signin():
        require_db()
        error = None
        if request.method == "POST":
            csrf_check()
            username = request.form.get("username","").lower().strip()
            password = request.form.get("password","")
            rate("global_login",90)
            rate("login",12,username if USERNAME.fullmatch(username) else "invalid")
            record = db.account(username,private=True)
            if len(password) <= 128 and check_password_hash(record["secret_hash"] if record else DUMMY_HASH,password) and record:
                session.clear()
                session["member"] = username
                return redirect(url_for("social.profile",username=username),code=303)
            error = "That username and password didn’t match."
        return render_template("signin.html",error=error),401 if error else 200

    @web.get("/makers/<username>")
    def profile(username):
        require_db()
        maker = db.account(username)
        if not maker:
            abort(404)
        with db.transaction() as sql:
            printers = [dict(r) for r in sql("SELECT p.*, CASE WHEN pp.printer IS NULL THEN 0 ELSE 1 END AS has_photo "
                        "FROM printers p LEFT JOIN printer_pics pp ON p.id=pp.printer WHERE p.username=? ORDER BY p.id",(username,))]
            num = sql("SELECT COUNT(*) AS n FROM projects WHERE username=? AND hidden=0 AND is_private=0",(username,)).fetchone()["n"]
        return render_template("profile.html",maker=maker,printers=printers,
                               projects=db.list(member=username,limit=12),project_count=num)

    @web.route("/profile/edit", methods=["GET","POST"])
    def edit():
        username = logged_in()
        error = None
        if request.method == "POST":
            csrf_check()
            name = request.form.get("display_name","").strip()
            bio = request.form.get("bio","").strip()
            theme = request.form.get("theme","")
            if not 1 <= len(name) <= 50 or len(bio) > 700 or theme not in THEMES:
                error = "Check your display name, bio length, and theme."
            else:
                with db.transaction() as sql:
                    sql("UPDATE members SET display_name=?,bio=?,theme=? WHERE username=?",(name,bio,theme,username))
                return redirect(url_for("social.profile",username=username),code=303)
        return render_template("profile_edit.html",error=error),400 if error else 200

    @web.post("/profile/printers")
    def add_printer():
        username = logged_in()
        csrf_check()
        rate("add_printer",10,username)
        model = request.form.get("model","")
        label = request.form.get("printer_label","").strip() if model == "Other" else model
        nickname = request.form.get("nickname","").strip()
        color = request.form.get("color","")
        if model not in PRINTERS or not 1 <= len(label) <= 64 or len(nickname) > 34 or color not in THEMES:
            return render_template("profile_edit.html",error="Check the printer model, name, and frame color."),400
        key = secrets.token_hex(10)
        try:
            photo = request.files.get("photo")
            data = photo_encoder(photo, max_side=720) if photo and photo.filename else None
            with db.transaction(serialize=True) as sql:
                if sql("SELECT COUNT(*) AS n FROM printers WHERE username=?",(username,)).fetchone()["n"] >= 6:
                    raise CapacityError("A profile can show up to 6 printers.")
                if data:
                    db.capacity(sql,len(data))
                sql("INSERT INTO printers(id,username,model,nickname,color,illustration) VALUES(?,?,?,?,?,?)",
                    (key,username,label,nickname,color,PRINTERS[model]))
                if data:
                    sql("INSERT INTO printer_pics(printer,length,data) VALUES(?,?,?)",(key,len(data),data))
        except ValueError as exc:
            return render_template("profile_edit.html",error=str(exc)),400
        return redirect(url_for("social.profile",username=username),code=303)

    @web.post("/profile/printers/<key>/remove")
    def remove_printer(key):
        username = logged_in()
        csrf_check()
        with db.transaction() as sql:
            sql("DELETE FROM printers WHERE id=? AND username=?",(key,username))
        return redirect(url_for("social.profile",username=username),code=303)

    @web.get("/printer-photo/<key>")
    def printer_photo(key):
        require_db()
        if not re.fullmatch("[a-f0-9]{20}",key):
            abort(404)
        with db.transaction() as sql:
            size = sql("SELECT length FROM printer_pics WHERE printer=?",(key,)).fetchone()
            if not size:
                abort(404)
            db.reserve_transfer(sql,size["length"])
            row = sql("SELECT data FROM printer_pics WHERE printer=?",(key,)).fetchone()
            if not row:
                abort(404)
        return send_file(io.BytesIO(bytes(row["data"])),mimetype="image/jpeg",max_age=300,download_name="printer.jpg")

    @web.get("/file/<tag>/<name>")
    def asset(tag,name):
        require_db()
        if not re.fullmatch(r"benchprint-[a-f0-9]{20}",tag) or len(name) > 106:
            abort(404)
        held = False
        response = None
        try:
            with db.transaction() as sql:
                visibility = (" FROM assets a JOIN projects p ON a.project=p.id "
                              "WHERE p.hidden=0 AND a.project=? AND a.name=? AND (p.is_private=0 OR ?=1)")
                args = (tag,name,int(is_staff()))
                size = sql("SELECT a.length" + visibility,args).fetchone()
                if not size:
                    abort(404)
                if size["length"] > 16 * 1024 * 1024:
                    held = large_download.acquire(blocking=False)
                    if not held:
                        abort(429,description="Another large download is in progress. Please try again in a moment.")
                    if not db.local:
                        sql("SET LOCAL statement_timeout = '30s'")
                db.reserve_transfer(sql,size["length"])
                row = sql("SELECT a.kind,a.data" + visibility,args).fetchone()
                if not row:
                    abort(404)
            inline = row["kind"] == "image/jpeg"
            download_name = name if inline else re.sub(r"^model-[0-9]+-","",name)
            response = send_file(io.BytesIO(bytes(row["data"])),mimetype=row["kind"],
                                 download_name=download_name,as_attachment=not inline,max_age=0)
            if held:
                # Keep just one large payload in flight on the small free instance.
                # Disabling passthrough lets Werkzeug register its close callback.
                response.direct_passthrough = False
                response.call_on_close(large_download.release)
            return response
        finally:
            if held and response is None:
                large_download.release()

    @web.route("/projects/<tag>/photos", methods=["GET","POST"])
    def project_photos(tag):
        if not db or not g.member or not re.fullmatch(r"benchprint-[a-f0-9]{20}",tag):
            abort(404)
        project = db.get(tag,allow_private=is_staff())
        if not project or not can_manage_photos(g.member,project["author"],project["is_private"]):
            abort(404)
        error = None
        status = 200
        if request.method == "POST":
            request.max_content_length = (8 + 1) * 1024 * 1024
            csrf_check()
            username = g.member["username"]
            rate("project_photo",12,username)
            try:
                incoming = request.files.getlist("photo")
                if len(incoming) != 1 or not incoming[0].filename:
                    raise ValueError("Choose one JPG, PNG, or WebP photo.")
                if request.form.get("permission") != "yes":
                    raise ValueError("Confirm you have permission to share this photo with the project’s audience.")
                action = request.form.get("action","")
                cover = request.form.get("cover","")[:64]
                photo = photo_encoder(incoming[0])
                db.put_project_photo(tag,username,photo,action,cover)
                return redirect(url_for("project",tag=tag,photo="saved")+"#project-photos",code=303)
            except ValueError as exc:
                project = db.get(tag,allow_private=is_staff())
                if not project:
                    abort(404)
                error, status = str(exc),400
        return render_template("project_photos.html",p=project,error=error),status

    @web.post("/projects/<tag>/comments")
    def comment(tag):
        username = logged_in()
        csrf_check()
        rate("comments",12,username)
        body = request.form.get("body","").strip()
        if not 1 <= len(body) <= 1200:
            abort(400)
        with db.transaction(serialize=True) as sql:
            if not sql("SELECT id FROM projects WHERE id=? AND hidden=0 AND (is_private=0 OR ?=1)",
                       (tag,int(is_staff()))).fetchone():
                abort(404)
            if sql("SELECT COUNT(*) AS n FROM comments WHERE project=?",(tag,)).fetchone()["n"] >= 500:
                abort(429)
            sql("INSERT INTO comments(id,project,username,body,posted) VALUES(?,?,?,?,?)",
                (secrets.token_hex(10),tag,username,body,now()))
        return redirect(url_for("project",tag=tag)+"#comments",code=303)

    @web.post("/projects/<tag>/comments/<key>/remove")
    def remove_comment(tag,key):
        username=logged_in()
        csrf_check()
        with db.transaction() as sql:
            if not sql("SELECT 1 FROM projects WHERE id=? AND hidden=0 AND (is_private=0 OR ?=1)",
                       (tag,int(is_staff()))).fetchone():
                abort(404)
            if is_staff():
                sql("UPDATE comments SET hidden=1 WHERE project=? AND id=?",(tag,key))
            else:
                sql("UPDATE comments SET hidden=1 WHERE project=? AND id=? AND username=?",(tag,key,username))
        return redirect(url_for("project",tag=tag)+"#comments",code=303)

    @web.post("/projects/<tag>/hide")
    def hide(tag):
        username = logged_in()
        csrf_check()
        with db.transaction() as sql:
            row = sql("SELECT username,is_private FROM projects WHERE id=? AND hidden=0",(tag,)).fetchone()
            if not row or (not is_staff() and (row["is_private"] or row["username"] != username)):
                abort(404)
            sql("UPDATE projects SET hidden=1 WHERE id=?",(tag,))
        return redirect(url_for("social.workbench" if row["is_private"] else "home"),code=303)

    @web.route("/admin", methods=["GET","POST"])
    def admin():
        logged_in()
        if g.member["role"] != "owner":
            abort(403)
        error = None
        search = request.args.get("q",request.args.get("username","")).strip()[:80]
        role_filter = request.args.get("role","")
        if role_filter not in ("owner","admin","member"):
            role_filter = ""
        page = max(1, request.args.get("page",1,type=int))
        changed_username = ""
        changed_role = ""
        if request.method == "POST":
            csrf_check()
            username = request.form.get("username","").strip().lower()
            role = request.form.get("role","")
            if not USERNAME.fullmatch(username) or role not in ("admin","member"):
                error = "Choose an eligible account and a valid role."
            else:
                with db.transaction() as sql:
                    changed = sql("UPDATE members SET role=? WHERE username=? AND role != 'owner'",(role,username))
                    if changed.rowcount != 1:
                        error = "No eligible member with that username was found."
                if not error:
                    # When a filter excludes the new role, show the changed user anyway.
                    focus = search if not role_filter else username
                    return redirect(url_for("social.admin", q=focus, page=page if not role_filter else 1,
                                            saved=username, new_role=role),code=303)
        else:
            changed_username = request.args.get("saved","").strip().lower()
            changed_role = request.args.get("new_role","")
        clauses, args = [], []
        if search:
            literal = search.lower().replace("!","!!").replace("%","!%").replace("_","!_")
            clauses.append("LOWER(username || ' ' || display_name) LIKE ? ESCAPE '!'")
            args.append("%"+literal+"%")
        if role_filter:
            clauses.append("role=?")
            args.append(role_filter)
        where = " WHERE "+" AND ".join(clauses) if clauses else ""
        page_size = 24
        with db.transaction() as sql:
            total = sql("SELECT COUNT(*) AS n FROM members").fetchone()["n"]
            filtered = sql("SELECT COUNT(*) AS n FROM members"+where,args).fetchone()["n"]
            pages = max(1,(filtered+page_size-1)//page_size)
            page = min(page,pages)
            accounts = [dict(r) for r in sql(
                "SELECT username,display_name,role FROM members"+where+
                " ORDER BY CASE role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END, username LIMIT ? OFFSET ?",
                (*args,page_size,(page-1)*page_size))]
            changed_user = None
            if USERNAME.fullmatch(changed_username) and changed_role in ("admin","member"):
                saved = sql("SELECT username,role FROM members WHERE username=? AND role=?",
                            (changed_username,changed_role)).fetchone()
                changed_user = dict(saved) if saved else None
        return render_template("admin.html",accounts=accounts,error=error,total=total,
                               filtered=filtered,search=search,role_filter=role_filter,page=page,pages=pages,
                               changed_user=changed_user),400 if error else 200

    app.register_blueprint(web)
