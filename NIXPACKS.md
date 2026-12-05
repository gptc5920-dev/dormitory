# Coolify Nixpacks deployment

Use the Nixpacks build pack, branch `main`, and Base Directory `/` for this
repository. Keep Install, Build, and Start command overrides empty so that
Coolify uses `nixpacks.toml`. Remove old `NIXPACKS_INSTALL_CMD`,
`NIXPACKS_BUILD_CMD`, and `NIXPACKS_START_CMD` overrides if present.
Set Ports Exposes to `8000` and deploy the latest commit.

The configuration installs the MariaDB client headers and pkg-config needed to
compile mysqlclient. These client libraries work with the application's MySQL
server. It installs CPU PyTorch wheels and verifies the native Python imports
during the build. Runtime OpenSSL, database, and OpenCV libraries are explicitly
listed in `nixLibs` so Nix Python can locate them. Installing Apt development
packages alone does not configure Nix's runtime library search path.
`python nixpacks-check.py` checks each dependency independently and reports all
failures, without connecting to the database. Installation also runs `pip check`
to detect incompatible package dependencies.
The startup script verifies and installs the pinned bottle, smoke/fire, and pose
models, runs migrations, collects static files, and starts Gunicorn on
`0.0.0.0:8000`. The first start downloads about 18 MB from the pinned upstream
sources. Configure persistent storage for `/app/models` so subsequent starts
verify the local checkpoints without downloading again. Set
`INSTALL_DETECTION_MODELS=0` if you manage model installation yourself.
See [model provenance, licenses, and detection limitations](monitoring/MODELS.md).

Configure runtime environment variables in Coolify:

- `DJANGO_DEBUG=0`
- `DJANGO_SECRET_KEY`: a unique random secret of at least 50 characters
- `DJANGO_ALLOWED_HOSTS=api.dormitorykc.online`
- `CSRF_TRUSTED_ORIGINS=https://api.dormitorykc.online,https://dormitorykc.online`
- `CORS_ALLOWED_ORIGINS`: the frontend HTTPS origin when hosted separately
- `DB_ENGINE=mysql`
- `MYSQL_HOST`: the database hostname reachable from the deployed application
- `MYSQL_PORT=3306`
- `MYSQL_DATABASE=dormitory`
- `MYSQL_USER` and `MYSQL_PASSWORD`: the deployed database credentials

For the current frontend deployment, set
`CORS_ALLOWED_ORIGINS=https://dormitorykc.online`.
Use the origin only, without `/login` or a trailing slash. This origin is also
in the code defaults; a Coolify environment value replaces those defaults.
Route `https://api.dormitorykc.online` to this backend on port `8000` in Coolify.
The frontend uses HTTPS for API requests; an HTTP API URL would be blocked by
the browser when the frontend is served over HTTPS.
Redeploy the backend after changing it.

For Web Push, generate one VAPID key pair in a private backend terminal with
`python manage.py generate_vapid_keys`. Add the resulting `VAPID_PUBLIC_KEY`
and `VAPID_PRIVATE_KEY` as runtime environment variables, and set
`VAPID_SUBJECT` to a contact URI such as `mailto:admin@example.com`. Treat the
private key as a secret. Keep the same keys across redeployments; changing them
requires devices to enable push again. Each manager must enable push in Settings
on each device. iPhone users must first add the site to the Home Screen and open
the installed web app. Push delivery requires the backend to reach the browser
push services over HTTPS. Recorded anomaly incidents trigger notifications;
unmatched face warnings are not recorded incidents and do not trigger Web Push.
Delivery is best-effort and depends on the push service and device settings.

Use a supported database server, such as MySQL 8.4. The local MariaDB 10.4
instance is too old for the current Django version. Configure persistent
storage for `/app/media` and `/app/models`.
This repository deploys the backend API; the frontend is a separate project.

Tenant face photos and their matching vectors are stored in the database and
returned only through authenticated manager API calls. Back up the database
as sensitive resident data. The bundled OpenCV YuNet and SFace models power
camera match suggestions; a match is never used to assign an incident
automatically. Staff should confirm identity before taking action. Keep the
model files under `face_models/` in the deployed backend image.

Incident snapshots now use database storage and the authenticated
`/api/incidents/<id>/evidence/` endpoint. Deploy the backend migration
`monitoring.0005_incidentevidence` and the matching frontend together.
To preserve existing snapshot files that are still available, run
`python manage.py backfill_incident_evidence` in the backend terminal.
Missing original files cannot be reconstructed; restore them from backup
before running the command. Database backups now include new incident images.

Reference: https://nixpacks.com/docs/configuration/file
