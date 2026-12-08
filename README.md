# BenchPrint
A mobile-friendly public shelf for 3D printing projects. Browse and download without an account; publishing requires a shared creator code. Upload STL, 3MF, STEP, OBJ, F3D, SCAD, FCStd and ZIP files with build photos, category, print notes and a license. Photos are resized and re-encoded before publication. Model files are downloaded as provided; review them in a slicer.

## Deploy free on Render
1. Put this source into its own **public** GitHub repository (default branch main). The project files and photos are intentionally public and will live under that repository's GitHub Releases. Do not use this for private files.
2. [Generate a fine-grained GitHub access token](https://github.com/settings/personal-access-tokens/new) restricted to this one repository, with **Contents: Read and write**. Store it only in Render; never commit it.
3. In [Render](https://dashboard.render.com/), use **New → Blueprint** and select the repo. The Blueprint uses a free Python web service with no disk or paid database. It generates the session secret. Set `PROJECT_REPO` to `your-github-name/your-repo`, `GITHUB_STORAGE_TOKEN` to that token, and `CREATOR_CODE` to a strong shared code (at least 16 characters; ideally generated). Use **New → Web Service** with the build/start settings in render.yaml if you prefer manual setup.
4. Open the Render URL. **Upload** signs you in with the creator code. Share the app link publicly and the creator code only with people you want to publish. GitHub's release page is also public; deleting a release there removes the project after the app's short cache period.

Render's free service can take a minute to wake up. Free quotas are shared within a Render workspace. Releases keep the project files out of the app's ephemeral filesystem and downloads are served by GitHub. Individual models: 20 MB each; photo inputs: 8 MB each; total: 40 MB per project; up to eight models and four photos.

## Run locally
```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest -v
flask --app app run
```
With no credentials configured, the gallery runs in read-only mode. The tests exercise the complete upload flow with fake storage and make no external writes. Use HTTPS for real creator sessions. If configuring a non-Blueprint deployment set a stable random SESSION_SECRET.
