import contextlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from seed_data import (
    NM_COURSE_COMPLETE,
    NM_DAILY_LOGIN,
    NM_ENROLL,
    NM_LESSON,
    OPPORTUNITIES,
    RANKS,
    SEED_COURSES,
    rank_for_miles,
)

PRIVACY_NOTICE_VERSION = "23/12/2026"

app = Flask(__name__)
_PLACEHOLDER_SECRETS = {"change-to-something-random", "dev-secret-key"}
_is_prod = os.getenv("FLASK_ENV") == "production"
_secret = os.getenv("SECRET_KEY")
if _is_prod and (not _secret or _secret in _PLACEHOLDER_SECRETS):
    raise RuntimeError("SECRET_KEY must be set to a strong random value in production")
app.config["SECRET_KEY"] = _secret or "dev-secret-key"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = _is_prod or os.getenv("SESSION_COOKIE_SECURE") == "1"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["CSRF_ENABLED"] = True
if _is_prod:
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 7

if _is_prod or os.getenv("TRUST_PROXY") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# app.py lives in src/, so the repo root is one level up.
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DB_PATH = os.getenv("DATABASE_PATH", os.path.join(ROOT_DIR, "data", "lurniqhub.db"))
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[^\s]{3,32}$")
_AUTH_WINDOW_SECONDS = 60.0
_AUTH_ATTEMPTS: dict[str, list[float]] = {}
_AUTH_LOCK = threading.Lock()
_ASSET_VERSION_CACHE: dict[str, str] = {}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _configure_conn(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_conn():
    return _configure_conn(sqlite3.connect(DB_PATH, timeout=10))


@contextlib.contextmanager
def read_conn():
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def write_tx():
    conn = _configure_conn(sqlite3.connect(DB_PATH, timeout=10, isolation_level=None))
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db():
    with contextlib.closing(get_conn()) as c:
        c.executescript("""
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
            quiz_answers          TEXT NOT NULL DEFAULT '{}',   -- JSON object
            last_login            TEXT
        );
        """)
        c.commit()

    # Multi-worker safe migrations for pre-existing SQLite databases.
    with write_tx() as c:
        existing_cols = {row["name"] for row in c.execute("PRAGMA table_info(users)").fetchall()}
        if "consent_accepted_at" not in existing_cols:
            c.execute("ALTER TABLE users ADD COLUMN consent_accepted_at TEXT")
        if "consent_version" not in existing_cols:
            c.execute("ALTER TABLE users ADD COLUMN consent_version TEXT")

        stats_cols = {row["name"] for row in c.execute("PRAGMA table_info(user_stats)").fetchall()}
        if "quiz_answers" not in stats_cols:
            c.execute("ALTER TABLE user_stats ADD COLUMN quiz_answers TEXT NOT NULL DEFAULT '{}'")


def find_user_by_username(username):
    with read_conn() as c:
        return c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def find_user_by_id(uid):
    with read_conn() as c:
        return c.execute("SELECT * FROM users WHERE id = ?", (int(uid),)).fetchone()


def count_users():
    with read_conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]


def create_user(username, password_hash, consent_version: str = PRIVACY_NOTICE_VERSION):
    now_iso = _utc_now().isoformat()
    with write_tx() as c:
        is_admin = c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0
        cur = c.execute(
            "INSERT INTO users "
            "(username, password, created_at, is_admin, consent_accepted_at, consent_version) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                username,
                password_hash,
                now_iso,
                1 if is_admin else 0,
                now_iso,
                consent_version,
            ),
        )
        uid = str(cur.lastrowid)
        c.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
        return uid


def delete_user_account(uid):
    with write_tx() as c:
        c.execute("DELETE FROM enrollments WHERE user_id = ?", (uid,))
        c.execute("DELETE FROM user_stats WHERE user_id = ?", (uid,))
        c.execute("DELETE FROM users WHERE id = ?", (int(uid),))


def ensure_stats_row(uid):
    with write_tx() as c:
        c.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))


def _get_stats(uid):
    with read_conn() as c:
        s = c.execute("SELECT * FROM user_stats WHERE user_id = ?", (uid,)).fetchone()
    if not s:
        return {
            "nautical_miles": 0,
            "rank_name": "Deckhand",
            "rank_level": 1,
            "streak_days": 0,
            "total_logins": 0,
            "courses_enrolled": 0,
            "lessons_completed": [],
            "simulations_completed": [],
            "quiz_answers": {},
        }
    return {
        "nautical_miles": s["nautical_miles"],
        "rank_name": s["rank_name"],
        "rank_level": s["rank_level"],
        "streak_days": s["streak_days"],
        "total_logins": s["total_logins"],
        "courses_enrolled": s["courses_enrolled"],
        "lessons_completed": json.loads(s["lessons_completed"] or "[]"),
        "simulations_completed": json.loads(s["simulations_completed"] or "[]"),
        "quiz_answers": json.loads(s["quiz_answers"] or "{}"),
    }


def _award_nm_in_tx(conn, uid, amount):
    conn.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
    conn.execute(
        "UPDATE user_stats SET nautical_miles = nautical_miles + ? WHERE user_id = ?",
        (amount, uid),
    )
    nm = conn.execute("SELECT nautical_miles FROM user_stats WHERE user_id = ?", (uid,)).fetchone()[
        "nautical_miles"
    ]
    rank, _, _ = rank_for_miles(nm)
    conn.execute(
        "UPDATE user_stats SET rank_name = ?, rank_level = ? WHERE user_id = ?",
        (rank["name"], rank["level"], uid),
    )
    return nm


def _award_nm(uid, amount, reason=""):
    with write_tx() as c:
        nm = _award_nm_in_tx(c, uid, amount)
    if reason:
        log.info("NM +%d to %s (%s) — total %d NM", amount, uid, reason, nm)
    return nm


def _seed_if_needed():
    now_iso = _utc_now().isoformat()
    with write_tx() as c:
        for course in SEED_COURSES:
            cur = c.execute(
                "INSERT OR IGNORE INTO courses (slug, data, is_active, created_at) "
                "VALUES (?, ?, 1, ?)",
                (course["slug"], json.dumps(course), now_iso),
            )
            if cur.rowcount == 0:
                row = c.execute(
                    "SELECT data FROM courses WHERE slug = ?", (course["slug"],)
                ).fetchone()
                if not row:
                    continue
                stored = json.loads(row["data"])
                seed_minutes = {
                    (m["id"], les["id"]): les.get("minutes")
                    for m in course.get("modules", [])
                    for les in m.get("lessons", [])
                }
                changed = False
                for mod in stored.get("modules", []):
                    for les in mod.get("lessons", []):
                        target_min = seed_minutes.get((mod.get("id"), les.get("id")))
                        if target_min is not None and les.get("minutes") != target_min:
                            les["minutes"] = target_min
                            changed = True
                if changed:
                    c.execute(
                        "UPDATE courses SET data = ? WHERE slug = ?",
                        (json.dumps(stored), course["slug"]),
                    )


def course_by_slug(slug):
    with read_conn() as c:
        row = c.execute("SELECT data FROM courses WHERE slug = ?", (slug,)).fetchone()
    return json.loads(row["data"]) if row else None


def active_courses():
    with read_conn() as c:
        rows = c.execute("SELECT data FROM courses WHERE is_active = 1").fetchall()
    return [json.loads(r["data"]) for r in rows]


def enrollment_exists(uid, slug):
    with read_conn() as c:
        return (
            c.execute(
                "SELECT 1 FROM enrollments WHERE user_id = ? AND course_slug = ?", (uid, slug)
            ).fetchone()
            is not None
        )


def list_enrollment_slugs(uid):
    with read_conn() as c:
        rows = c.execute("SELECT course_slug FROM enrollments WHERE user_id = ?", (uid,)).fetchall()
    return [r["course_slug"] for r in rows]


def enroll_and_reward(uid, slug) -> bool:
    """Atomically enrol user in course and award NM_ENROLL once."""
    with write_tx() as c:
        c.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
        cur = c.execute(
            "INSERT OR IGNORE INTO enrollments (user_id, course_slug, enrolled_at) "
            "VALUES (?, ?, ?)",
            (uid, slug, _utc_now().isoformat()),
        )
        if cur.rowcount != 1:
            return False
        c.execute(
            "UPDATE user_stats SET courses_enrolled = courses_enrolled + 1 WHERE user_id = ?",
            (uid,),
        )
        nm = _award_nm_in_tx(c, uid, NM_ENROLL)
    log.info("NM +%d to %s (enrolled %s) — total %d NM", NM_ENROLL, uid, slug, nm)
    return True


def record_daily_login(uid, now: datetime) -> bool:
    """Atomically record login, update streak, and award daily NM at most once per UTC day."""
    awarded_daily = False
    with write_tx() as c:
        c.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
        row = c.execute(
            "SELECT streak_days, last_login FROM user_stats WHERE user_id = ?", (uid,)
        ).fetchone()
        streak = row["streak_days"] if row else 0
        last_iso = row["last_login"] if row else None

        if last_iso:
            last = datetime.fromisoformat(last_iso)
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            days_since = (now.date() - last.date()).days
            if days_since == 1:
                streak += 1
                awarded_daily = True
            elif days_since > 1:
                streak = 1
                awarded_daily = True
            else:
                streak = max(1, streak)
        else:
            streak = 1
            awarded_daily = True

        c.execute(
            "UPDATE user_stats SET total_logins = total_logins + 1, "
            "last_login = ?, streak_days = ? "
            "WHERE user_id = ?",
            (now.isoformat(), streak, uid),
        )
        if awarded_daily:
            nm = _award_nm_in_tx(c, uid, NM_DAILY_LOGIN)
    if awarded_daily:
        log.info("NM +%d to %s (daily login) — total %d NM", NM_DAILY_LOGIN, uid, nm)
    return awarded_daily


def leaderboard_rows(limit):
    with read_conn() as c:
        return c.execute(
            "SELECT s.*, u.username FROM user_stats s "
            "LEFT JOIN users u ON u.id = CAST(s.user_id AS INTEGER) "
            "ORDER BY s.nautical_miles DESC LIMIT ?",
            (limit,),
        ).fetchall()


# ---------------------------------------------------------------------------
# Security, CSRF, Rate Limiting & Authorisation
# ---------------------------------------------------------------------------
def _is_json_request() -> bool:
    return bool(request.is_json or request.path.endswith(("/complete", "/simulation/submit")))


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _is_rate_limited(bucket_key: str) -> bool:
    max_attempts = int(os.getenv("AUTH_RATE_LIMIT", "15"))
    if max_attempts <= 0:
        return False
    now_ts = time.monotonic()
    cutoff = now_ts - _AUTH_WINDOW_SECONDS
    with _AUTH_LOCK:
        stale_keys = [
            k for k, ts_list in _AUTH_ATTEMPTS.items() if not ts_list or ts_list[-1] < cutoff
        ]
        for k in stale_keys:
            del _AUTH_ATTEMPTS[k]
        recent = [ts for ts in _AUTH_ATTEMPTS.get(bucket_key, []) if ts >= cutoff]
        if len(recent) >= max_attempts:
            _AUTH_ATTEMPTS[bucket_key] = recent
            return True
        recent.append(now_ts)
        _AUTH_ATTEMPTS[bucket_key] = recent
        return False


@app.before_request
def _enforce_csrf():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return None
    if not app.config.get("CSRF_ENABLED", True):
        return None
    expected = session.get("_csrf_token")
    supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        if _is_json_request():
            return jsonify({"ok": False, "error": "invalid csrf token"}), 400
        return "Bad Request: missing or invalid CSRF token.", 400
    return None


@app.after_request
def _set_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    return response


def login_required(f):
    @wraps(f)
    def _wrap(*args, **kwargs):
        if "user_id" not in session:
            if _is_json_request():
                return jsonify({"ok": False, "error": "authentication required"}), 401
            flash("Please log in to access this page.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)

    return _wrap


def asset_url(filename: str) -> str:
    ver = _ASSET_VERSION_CACHE.get(filename)
    if ver is None:
        full_path = os.path.join(STATIC_DIR, filename)
        try:
            st = os.stat(full_path)
            ver = f"{int(st.st_mtime):x}{st.st_size:x}"
        except OSError:
            ver = "1"
        if _is_prod:
            _ASSET_VERSION_CACHE[filename] = ver
    return url_for("static", filename=filename, v=ver)


@app.context_processor
def _inject_template_globals():
    nav_nm = None
    if "user_id" in session:
        s = _get_stats(session["user_id"])
        nav_nm = s["nautical_miles"]
    return {
        "nav_nm": nav_nm,
        "csrf_token": get_csrf_token,
        "asset_url": asset_url,
        "privacy_notice_version": PRIVACY_NOTICE_VERSION,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return redirect(url_for("dashboard") if "user_id" in session else url_for("login"))


@app.route("/privacy")
def privacy():
    contact_email = os.getenv("PRIVACY_CONTACT_EMAIL", "").strip()
    return render_template(
        "privacy.html",
        privacy_version=PRIVACY_NOTICE_VERSION,
        privacy_contact_email=contact_email,
    )


@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        if _is_rate_limited(f"register:{request.remote_addr or 'local'}"):
            flash("Too many registration attempts. Please wait a minute and try again.", "warning")
            return render_template("register.html"), 429
        try:
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            consent = request.form.get("consent", "")

            if consent != "1":
                flash(
                    "Please read the Privacy Notice and tick the school and parent/guardian "
                    "consent acknowledgement to create an account.",
                    "danger",
                )
                return redirect(url_for("register"))
            if not _USERNAME_RE.match(username):
                flash("Username must be 3 to 32 characters with no spaces.", "danger")
                return redirect(url_for("register"))
            if len(password) < 6 or len(password) > 128:
                flash("Password must be between 6 and 128 characters.", "danger")
                return redirect(url_for("register"))
            if find_user_by_username(username):
                flash("That username is already taken — try another.", "danger")
                return redirect(url_for("register"))

            try:
                create_user(username, generate_password_hash(password), PRIVACY_NOTICE_VERSION)
            except sqlite3.IntegrityError:
                flash("That username is already taken — try another.", "danger")
                return redirect(url_for("register"))

            flash("Account created — welcome aboard! Please log in.", "success")
            return redirect(url_for("login"))

        except Exception:
            log.exception("Registration error")
            flash("Something went wrong. Please try again.", "danger")
            return redirect(url_for("register"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        if _is_rate_limited(f"login:{request.remote_addr or 'local'}"):
            flash("Too many login attempts. Please wait a minute and try again.", "warning")
            return render_template("login.html"), 429
        try:
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = find_user_by_username(username)

            if not user or not check_password_hash(user["password"], password):
                flash("Invalid username or password.", "danger")
                return redirect(url_for("login"))

            uid = str(user["id"])
            session.clear()
            session.permanent = True
            session["user_id"] = uid
            session["username"] = user["username"]
            session["is_admin"] = bool(user["is_admin"])
            session["_csrf_token"] = secrets.token_urlsafe(32)

            record_daily_login(uid, _utc_now())

            flash(f"Welcome back, {user['username']}!", "success")
            return redirect(url_for("dashboard"))

        except Exception:
            log.exception("Login error")
            flash("Something went wrong. Please try again.", "danger")
            return redirect(url_for("login"))

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("Logged out. Fair winds!", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    _seed_if_needed()
    uid = session["user_id"]
    stats = _get_stats(uid)
    nm = stats["nautical_miles"]
    rank, next_rank, rank_pct = rank_for_miles(nm)

    enrolled_docs = []
    for slug in list_enrollment_slugs(uid):
        c = course_by_slug(slug)
        if not c:
            continue
        lesson_count = sum(len(m["lessons"]) for m in c.get("modules", []))
        done = len([les for les in stats["lessons_completed"] if les.startswith(slug + "/")])
        progress = int(100 * done / lesson_count) if lesson_count else 0
        enrolled_docs.append(
            {
                "slug": slug,
                "title": c["title"],
                "tagline": c.get("tagline", ""),
                "category": c.get("category", ""),
                "grade_level": c.get("grade_level", ""),
                "icon": c.get("icon", "school"),
                "theme": c.get("theme", {"from": "#1976D2", "to": "#006994"}),
                "progress": progress,
                "lesson_count": lesson_count,
                "done": done,
            }
        )

    lb_raw = leaderboard_rows(10)
    leaderboard = []
    current_user_rank = None
    for i, entry in enumerate(lb_raw, 1):
        uname = entry["username"] if entry["username"] else "Unknown"
        r, _, _ = rank_for_miles(entry["nautical_miles"] or 0)
        leaderboard.append(
            {
                "rank_pos": i,
                "username": uname,
                "nautical_miles": entry["nautical_miles"] or 0,
                "rank_name": r["name"],
                "rank_level": r["level"],
                "is_current": entry["user_id"] == uid,
            }
        )
        if entry["user_id"] == uid:
            current_user_rank = i

    return render_template(
        "dashboard.html",
        stats=stats,
        nm=nm,
        rank=rank,
        next_rank=next_rank,
        rank_pct=rank_pct,
        enrolled_courses=enrolled_docs,
        leaderboard=leaderboard,
        current_user_rank=current_user_rank,
    )


@app.route("/courses")
@login_required
def courses_catalog():
    _seed_if_needed()
    uid = session["user_id"]
    enrolled_slugs = set(list_enrollment_slugs(uid))
    stats = _get_stats(uid)
    catalog = []
    for c in active_courses():
        slug = c["slug"]
        lesson_count = sum(len(m["lessons"]) for m in c.get("modules", []))
        done = len([les for les in stats["lessons_completed"] if les.startswith(slug + "/")])
        progress = int(100 * done / lesson_count) if lesson_count else 0
        catalog.append(
            {
                "slug": slug,
                "title": c["title"],
                "tagline": c.get("tagline", ""),
                "category": c.get("category", ""),
                "grade_level": c.get("grade_level", ""),
                "difficulty": c.get("difficulty", "Beginner"),
                "icon": c.get("icon", "school"),
                "theme": c.get("theme", {"from": "#1976D2", "to": "#006994"}),
                "lesson_count": lesson_count,
                "module_count": len(c.get("modules", [])),
                "has_simulation": bool(c.get("simulation")),
                "is_enrolled": slug in enrolled_slugs,
                "progress": progress,
                "done": done,
            }
        )
    categories = sorted({c["category"] for c in catalog})
    return render_template("courses.html", catalog=catalog, categories=categories)


@app.route("/courses/<slug>")
@login_required
def course_detail(slug):
    _seed_if_needed()
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c:
        flash("Course not found.", "danger")
        return redirect(url_for("courses_catalog"))

    is_enrolled = enrollment_exists(uid, slug)
    stats = _get_stats(uid)
    completed_ids = set(stats["lessons_completed"])

    modules_out = []
    total_lessons = 0
    for m in c.get("modules", []):
        lessons_out = []
        for les in m["lessons"]:
            total_lessons += 1
            full_id = f"{slug}/{m['id']}/{les['id']}"
            lessons_out.append({**les, "full_id": full_id, "done": full_id in completed_ids})
        modules_out.append({**m, "lessons": lessons_out})

    done_count = len([les for les in completed_ids if les.startswith(slug + "/")])
    sim_done = slug in stats.get("simulations_completed", [])

    return render_template(
        "course_detail.html",
        course=c,
        modules=modules_out,
        is_enrolled=is_enrolled,
        total_lessons=total_lessons,
        done_count=done_count,
        sim_done=sim_done,
    )


@app.route("/courses/<slug>/enroll", methods=["POST"])
@login_required
def enroll_course(slug):
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c:
        flash("Course not found.", "danger")
        return redirect(url_for("courses_catalog"))

    if enroll_and_reward(uid, slug):
        flash(f"Enrolled in {c['title']}! +{NM_ENROLL} NM awarded.", "success")
    else:
        flash("Already enrolled in this course.", "info")

    return redirect(url_for("course_detail", slug=slug))


@app.route("/courses/<slug>/module/<mod_id>/lesson/<lesson_id>")
@login_required
def lesson(slug, mod_id, lesson_id):
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c:
        return redirect(url_for("courses_catalog"))
    if not enrollment_exists(uid, slug):
        flash("Enrol in this course first.", "warning")
        return redirect(url_for("course_detail", slug=slug))

    stats = _get_stats(uid)
    completed_set = set(stats["lessons_completed"])
    for mod_item in c.get("modules", []):
        for les_item in mod_item.get("lessons", []):
            les_item["done"] = f"{slug}/{mod_item['id']}/{les_item['id']}" in completed_set

    module = next((m for m in c["modules"] if m["id"] == mod_id), None)
    if not module:
        return redirect(url_for("course_detail", slug=slug))
    lesson_doc = next((les for les in module["lessons"] if les["id"] == lesson_id), None)
    if not lesson_doc:
        return redirect(url_for("course_detail", slug=slug))

    full_id = f"{slug}/{mod_id}/{lesson_id}"
    is_done = full_id in completed_set

    quiz_opts = (lesson_doc.get("quiz") or {}).get("options") or []
    raw_ans = stats["quiz_answers"].get(full_id)
    saved_quiz_answer = (
        raw_ans
        if (
            isinstance(raw_ans, int)
            and not isinstance(raw_ans, bool)
            and 0 <= raw_ans < len(quiz_opts)
        )
        else None
    )

    flat = [(m["id"], les["id"]) for m in c["modules"] for les in m["lessons"]]
    idx = next((i for i, (m, les) in enumerate(flat) if m == mod_id and les == lesson_id), 0)
    prev_l = flat[idx - 1] if idx > 0 else None
    next_l = flat[idx + 1] if idx < len(flat) - 1 else None

    return render_template(
        "lesson.html",
        course=c,
        module=module,
        lesson=lesson_doc,
        full_id=full_id,
        is_done=is_done,
        saved_quiz_answer=saved_quiz_answer,
        prev_lesson=prev_l,
        next_lesson=next_l,
        nm_reward=NM_LESSON,
        lesson_index=idx + 1,
        total_lessons=len(flat),
    )


@app.route("/courses/<slug>/module/<mod_id>/lesson/<lesson_id>/complete", methods=["POST"])
@login_required
def complete_lesson(slug, mod_id, lesson_id):
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c:
        return jsonify({"ok": False, "error": "course not found"}), 404

    module = next((m for m in c.get("modules", []) if m["id"] == mod_id), None)
    lesson_doc = (
        next((les for les in module.get("lessons", []) if les["id"] == lesson_id), None)
        if module
        else None
    )
    if not lesson_doc:
        return jsonify({"ok": False, "error": "lesson not found"}), 404

    if not enrollment_exists(uid, slug):
        return jsonify({"ok": False, "error": "enrolment required"}), 403

    payload = request.get_json(silent=True)
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "invalid request payload"}), 400

    selected_option = payload.get("selected_option")
    quiz_opts = (lesson_doc.get("quiz") or {}).get("options") or []
    if selected_option is not None and (
        isinstance(selected_option, bool)
        or not isinstance(selected_option, int)
        or not (0 <= selected_option < len(quiz_opts))
    ):
        return jsonify({"ok": False, "error": "invalid selected_option"}), 400

    full_id = f"{slug}/{mod_id}/{lesson_id}"
    valid_ids = {
        f"{slug}/{m['id']}/{les['id']}"
        for m in c.get("modules", [])
        for les in m.get("lessons", [])
    }

    bonus = 0
    with write_tx() as conn:
        conn.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
        row = conn.execute(
            "SELECT lessons_completed, quiz_answers FROM user_stats WHERE user_id = ?", (uid,)
        ).fetchone()
        completed = json.loads(row["lessons_completed"] or "[]")
        quiz_answers = json.loads(row["quiz_answers"] or "{}")

        answers_updated = False
        if selected_option is not None and full_id not in quiz_answers:
            quiz_answers[full_id] = selected_option
            answers_updated = True

        if full_id in completed:
            if answers_updated:
                conn.execute(
                    "UPDATE user_stats SET quiz_answers = ? WHERE user_id = ?",
                    (json.dumps(quiz_answers), uid),
                )
            return jsonify(
                {
                    "awarded": 0,
                    "already_done": True,
                    "ok": True,
                    "saved_answer": quiz_answers.get(full_id),
                }
            )

        completed.append(full_id)
        conn.execute(
            "UPDATE user_stats SET lessons_completed = ?, quiz_answers = ? WHERE user_id = ?",
            (json.dumps(completed), json.dumps(quiz_answers), uid),
        )
        new_total = _award_nm_in_tx(conn, uid, NM_LESSON)
        if valid_ids and valid_ids.issubset(set(completed)):
            bonus = NM_COURSE_COMPLETE
            new_total = _award_nm_in_tx(conn, uid, bonus)

    log.info("NM +%d to %s (lesson %s) — total %d NM", NM_LESSON + bonus, uid, full_id, new_total)
    rank, _, _ = rank_for_miles(new_total)
    return jsonify(
        {
            "ok": True,
            "awarded": NM_LESSON,
            "bonus": bonus,
            "total_nm": new_total,
            "rank": rank["name"],
            "saved_answer": quiz_answers.get(full_id),
        }
    )


@app.route("/courses/<slug>/simulation")
@login_required
def simulation(slug):
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c or not c.get("simulation"):
        flash("No simulation for this course.", "info")
        return redirect(url_for("course_detail", slug=slug))
    if not enrollment_exists(uid, slug):
        flash("Enrol in this course first.", "warning")
        return redirect(url_for("course_detail", slug=slug))

    stats = _get_stats(uid)
    sim = c["simulation"]
    sim_done = slug in stats.get("simulations_completed", [])
    sim_config_json = json.dumps(sim["config"])

    return render_template(
        "simulation.html",
        course=c,
        sim=sim,
        sim_done=sim_done,
        sim_config_json=sim_config_json,
        max_nm=sim.get("max_nm", 60),
        pass_score=sim.get("pass_score", 60),
    )


@app.route("/courses/<slug>/simulation/submit", methods=["POST"])
@login_required
def submit_simulation(slug):
    uid = session["user_id"]
    c = course_by_slug(slug)
    if not c or not c.get("simulation"):
        return jsonify({"ok": False, "error": "not found"}), 404

    if not enrollment_exists(uid, slug):
        return jsonify({"ok": False, "error": "enrolment required"}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or "score" not in data:
        return jsonify({"ok": False, "error": "invalid score"}), 400
    raw_score = data.get("score")
    if raw_score is None or isinstance(raw_score, bool):
        return jsonify({"ok": False, "error": "invalid score"}), 400
    try:
        parsed_score = float(raw_score)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid score"}), 400
    if not math.isfinite(parsed_score):
        return jsonify({"ok": False, "error": "invalid score"}), 400

    score = max(0, min(100, round(parsed_score)))
    sim = c["simulation"]
    pass_score = sim.get("pass_score", 60)
    max_nm = sim.get("max_nm", 60)
    passed = score >= pass_score

    awarded = 0
    with write_tx() as conn:
        conn.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (uid,))
        row = conn.execute(
            "SELECT simulations_completed FROM user_stats WHERE user_id = ?", (uid,)
        ).fetchone()
        sims_completed = json.loads(row["simulations_completed"] or "[]")
        already = slug in sims_completed
        if passed and not already:
            awarded = int(max_nm * score / 100)
            sims_completed.append(slug)
            conn.execute(
                "UPDATE user_stats SET simulations_completed = ? WHERE user_id = ?",
                (json.dumps(sims_completed), uid),
            )
            nm = _award_nm_in_tx(conn, uid, awarded)

    if awarded > 0:
        log.info("NM +%d to %s (sim %s score %d) — total %d NM", awarded, uid, slug, score, nm)

    return jsonify(
        {
            "ok": True,
            "passed": passed,
            "score": score,
            "awarded": awarded,
            "pass_score": pass_score,
            "already_done": already,
        }
    )


@app.route("/leaderboard")
@login_required
def leaderboard():
    uid = session["user_id"]
    lb_raw = leaderboard_rows(50)
    board = []
    current_user_rank = None
    for i, entry in enumerate(lb_raw, 1):
        uname = entry["username"] if entry["username"] else "Unknown"
        r, _, _ = rank_for_miles(entry["nautical_miles"] or 0)
        board.append(
            {
                "rank_pos": i,
                "username": uname,
                "nautical_miles": entry["nautical_miles"] or 0,
                "rank_name": r["name"],
                "rank_level": r["level"],
                "courses_enrolled": entry["courses_enrolled"] or 0,
                "streak_days": entry["streak_days"] or 0,
                "is_current": entry["user_id"] == uid,
            }
        )
        if entry["user_id"] == uid:
            current_user_rank = i

    return render_template("leaderboard.html", board=board, current_user_rank=current_user_rank)


@app.route("/leaderboard/share")
def leaderboard_share():
    lb_raw = leaderboard_rows(50)
    board = []
    for i, entry in enumerate(lb_raw, 1):
        r, _, _ = rank_for_miles(entry["nautical_miles"] or 0)
        board.append(
            {
                "rank_pos": i,
                "label": f"Navigator #{i}",
                "nautical_miles": entry["nautical_miles"] or 0,
                "rank_name": r["name"],
                "rank_level": r["level"],
                "courses_enrolled": entry["courses_enrolled"] or 0,
                "streak_days": entry["streak_days"] or 0,
            }
        )
    generated_date = _utc_now().strftime("%d/%m/%Y")
    resp = make_response(
        render_template(
            "leaderboard_share.html",
            board=board,
            generated_date=generated_date,
        )
    )
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.route("/opportunities")
@login_required
def opportunities():
    return render_template("opportunities.html", sections=OPPORTUNITIES)


@app.route("/profile")
@login_required
def profile():
    uid = session["user_id"]
    stats = _get_stats(uid)
    nm = stats["nautical_miles"]
    rank, next_rank, rank_pct = rank_for_miles(nm)
    enrolled_slugs = list_enrollment_slugs(uid)

    return render_template(
        "profile.html",
        stats=stats,
        nm=nm,
        rank=rank,
        next_rank=next_rank,
        rank_pct=rank_pct,
        enrolled_slugs=enrolled_slugs,
        all_ranks=RANKS,
    )


@app.route("/profile/delete", methods=["POST"])
@login_required
def delete_account():
    uid = session["user_id"]
    expected_username = session.get("username", "")
    confirm_username = request.form.get("confirm_username", "").strip()
    if not expected_username or confirm_username != expected_username:
        flash("Type your exact username to confirm account deletion.", "warning")
        return redirect(url_for("profile"))

    delete_user_account(uid)
    session.clear()
    flash("Your account and personal data have been deleted.", "info")
    return redirect(url_for("login"))


@app.route("/health")
def health():
    try:
        with read_conn() as c:
            c.execute("SELECT 1")
        return {"status": "ok", "db": "connected"}, 200
    except Exception:
        log.exception("Database health check failed")
        return {"status": "error", "db": "error"}, 503


# Initialise and seed the database as soon as the app is imported (works under
# gunicorn too, where __main__ never runs).
init_db()
_seed_if_needed()


if __name__ == "__main__":
    app.run(
        debug=os.getenv("FLASK_DEBUG") == "1",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", 8080)),
    )
