import hmac
import io
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import quote

import requests
from flask import Flask, g, abort, redirect, render_template, request, session, url_for
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename
import social

APP_NAME = "BenchPrint"
MARKER = "benchprint-project/v1\n"
CATEGORIES = ("RC & Scale", "Tools & Shop", "Home", "Toys & Games", "Other")
LICENSES = ("Personal use only", "CC BY 4.0", "CC BY-SA 4.0", "CC0")
MODELS = {".stl", ".3mf", ".step", ".stp", ".obj", ".f3d", ".scad", ".zip", ".fcstd"}
MIB = 1024 * 1024
FILE_LIMIT = 50 * MIB
PHOTO_LIMIT = 8 * MIB
TOTAL_LIMIT = 70 * MIB
Image.MAX_IMAGE_PIXELS = 40_000_000
TAG_RE = re.compile(r"benchprint-[a-z0-9-]{1,80}")
ASSET_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,105}")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class StoreError(Exception):
    pass


class GitHubStore:
    def __init__(self, repo, token, branch):
        if not REPO_RE.fullmatch(repo):
            raise ValueError("PROJECT_REPO must be owner/repo")
        self.repo, self.token, self.branch = repo, token, branch
        self.base = f"https://api.github.com/repos/{repo}"
        self.headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self.cache, self.deadline, self.lock = None, 0, threading.Lock()

    def call(self, path, method="GET", host=None, **kwargs):
        try:
            response = requests.request(method, (host or self.base) + path,
                                        headers={**self.headers, **kwargs.pop("headers", {})},
                                        timeout=(5, 15), allow_redirects=False, **kwargs)
            if response.status_code == 404 and method == "GET":
                return None
            if response.status_code not in (200, 201, 204):
                raise StoreError("GitHub storage couldn’t complete that request.")
            return None if response.status_code == 204 else response.json()
        except (requests.RequestException, ValueError) as exc:
            raise StoreError("GitHub storage is temporarily unavailable.") from exc

    def project(self, release):
        if not release or release.get("draft"):
            return None
        tag, body = release.get("tag_name", ""), release.get("body") or ""
        if not TAG_RE.fullmatch(tag) or not body.startswith(MARKER):
            return None
        try:
            p = json.loads(body[len(MARKER):])
            if not isinstance(p, dict) or not all(isinstance(p.get(k), str) for k in
                    ("title", "maker", "category", "description", "license", "material", "settings")):
                return None
            if not isinstance(p.get("files"), dict):
                return None
            photos, files = [], []
            for a in release.get("assets", []):
                name = a.get("name", "")
                if not ASSET_RE.fullmatch(name) or a.get("state") != "uploaded":
                    continue
                link = f"https://github.com/{self.repo}/releases/download/{tag}/{quote(name)}"
                if re.fullmatch(r"photo-[1-4]\.jpg", name):
                    photos.append({"url": link, "name": name})
                elif isinstance(p["files"].get(name), str):
                    files.append({"url": link, "name": p["files"][name], "size": a["size"]})
            if not files:
                return None
            return {**p, "id": tag, "photos": sorted(photos, key=lambda a: a["name"]),
                    "files": files, "date": (release.get("published_at") or "")[:10]}
        except (ValueError, KeyError, TypeError):
            return None

    def list(self):
        with self.lock:
            if self.cache is not None and time.monotonic() < self.deadline:
                return self.cache
            rows = []
            for page in range(1, 11):
                result = self.call(f"/releases?per_page=100&page={page}")
                if result is None:
                    raise StoreError("The project library is not accessible right now.")
                rows.extend(project for r in result if (project := self.project(r)))
                if len(result) < 100:
                    break
            self.cache, self.deadline = rows, time.monotonic() + 60
            return rows

    def get(self, tag):
        return self.project(self.call(f"/releases/tags/{tag}"))

    def publish(self, metadata, uploads):
        slug = re.sub(r"[^a-z0-9]+", "-", metadata["title"].lower()).strip("-")[:42] or "project"
        tag = f"benchprint-{slug}-{secrets.token_hex(6)}"
        release = self.call("/releases", "POST", json={
            "tag_name": tag, "target_commitish": self.branch, "name": metadata["title"],
            "draft": True, "make_latest": "false",
            "body": MARKER + json.dumps(metadata, ensure_ascii=False)})
        release_id = release["id"]
        endpoint = f"/repos/{self.repo}/releases/{release_id}/assets"
        try:
            for name, kind, data in uploads:
                self.call(endpoint, "POST", host="https://uploads.github.com",
                          params={"name": name}, data=data, headers={"Content-Type": kind})
        except StoreError:
            # Only discard a draft created by this request; existing projects aren’t touched.
            try:
                self.call(f"/releases/{release_id}", "DELETE")
            except StoreError:
                pass
            raise
        # If the final request times out, leave the draft/release intact rather than
        # risk deleting a project whose publish request actually succeeded.
        self.call(f"/releases/{release_id}", "PATCH", json={"draft": False, "make_latest": "false"})
        with self.lock:
            self.deadline = 0
        return tag


def clean_uploads(files, photos):
    models = [x for x in files if x.filename]
    images = [x for x in photos if x.filename]
    if not 1 <= len(models) <= 8 or len(images) > 4:
        raise ValueError("Add 1–8 project files and up to 4 photos.")
    assets, names = [], {}
    for index, file in enumerate(models, 1):
        name = secure_filename(file.filename)
        stem, dot, ext = name.rpartition(".")
        if not dot or "." + ext.lower() not in MODELS:
            raise ValueError("Use STL, 3MF, STEP, OBJ, F3D, SCAD, FCStd, or ZIP project files.")
        name = f"{stem[:70] or 'model'}.{ext.lower()}"
        data = file.stream.read(FILE_LIMIT + 1)
        if not data or len(data) > FILE_LIMIT:
            raise ValueError(f"{name} is larger than the {FILE_LIMIT // MIB} MB per-file limit." if data
                             else f"{name} is empty. Choose a different file.")
        asset = f"model-{index}-{name}"
        names[asset] = name
        assets.append((asset, "application/octet-stream", data))
    for index, file in enumerate(images, 1):
        assets.append((f"photo-{index}.jpg", "image/jpeg", encode_photo(file)))
    if sum(len(x[2]) for x in assets) > TOTAL_LIMIT:
        raise ValueError(f"That selection exceeds the {TOTAL_LIMIT // MIB} MB limit per project.")
    return names, assets


def encode_photo(file, max_side=1800):
    data = file.stream.read(PHOTO_LIMIT + 1)
    if not data or len(data) > PHOTO_LIMIT:
        raise ValueError("Each photo must be non-empty and 8 MB or smaller.")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as source:
            if source.width * source.height > Image.MAX_IMAGE_PIXELS:
                raise ValueError("Photo resolution is too high. Resize it and try again.")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((max_side, max_side))
            buf = io.BytesIO()
            image.save(buf, "JPEG", quality=85, optimize=True)
            return buf.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Photos must be readable JPG, PNG, or WebP files.") from exc


def create_app(store=None, config=None):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=os.environ.get("SESSION_SECRET") or secrets.token_hex(32),
                      CREATOR_CODE=os.environ.get("CREATOR_CODE", ""),
                      DATABASE_URL=os.environ.get("DATABASE_URL", ""),
                      OWNER_USERNAME=os.environ.get("OWNER_USERNAME","").strip().lower(),
                      OWNER_SETUP_CODE=os.environ.get("OWNER_SETUP_CODE",""),
                      OWNER_PROFILE_PRESET=os.environ.get("OWNER_PROFILE_PRESET",""),
                      MAX_CONTENT_LENGTH=TOTAL_LIMIT + MIB,
                      MAX_FORM_MEMORY_SIZE=128_000, MAX_FORM_PARTS=40, SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_NAME="benchprint")
    app.config.update(config or {})
    location = app.config["DATABASE_URL"]
    db = social.DB(location, StoreError) if location else None
    token = os.environ.get("GITHUB_STORAGE_TOKEN", "")
    repo = os.environ.get("PROJECT_REPO", "")
    store = db or store or (GitHubStore(repo, token, os.environ.get("PROJECT_BRANCH", "main")) if repo else None)
    publish_ready = bool(store and app.config["CREATOR_CODE"] and len(app.config["CREATOR_CODE"]) >= 16
                         and (token or not isinstance(store, GitHubStore)))
    auth_key = hmac.digest(app.secret_key.encode(), app.config["CREATOR_CODE"].encode(), "sha256").hex()
    login_lock, attempts = threading.Lock(), []
    publish_lock = threading.Lock()

    def creator():
        return bool(g.get("member")) if db else publish_ready and session.get("creator") == auth_key

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        return session["csrf"]

    def check_csrf():
        # Reject cross-site POSTs before parsing multipart file bodies.
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        expected = session.get("csrf")
        if not expected or not hmac.compare_digest(request.form.get("csrf", "").encode(), expected.encode()):
            abort(403)

    social.setup(app, db, check_csrf, encode_photo)

    @app.context_processor
    def common():
        return {"creator": creator(), "csrf": csrf, "categories": CATEGORIES, "licenses": LICENSES,
                "upload_limits": {"model":FILE_LIMIT//MIB,"photo":PHOTO_LIMIT//MIB,"total":TOTAL_LIMIT//MIB}}

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' https://github.com "
            "https://*.githubusercontent.com; style-src 'self'; script-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'; object-src 'none'")
        if response.mimetype == "text/html" or request.path.startswith(("/file/", "/workbench")):
            response.headers["Cache-Control"] = "private, no-store"
        if request.path.startswith(("/file/", "/projects/", "/workbench")):
            response.vary.add("Cookie")
        return response

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/")
    def home():
        q = request.args.get("q", "")[:100].strip()
        category = request.args.get("category", "")
        maker_filter = request.args.get("maker", "")[:24]
        page = request.args.get("page", 1, type=int)
        error = False
        try:
            projects = store.list() if store else []
        except StoreError:
            projects, error = [], True
        count = len(projects)
        if maker_filter:
            projects = [p for p in projects if p.get("author") == maker_filter]
        if category in CATEGORIES:
            projects = [p for p in projects if p["category"] == category]
        if q:
            projects = [p for p in projects if all(word in " ".join(
                [p["title"], p["maker"], p["description"], p["category"], p["material"], p.get("author","")]
                + [a["name"] for a in p["files"]]).casefold() for word in q.casefold().split())]
        pages = max(1, (len(projects) + 11) // 12)
        page = min(max(1, page), pages)
        return render_template("index.html", projects=projects[(page - 1) * 12:page * 12], q=q,
                               category=category, count=count, page=page, pages=pages, storage_error=error, maker_filter=maker_filter)

    @app.get("/projects/<tag>")
    def project(tag):
        if not store or not TAG_RE.fullmatch(tag):
            abort(404)
        try:
            item = db.get(tag, allow_private=social.is_staff()) if db else store.get(tag)
        except StoreError:
            abort(503)
        if not item:
            abort(404)
        comments = []
        if db:
            with db.transaction() as sql:
                comments = [dict(c) for c in sql("SELECT c.id,c.username,c.body,c.posted,m.display_name FROM comments c "
                            "JOIN members m ON m.username=c.username WHERE c.project=? AND c.hidden=0 "
                            "ORDER BY c.posted DESC LIMIT 500",(tag,))]
        edit_photos = bool(db and social.can_manage_photos(g.get("member"),item.get("author"),item.get("is_private")))
        return render_template("project.html", p=item, comments=comments, edit_photos=edit_photos,
                               photo_saved=edit_photos and request.args.get("photo") == "saved")

    @app.route("/creator", methods=["GET", "POST"])
    def login():
        if db:
            return redirect(url_for("social.signin"))
        if creator():
            return redirect(url_for("upload"))
        error = None
        if request.method == "POST":
            check_csrf()
            if not publish_ready:
                abort(503)
            now = time.monotonic()
            with login_lock:
                attempts[:] = [when for when in attempts if when > now - 300]
                if len(attempts) >= 25:
                    return render_template("login.html", ready=True, error="Too many attempts. Try again in five minutes."), 429
                if not hmac.compare_digest(request.form.get("code", "").encode(), app.config["CREATOR_CODE"].encode()):
                    attempts.append(now)
                    error = "That creator code didn’t match."
                else:
                    session.clear()
                    session["creator"] = auth_key
                    return redirect(url_for("upload"), code=303)
        return render_template("login.html", ready=publish_ready, error=error), (401 if error else 200)

    @app.post("/sign-out")
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for("home"), code=303)

    @app.route("/upload", methods=["GET", "POST"])
    @app.route("/workbench/new", endpoint="upload_private", methods=["GET", "POST"])
    def upload():
        is_private = request.endpoint == "upload_private"
        if is_private and (not db or not social.is_staff()):
            abort(404)
        if not creator():
            if request.method == "POST":
                abort(403)
            return redirect(url_for("login"))
        if request.method == "GET":
            return render_template("upload.html", form={}, is_private=is_private)
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        if not publish_lock.acquire(blocking=False):
            return render_template("error.html", title="Another project is publishing",
                                   detail="Wait a moment, then try your upload again."), 429
        try:
            check_csrf()
            form = request.form
            fields = {"title": 90, "maker": 50, "description": 3000, "category": 24,
                      "license": 30, "material": 50, "settings": 600}
            p = {k: form.get(k, "").strip() for k in fields}
            if db:
                p["maker"] = g.member["display_name"]
            if any(len(p[k]) > limit for k, limit in fields.items()):
                raise ValueError("One of the project fields is too long.")
            if not p["title"] or not p["maker"] or not p["description"]:
                raise ValueError("Enter a project name, maker name, and description.")
            if p["category"] not in CATEGORIES or p["license"] not in LICENSES:
                raise ValueError("Choose a category and license.")
            if form.get("public") != "yes":
                raise ValueError("Confirm you have permission to share these files with your selected audience.")
            p["files"], assets = clean_uploads(request.files.getlist("models"), request.files.getlist("photos"))
            tag = db.publish(p, assets, private=is_private) if db else store.publish(p, assets)
            return redirect(url_for("project", tag=tag), code=303)
        except ValueError as exc:
            return render_template("upload.html", form=request.form, is_private=is_private, error=str(exc)), 400
        except StoreError:
            return render_template("upload.html", form=request.form, is_private=is_private, error="Storage didn’t confirm the upload. Check the gallery before trying again."), 503
        finally:
            publish_lock.release()

    for code, message in {403: ("Not allowed", "Open the site and sign in before trying again."),
                          404: ("Project not found", "That page isn’t in the library."),
                          413: ("Upload is too large", f"Choose up to {TOTAL_LIMIT // MIB} MB total per project and no more than {FILE_LIMIT // MIB} MB per model file."),
                          429: ("Slow down a bit", "Try again in a few minutes."),
                          503: ("Temporarily unavailable", "Try again in a minute.")}.items():
        def error_handler(_err, code=code, message=message):
            if code == 413 and request.endpoint == "social.project_photos":
                return render_template("error.html", title="Photo is too large",
                                       detail=f"Choose one JPG, PNG or WebP photo no larger than {PHOTO_LIMIT // MIB} MB."),413
            return render_template("error.html", title=message[0], detail=_err.description if code == 429 and _err.description != "This user has exceeded an allotted request count. Try again later." else message[1]), code
        app.register_error_handler(code, error_handler)
    @app.errorhandler(StoreError)
    def storage_failed(_exc):
        return render_template("error.html",title="Storage is temporarily unavailable",
                               detail="Please try again in a minute."),503
    return app


app = create_app()
