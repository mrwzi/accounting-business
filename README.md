# Accounting

A clean, self-hosted accounting workspace starter. It ships with no customer records, accounts, transaction history, logs, or secrets.

## Screenshots

These screenshots show the app using fictional demo data.

| Overview | Wallets |
| --- | --- |
| ![Accounting overview](screenshots/overview.jpg) | ![Wallet balances](screenshots/wallets.jpg) |

| Add income | Add expense |
| --- | --- |
| ![Add an income entry](screenshots/add-income.jpg) | ![Add an expense entry](screenshots/add-expense.jpg) |

## Start locally (Windows)

The easiest option is to double-click **`Start-Accounting.bat`**. It checks the
computer first. If Python 3.14 is missing, it asks permission before installing
Python through Windows Package Manager. It never installs anything without the
user choosing **Yes**. It then creates a private local environment, installs the
required packages, and starts the app at `http://127.0.0.1:5003`. The browser
opens after the local server is ready. Keep the Accounting window open while
using the app; close it to stop the server.

If automatic installation is unavailable or fails, the launcher opens the
official Python download page and explains what to do next.

This is a local web application, not a static HTML page: the local server is
needed for login security, permissions, exports, and the SQLite database. When
started with `python app.py`, it listens on this computer only.

## Manual start

Requires Python 3.14 because the recovered accounting core is a CPython 3.14 bytecode module.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5003`. The first visit takes you to **Set up your workspace**, where you create the owner account and choose a default currency. Passwords are stored as hashes in a local SQLite database. Fresh downloads create it at `instance/accounting.db`; it, logs, secrets, and virtual environments are excluded from Git.

## Accounts

- `/setup` creates the first owner account and only appears while no accounts exist. The default currency can later be changed from **Settings** without changing existing entries.
- `/login` signs in existing users.
- `/signup` is present but disabled by default. Set `ALLOW_SIGNUPS=1` in a local `.env` only when trusted people should be allowed to join; all users share the same accounting workspace.
- `/account/change-password` lets a signed-in user change their password.

Copy `.env.example` to `.env` only if you need optional settings. Never commit `.env`, `instance/`, database files, or logs.

## Optional local language packages

Language-pack loading remains in the app, but the `languages/` folder is intentionally ignored by Git so personal translations are not uploaded. A fresh download works in English when that folder is absent. To use a private language pack locally, create `languages/` beside `app.py` and place valid language JSON files there.

## Deployment

Use HTTPS in production and set `COOKIE_SECURE=1`. Set `SECRET_KEY` to a long random value in your host's secret manager. Without it, the app creates a local `instance/.secret_key` automatically for convenient development.

### Oracle Always Free (Oracle Linux 9/10, ARM64 or AMD64)

The production workflow builds a Python 3.14 multi-architecture image in GitHub Actions, runs regression tests on both AMD64 and ARM64 runners, then publishes and deploys the tested image after a push to `main`. Pull requests run the tests and build both image architectures but receive no deployment secrets. GitHub Actions, GitHub Container Registry, Podman, and Caddy are free tools; the Oracle instance must remain within Oracle's Always Free quota. Free plans and quotas are not unlimited.

The container uses one Gunicorn worker and two threads, with a 640 MB memory cap. The image is built in GitHub Actions, so the 1 GB server does not compile Python or build containers. The web app listens only on `127.0.0.1:8000`; Caddy provides HTTPS after a DNS name points to the instance. A domain name may cost money; the deployment itself does not supply a domain.

1. Create an Oracle Linux 9 or 10 instance using `aarch64` or `x86_64`. Keep SSH restricted to your own IP and allow TCP ports 80 and 443 in the Oracle network rules and host firewall.
2. After this deployment PR is merged, clone the repository on the instance and run `sudo scripts/oracle-bootstrap.sh`. It installs free runtime tools, creates a random 96-character `SECRET_KEY`, stores settings under `/etc/accounting/` with root-only permissions, and stores databases under `/var/lib/accounting/`. The app image and Git checkout are separate from that data directory.
3. Bootstrap refuses to change `/var/lib/accounting/` if it contains anything. For an existing installation, stop and plan a one-time backed-up data migration first; normal deployments never reset or delete a customer database.
4. Point a DNS A record at the instance. Set `ACCOUNTING_DOMAIN=your-hostname.example` in `/etc/accounting/caddy.env`, install `deployment/Caddyfile.example` as `/etc/caddy/Caddyfile`, then run `sudo systemctl daemon-reload && sudo systemctl enable --now caddy`. Caddy obtains and renews HTTPS certificates automatically.
5. In GitHub, create the `production` environment and add secrets `DEPLOY_HOST`, `DEPLOY_USER` (`accounting-deploy`), `DEPLOY_SSH_KEY` (the private key at `/etc/accounting/github_deploy_ed25519`), and `DEPLOY_KNOWN_HOSTS` (the pinned SSH host-key line read from the server console). Add `DEPLOY_PORT` only if SSH uses a non-default port. The workflow uses its short-lived `GITHUB_TOKEN` to pull the release image; no permanent registry password is stored on the server.
6. The first `main` run creates the GHCR package. Set its visibility to **Public** in the package settings to use GitHub's free public-package tier; the image contains only the public application code and dependencies, never database files or secrets. Until then, the workflow pulls the private image with its short-lived token.
7. Protect `main` with pull-request review and require the two architecture regression checks before merging. A push to `main` then tests, builds, publishes, and deploys automatically.

The deploy script takes a consistent SQLite backup of every registered workspace before changing the app. It tests migrations against copied databases first, checks row counts across all existing tables, and only then applies migrations while the app is stopped. A failed health check rolls back the image and restarts the previous code; it keeps the migrated database and pre-update backup rather than restoring over possible new transactions. Database migrations must remain additive and backward-compatible. Backups are stored root-only under `/var/backups/accounting/` and are not automatically pruned; monitor available disk space and copy backups off the instance for disaster recovery.

Public sign-ups remain disabled by default. CI checks that behavior and verifies that enabled sign-ups receive member access and cannot open another workspace. Do not set `ALLOW_SIGNUPS=1` on a public production app unless the shared-workspace access is intentional.

## Important source note

The original project’s editable core source had been lost before this cleanup. `accounting_core_recovered.pyc` is retained because it contains the existing accounting workflows; the new onboarding and repository setup layer is editable in `app.py`. It is deliberately kept separate so the application remains usable while the core is later reconstructed from source.
