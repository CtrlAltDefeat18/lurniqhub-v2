# Architecture

This describes the behaviour implemented in the current tree; the other
project documents include future MVP goals.

## Layout and runtime

- `src/app.py`: single Flask application, routes, authentication, SQLite helpers and reward logic; no service modules or blueprints.
- `src/seed_data.py`: five course documents with nested modules, lessons, quizzes and simulation configuration; eight ranks, reward constants, opportunity links and pure helpers.
- `src/templates/`: `base.html` plus login, register, dashboard, courses, course_detail, lesson, simulation, leaderboard, profile and opportunities pages.
- `src/static/js/`: `main.js` (counters/progress/animations) and `simulator.js` (Canvas helm simulation). No local CSS or image assets.
- Root: `test_smoke.py`, `requirements.txt`, `requirements-dev.txt`, `pyproject.toml`, `package.json`, `eslint.config.mjs`, `.prettierrc`, `runtime.txt`, `Procfile`, `.env.example`, `AGENTS.md`, `README.md`, `lurniqhubMVP_history.md`, `.agents/environment.json`, `.github/workflows/ci.yml`, `.vscode/` and `docs/`. `docs/archive/` contains archived legacy copies of the seed, smoke, and requirements files (`seed_data.py.txt`, `test_smoke.py.txt`, `requirements.txt.tmp`); the active entry points are `src/seed_data.py` and the root `test_smoke.py`.

Flask 3.0.0 renders Jinja templates; Werkzeug hashes passwords and Flask signs cookie sessions (`HttpOnly`, `SameSite=Lax`, and `Secure` + `ProxyFix` in production). SQLite uses WAL mode with `synchronous=NORMAL`, `busy_timeout=10000`, and `BEGIN IMMEDIATE` write transactions. Gunicorn 21.2.0 is declared and Python 3.11.7 is pinned in `runtime.txt`. No MongoDB, ORM, frontend bundler or external database server is used.

`base.html` loads Tailwind, Alpine.js (pinned `3.14.8`), GSAP (`3.12.5`), Google Fonts and Material Icons from CDNs. Templates contain inline CSS/JavaScript; lesson completion and simulation submission use `fetch` with `X-CSRF-Token`. Animations are progressive-enhancement only (content remains visible if CDN scripts fail to load, and `prefers-reduced-motion` is respected). Quizzes and simulation scoring run in the browser. No service worker or local progress synchronisation exists yet.

Start from the repository root with `python src/app.py` or `gunicorn --chdir src app:app` (the Procfile command). Importing `app` initialises tables and seeds missing courses via `INSERT OR IGNORE` without updating existing course rows.

| Variable                | Actual behaviour                                                                                    |
| ----------------------- | --------------------------------------------------------------------------------------------------- |
| `SECRET_KEY`            | Defaults to `dev-secret-key`; missing/placeholder raises `RuntimeError` when `FLASK_ENV=production` |
| `FLASK_ENV`             | `production` enables the `SECRET_KEY` guard, `SESSION_COOKIE_SECURE`, and `ProxyFix`                |
| `DATABASE_PATH`         | Defaults to repository-root `data/lurniqhub.db`; parent directory is created                        |
| `SESSION_COOKIE_SECURE` | Forces `Secure` cookie attribute when set to `1`                                                    |
| `TRUST_PROXY`           | Enables Werkzeug `ProxyFix` (`X-Forwarded-For/Proto/Host`) when set to `1`                          |
| `AUTH_RATE_LIMIT`       | Sliding-window per-IP limit per 60s for `POST /login` and `POST /register` (default `15`, `0` off)  |
| `HOST`, `PORT`          | Direct Python server defaults: `127.0.0.1`, `8080`; not Gunicorn bind settings                      |
| `FLASK_DEBUG`           | Direct Python server enables debug only for `1`                                                     |

## Routes

GET routes also support Flask's automatic HEAD/OPTIONS. State-changing routes enforce session-bound CSRF tokens (`csrf_token` form field or `X-CSRF-Token` header). Protected HTML routes redirect anonymous users to `/login`; protected JSON endpoints return `HTTP 401`.

| Methods   | Path                                                          | Behaviour / access                                                      |
| --------- | ------------------------------------------------------------- | ----------------------------------------------------------------------- |
| GET       | `/`                                                           | Redirect to dashboard or login                                          |
| GET, POST | `/register`, `/login`                                         | Public forms with rate limiting; signed-in users redirect to dashboard  |
| POST      | `/logout`                                                     | Clears session; CSRF-protected                                          |
| GET       | `/dashboard`, `/courses`, `/courses/<slug>`                   | Protected progress, catalogue and course detail                         |
| POST      | `/courses/<slug>/enroll`                                      | Protected atomic enrolment and reward                                   |
| GET       | `/courses/<slug>/module/<mod_id>/lesson/<lesson_id>`          | Protected lesson; requires enrolment                                    |
| POST      | `/courses/<slug>/module/<mod_id>/lesson/<lesson_id>/complete` | Protected JSON completion/reward; validates enrolment and lesson ID     |
| GET       | `/courses/<slug>/simulation`                                  | Protected simulation; requires enrolment                                |
| POST      | `/courses/<slug>/simulation/submit`                           | Protected JSON score/reward; validates enrolment and numeric score      |
| GET       | `/leaderboard`, `/profile`, `/opportunities`                  | Protected rankings, progress and static opportunity links               |
| POST      | `/profile/delete`                                             | Protected POPIA self-service account, stats and enrolment deletion      |
| GET       | `/health`                                                     | Public SQLite connectivity check (`HTTP 200` connected, `HTTP 503` err) |
| GET       | `/static/<path:filename>`                                     | Flask static-file serving                                               |

The first registered user receives `is_admin`; no admin routes exist. Ranks and nautical-mile rewards already work; they are not deferred features.

## Database

These are the four application tables from `init_db()` (SQLite also maintains `sqlite_sequence`). JSON is stored as TEXT, not separate module/lesson tables. Although connections enable foreign keys, no foreign-key constraints are declared; `delete_user_account()` deletes across `enrollments`, `user_stats`, and `users` inside one `BEGIN IMMEDIATE` transaction.

```sql
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT UNIQUE NOT NULL,
    password    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    is_admin    INTEGER NOT NULL DEFAULT 0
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
    last_login            TEXT
);
```

`users.password` holds a hash. Related `user_id` values are stored as TEXT despite the integer user primary key. Course JSON contains the curriculum and simulation settings; completion arrays hold lesson identifiers and course slugs. There are no profiles, pathways, funding, lesson-view or separate rank tables. Opportunities and rank thresholds come from Python constants.

## Validation and remaining scope

`python test_smoke.py` imports from `src/` against a temporary SQLite database and runs end-to-end checks through Flask's test client: security headers, CSRF enforcement, account lifecycle, `POST /logout`, once-per-UTC-day login rewards, protected pages, enrolment/payload validation on reward endpoints, rank promotion, POPIA account deletion and `200`/`503` health responses. `.github/workflows/ci.yml` defines Ruff (`ruff check .`, `ruff format --check .`), smoke-test, ESLint (`npm run lint`) and Prettier (`npm run format:check`) checks.

Remaining architectural and product decisions deferred for explicit sign-off:

- Simulation scores remain client-computed (bounded 0–100 and gated by enrolment and CSRF). Auth rate limiting is per-worker in-memory.
- No schema migration tool or SQL foreign-key constraints are configured yet.
- Self-service account deletion is implemented, while formal POPIA privacy-notice legal text, parent/guardian minor-consent capture, and leaderboard username anonymisation remain open product/legal decisions.
- CDN assets (Tailwind Play CDN, Google Fonts, Material Icons, Alpine.js, GSAP) still require internet access on first load; replacing them with a compiled local CSS/asset bundle and future PWA caching remains an architectural decision.
- `lurniqhubMVP_history.md` and `docs/archive/` preserve older MongoDB-era notes and are not active entry points.
- `OPPORTUNITIES` entries in `src/seed_data.py` do not yet include external source URLs or `last verified` (`DD/MM/YYYY`) dates, and Grade 9–12 subject/marks pathway matching and teacher views are not yet implemented.
