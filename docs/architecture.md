# Architecture

This describes the behaviour implemented in the current tree; the other
project documents include future MVP goals.

## Layout and runtime

- `src/app.py`: single Flask application, routes, authentication, CSRF/rate-limiting, SQLite WAL helpers, idempotent consent-column migration, cache-busted `asset_url()` helper and reward logic.
- `src/seed_data.py`: five course documents with nested modules, lessons, quizzes and simulation configuration; eight ranks, reward constants, 14 verified South African maritime opportunity entries (`url`, `source`, `verified` in `DD/MM/YYYY`) and pure helpers.
- `src/templates/`: `base.html` plus `login.html`, `register.html`, `privacy.html`, `dashboard.html`, `courses.html`, `course_detail.html`, `lesson.html`, `simulation.html`, `leaderboard.html`, `leaderboard_share.html`, `profile.html` and `opportunities.html`.
- `assets/css/input.css`, `tailwind.config.js` and `scripts/copy-vendor.mjs`: build-time Tailwind CSS v3 input and vendor asset pipeline outputting `src/static/css/app.css` and `src/static/vendor/` (`js/alpine.min.js`, `js/gsap.min.js`, `fonts/inter-latin*.woff2`, `fonts/material-icons-round.woff2`).
- `src/static/js/`: `main.js` (counters/progress/animations) and `simulator.js` (Canvas helm simulation).
- `Dockerfile`, `docker-compose.yml`, `deploy/Caddyfile` and `scripts/backup_sqlite.py`: multi-stage non-root Gunicorn container (`python:3.11-slim` after `node:22-slim` asset build), persistent `/data` SQLite volume, Caddy automatic HTTPS + `zstd`/`gzip` reverse proxy, and online SQLite backup sidecar with optional Azure Blob SAS upload.
- Root & docs: `test_smoke.py`, `requirements.txt`, `requirements-dev.txt`, `pyproject.toml`, `package.json`, `eslint.config.mjs`, `.prettierrc`, `.prettierignore`, `.dockerignore`, `runtime.txt`, `Procfile`, `.env.example`, `AGENTS.md`, `README.md`, `docs/deployment.md` and `docs/archive/`.

Flask 3.0.0 renders Jinja templates; Werkzeug hashes passwords and Flask signs cookie sessions (`HttpOnly`, `SameSite=Lax`, and `Secure` + `ProxyFix` + 7-day static `Cache-Control` max-age in production). SQLite uses WAL mode with `synchronous=NORMAL`, `busy_timeout=10000`, and `BEGIN IMMEDIATE` write transactions. Zero external CDN requests are made at runtime: all CSS, fonts, icons, Alpine.js and GSAP files are served locally with content-stat query cache-busting (`?v=...`). Animations respect `prefers-reduced-motion`. No service worker or IndexedDB offline sync is enabled for the MVP.

| Variable                          | Actual behaviour                                                                                              |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `SECRET_KEY`                      | Defaults to `dev-secret-key`; missing/placeholder raises `RuntimeError` when `FLASK_ENV=production`           |
| `FLASK_ENV`                       | `production` enables the `SECRET_KEY` guard, `SESSION_COOKIE_SECURE`, `ProxyFix`, and 7-day static cache max  |
| `DATABASE_PATH`                   | Defaults to repository-root `data/lurniqhub.db` (`/data/lurniqhub.db` in Docker); parent directory is created |
| `SESSION_COOKIE_SECURE`           | Forces `Secure` cookie attribute when set to `1`                                                              |
| `TRUST_PROXY`                     | Enables Werkzeug `ProxyFix` (`X-Forwarded-For/Proto/Host`) when set to `1`                                    |
| `AUTH_RATE_LIMIT`                 | Sliding-window per-IP limit per 60s for `POST /login` and `POST /register` (default `15`, `0` off)            |
| `PRIVACY_CONTACT_EMAIL`           | Optional Information Officer / school coordinator contact rendered on `/privacy`                              |
| `DOMAIN`                          | Public hostname consumed by `deploy/Caddyfile` for automatic TLS                                              |
| `BACKUP_INTERVAL_SECONDS`         | Interval for `scripts/backup_sqlite.py --loop` (default `21600` = 6 hours)                                    |
| `BACKUP_RETENTION_DAYS`           | Days to keep local `.db.gz` snapshots in `BACKUP_DIR` (default `14`)                                          |
| `AZURE_STORAGE_CONTAINER_SAS_URL` | Optional `https://` Azure Blob container SAS URL for off-VM backup uploads                                    |
| `HOST`, `PORT`, `FLASK_DEBUG`     | Direct Python server settings (`127.0.0.1`, `8080`, debug `1`)                                                |

## Routes

GET routes also support Flask's automatic HEAD/OPTIONS. State-changing routes enforce session-bound CSRF tokens (`csrf_token` form field or `X-CSRF-Token` header). Protected HTML routes redirect anonymous users to `/login`; protected JSON endpoints return `HTTP 401`.

| Methods   | Path                                                          | Behaviour / access                                                                  |
| --------- | ------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| GET       | `/`                                                           | Redirect to dashboard or login                                                      |
| GET       | `/privacy`                                                    | Public POPIA Privacy Notice & Learner Data Policy                                   |
| GET, POST | `/register`                                                   | Public registration with rate limiting; requires `consent=1` and records timestamp  |
| GET, POST | `/login`                                                      | Public login with rate limiting; signed-in users redirect to dashboard              |
| POST      | `/logout`                                                     | Clears session; CSRF-protected                                                      |
| GET       | `/dashboard`, `/courses`, `/courses/<slug>`                   | Protected progress, catalogue and course detail                                     |
| POST      | `/courses/<slug>/enroll`                                      | Protected atomic enrolment and reward                                               |
| GET       | `/courses/<slug>/module/<mod_id>/lesson/<lesson_id>`          | Protected lesson; requires enrolment                                                |
| POST      | `/courses/<slug>/module/<mod_id>/lesson/<lesson_id>/complete` | Protected JSON completion/reward; validates enrolment and lesson ID                 |
| GET       | `/courses/<slug>/simulation`                                  | Protected simulation; requires enrolment                                            |
| POST      | `/courses/<slug>/simulation/submit`                           | Protected JSON score/reward; validates enrolment and numeric score                  |
| GET       | `/leaderboard`                                                | Protected school cohort rankings (usernames visible to logged-in cohort)            |
| GET       | `/leaderboard/share`                                          | Public POPIA-anonymised external rankings (`Navigator #N`, `X-Robots-Tag: noindex`) |
| GET       | `/opportunities`                                              | Protected verified maritime pathways (`url`, `source`, `DD/MM/YYYY` date)           |
| GET       | `/profile`                                                    | Protected profile and rank progression                                              |
| POST      | `/profile/delete`                                             | Protected POPIA self-service account, stats and enrolment deletion                  |
| GET       | `/health`                                                     | Public SQLite connectivity check (`HTTP 200` connected, `HTTP 503` err)             |
| GET       | `/static/<path:filename>`                                     | Static-file serving for compiled CSS, self-hosted vendor assets and app JS          |

## Database

These are the four application tables from `init_db()`. Pre-existing SQLite databases without `consent_accepted_at` or `consent_version` on `users` are upgraded automatically inside a `BEGIN IMMEDIATE` write transaction on startup.

```sql
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT UNIQUE NOT NULL,
    password            TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    is_admin            INTEGER NOT NULL DEFAULT 0,
    consent_accepted_at TEXT,
    consent_version     TEXT
);

CREATE TABLE IF NOT EXISTS courses (
    slug        TEXT PRIMARY KEY,
    data        TEXT NOT NULL,             -- full course doc as JSON
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS enrollments (
    user_id     TEXT NOT NULL,
    course_slug TEXT NOT NULL,
    enrolled_at TEXT NOT NULL,
    PRIMARY KEY (user_id, course_slug)
);

CREATE TABLE IF NOT EXISTS user_stats (
    user_id               TEXT PRIMARY KEY,
    nautical_miles        INTEGER NOT NULL DEFAULT 0,
    rank_name             TEXT NOT NULL DEFAULT 'Deckhand',
    rank_level            INTEGER NOT NULL DEFAULT 1,
    total_logins          INTEGER NOT NULL DEFAULT 0,
    streak_days           INTEGER NOT NULL DEFAULT 0,
    courses_enrolled      INTEGER NOT NULL DEFAULT 0,
    lessons_completed     TEXT NOT NULL DEFAULT '[]',   -- JSON array
    simulations_completed TEXT NOT NULL DEFAULT '[]',   -- JSON array
    quiz_answers          TEXT NOT NULL DEFAULT '{}',   -- JSON object {lesson_id: option_idx}
    last_login            TEXT
);
```

## Validation and remaining scope

`python test_smoke.py` runs end-to-end checks through Flask's test client against a temporary SQLite database: security headers, zero-CDN layout verification, compiled static asset serving, `/privacy`, CSRF enforcement, registration consent rejection and persistence, login/logout, once-per-UTC-day login rewards, protected pages, `/leaderboard` vs `/leaderboard/share` username anonymisation, verified `OPPORTUNITIES` URLs/dates, calibrated 2-minute lesson durations, contextual `i` info tooltips (`src/templates/_macros.html`), quiz submission auto-completion and saved quiz choice restoration, simulation reward guards, POPIA account deletion, `scripts/backup_sqlite.py` online snapshot creation and `200`/`503` health responses. `.github/workflows/ci.yml` runs Ruff, `test_smoke.py`, `npm run build` drift verification, ESLint and Prettier.

Remaining product and multi-school scope for future iterations:

- Dedicated teacher/administrator dashboards and multi-school `school_id` / `classroom_id` isolation (the pilot currently assumes a single school cohort per instance).
- Written parent/guardian POPIA Section 35 consent collection remains administered offline by the participating school prior to classroom account creation, paired with the in-app acknowledgement checkbox.
- Grade 9–12 subject/marks interactive pathway matching and future PWA Service Worker / IndexedDB offline sync remain post-MVP roadmap items.
