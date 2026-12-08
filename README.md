# BenchPrint
The maker bench: public builds and printable downloads, username/password accounts, printer garages, color themes, and project discussion. Files, profiles, and comments are public; password hashes and moderation data stay in the private database.

## Activate on Render
The free web service can run read-only without credentials. Accounts and uploads require a persistent private PostgreSQL database. Use a fresh database dedicated to BenchPrint. A free hosted PostgreSQL plan such as [Neon Free](https://neon.com/pricing) is suitable for a small launch. Render's free PostgreSQL instances expire, so don't use them for a lasting community.

In **Render → BenchPrint → Environment**, set:
- `DATABASE_URL`: the PostgreSQL connection string from the database provider. Use a direct, TLS-enabled connection; only the initial schema setup requires table creation privileges. Keep this string in Render, not GitHub or chat.
- `SESSION_SECRET`: a long, random value; keep the existing value if this app is already deployed.
- `OWNER_USERNAME`: the account name reserved for the owner (3–24 letters, numbers, or underscores, beginning with a letter or number).
- `OWNER_PROFILE_PRESET`: optional. Set to `k2-blue-green` to prefill Steve’s blue/green profile and regular Creality K2 Combo at claim time.
- `OWNER_SETUP_CODE`: a temporary, randomly generated passphrase of 24+ characters. Use it once at `/owner-setup` to choose the owner password. The setup URL closes after the account is claimed. Remove the setup code from Render after claiming the account.

Use **Admin** to promote or demote existing accounts. Admins can moderate projects and comments, but cannot grant admin or owner access. At this stage there is no email collection or self-service password reset; save the password in a password manager. Public signup opens after the owner is set up.

The free starter database is capped by the app at 400 MiB of stored attachments and 1 GB of monthly served attachments to help protect usage quotas. The Render workspace shares outbound-bandwidth and compute allowances across apps; the app cap is not an account-wide billing cap. For a large catalog, move binary files to dedicated object storage before lifting those limits. Projects can currently be hidden, not permanently purged via the app.

## Development
```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest -v
flask --app app run
```
The test suite uses a local fixture by default. To test the production PostgreSQL path, point `BENCHPRINT_TEST_DATABASE` to an **empty disposable test database**. Never use a live BenchPrint database with the test suite.

## Private workspace
Signed-in owners and admins have a **Private workspace → New private project** route. Private projects stay out of the public feed, search, and all public profiles. Their pages, photos, models, and discussion require a current owner/admin role, including when someone has a direct URL. Public uploads are unchanged. Private access does not change any upload's license: only add materials you may share with the staff audience.

The owner sees every BenchPrint account under **Admin**, with username/display-name search, role filters and per-account admin controls. Account data does not appear in this directory unless the viewer is the owner. Model uploads allow up to 50 MiB per file and 70 MiB total per project; photos still allow up to 8 MiB each. The upload form checks selected sizes before sending.

Publish a project with model files first; a photo is never required. On the saved project, use **Add project photo** or **Manage photos** to add one photo at a time or replace the cover. Each photo has its own 8 MiB input limit. Changes are limited to the project author (with staff access for private projects) or the site owner, and do not replace model files.
