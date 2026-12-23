# LurniqHub

LurniqHub is a maritime-focused Flask learning platform for rural South
African learners (Grades 7 to 12). The MVP provides account access with POPIA
privacy notice and school/parent-guardian consent acknowledgement, a seeded
course catalogue, lesson progress, browser-based helm simulations, classroom
and anonymised external learner rankings, and verified South African maritime
study, bursary and career pathways.

The application uses a local SQLite database in WAL mode and serves compiled
local Tailwind CSS alongside self-hosted vendor assets (Alpine.js, GSAP, Inter
and Material Icons Round), eliminating external CDN requests on constrained 3G
mobile connections.

## Stack

- Flask 3.0 + Gunicorn 21.2
- SQLite through Python's built-in `sqlite3` module (WAL mode, `BEGIN IMMEDIATE` writes)
- Jinja templates with compiled local Tailwind CSS (`src/static/css/app.css`)
- Self-hosted Alpine.js, GSAP, Inter variable WOFF2 and Material Icons Round WOFF2 (`src/static/vendor/`)
- Werkzeug password hashing, session-bound CSRF protection and Flask signed-cookie sessions
- Multi-stage Docker + Caddy automatic HTTPS + online SQLite backup sidecar (`scripts/backup_sqlite.py`)

## Run locally

From the repository root:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python src/app.py
```

Open <http://127.0.0.1:8080>. Pre-compiled CSS and vendor assets are committed
under `src/static/`, so running the Python server works immediately. When
editing templates or `assets/css/input.css`, rebuild frontend assets with:

```bash
npm ci
npm run build
```

## Production container deployment & backups

See [`docs/deployment.md`](docs/deployment.md) for full Docker Compose,
persistent SQLite volume, automated backup (`scripts/backup_sqlite.py`), and
Microsoft Azure (`southafricanorth`) VM + Azure Blob Storage setup instructions:

```bash
cp .env.example .env
# Edit SECRET_KEY, DOMAIN, PRIVACY_CONTACT_EMAIL, and optional AZURE_STORAGE_CONTAINER_SAS_URL
docker compose up -d --build
```

## Configuration

Set environment variables before starting the application:

| Variable                          | Default              | Purpose                                                                       |
| --------------------------------- | -------------------- | ----------------------------------------------------------------------------- |
| `SECRET_KEY`                      | Development-only key | Flask session signing; required in production (`FLASK_ENV=production`)        |
| `FLASK_ENV`                       | Unset                | Set to `production` to enforce `SECRET_KEY`, secure cookies and `ProxyFix`    |
| `DATABASE_PATH`                   | `data/lurniqhub.db`  | SQLite database location (`/data/lurniqhub.db` inside Docker)                 |
| `SESSION_COOKIE_SECURE`           | Enabled in prod      | Set to `1` to mark session cookies `Secure` over HTTPS                        |
| `TRUST_PROXY`                     | Enabled in prod      | Set to `1` to trust `X-Forwarded-*` headers behind Caddy or another proxy     |
| `AUTH_RATE_LIMIT`                 | `15`                 | Max `POST /login` or `POST /register` attempts per IP/minute (`0` disables)   |
| `PRIVACY_CONTACT_EMAIL`           | Unset                | Optional POPIA Information Officer / school coordinator contact on `/privacy` |
| `DOMAIN`                          | `localhost`          | Public hostname for Caddy automatic Let's Encrypt HTTPS in `docker-compose`   |
| `BACKUP_INTERVAL_SECONDS`         | `21600`              | Seconds between automated online SQLite snapshots in `--loop` mode (6 hours)  |
| `BACKUP_RETENTION_DAYS`           | `14`                 | Days to retain local `.db.gz` backups (`0` disables pruning)                  |
| `AZURE_STORAGE_CONTAINER_SAS_URL` | Unset                | Optional `https://` Azure Blob container SAS URL for off-VM backup uploads    |
| `HOST`                            | `127.0.0.1`          | Bind address for `python src/app.py`                                          |
| `PORT`                            | `8080`               | Bind port for `python src/app.py`                                             |
| `FLASK_DEBUG`                     | Disabled             | Set to `1` for the direct development server                                  |

## Main routes

- `/` — redirect to the dashboard or login
- `/privacy` — public POPIA Privacy Notice & Learner Data Policy
- `/register`, `/login`, `POST /logout` — account lifecycle (registration requires school/parent-guardian consent acknowledgement)
- `/dashboard` — learner progress and ranking summary
- `/courses` and `/courses/<slug>` — course catalogue and details
- `/courses/<slug>/module/...` — lessons and completion
- `/courses/<slug>/simulation` — interactive helm simulation
- `/leaderboard` — school cohort rankings (visible to authenticated classmates and educators)
- `/leaderboard/share` — public POPIA-anonymised external rankings (`Navigator #1`, `X-Robots-Tag: noindex, nofollow`)
- `/opportunities` — 14 verified South African maritime education, funding and career pathways with official source links and `DD/MM/YYYY` verification dates
- `/profile`, `POST /profile/delete` — learner profile and POPIA self-service account deletion
- `/health` — public SQLite connectivity check (`200` when connected, `503` on DB error)

## Test and lint

```bash
python test_smoke.py
ruff check . && ruff format --check .
npm run build && npm run lint && npm run format:check
```

## Repository guide

- `src/app.py` — Flask application, routes, database schema/migrations and reward logic
- `src/seed_data.py` — curriculum, simulations, ranks and verified SA maritime opportunities
- `src/templates/` — Jinja templates (`base.html`, `privacy.html`, `leaderboard_share.html`, etc.)
- `assets/css/input.css` & `tailwind.config.js` — Tailwind CSS v3 source compiled to `src/static/css/app.css`
- `scripts/copy-vendor.mjs` — copies self-hosted Alpine.js, GSAP, Inter and Material Icons Round into `src/static/vendor/`
- `scripts/backup_sqlite.py` — WAL-safe online SQLite backup, integrity check, gzip compression and optional Azure Blob upload
- `Dockerfile`, `docker-compose.yml`, `deploy/Caddyfile` — containerised production host stack
- `docs/deployment.md` — Docker Compose and Microsoft Azure (`southafricanorth`) operational guide
- `docs/architecture.md` — implemented architecture and remaining scope
- `AGENTS.md` — contributor and engineering guidelines
