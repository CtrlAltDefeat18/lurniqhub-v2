"""
LurniqHub smoke test — end to end.

    python test_smoke.py

Uses a temporary SQLite database.
"""

import contextlib
import os
import re
import sys
import tempfile

_TEST_DB = os.path.join(tempfile.gettempdir(), "lurniqhub_smoke_test.db")
for ext in ("", "-wal", "-shm"):
    with contextlib.suppress(OSError):
        os.remove(_TEST_DB + ext)
os.environ["DATABASE_PATH"] = _TEST_DB
os.environ.setdefault("AUTH_RATE_LIMIT", "100")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))


import app as appmod  # noqa: E402

PASS, FAIL = 0, 0
_CSRF_META_RE = re.compile(r'<meta\s+name="csrf-token"\s+content="([^"]+)"')


def check(label, condition):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [PASS] {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}   <-- FAILED")


def get_csrf(client, path="/login"):
    resp = client.get(path)
    match = _CSRF_META_RE.search(resp.get_data(as_text=True))
    return match.group(1) if match else ""


def main():
    check("course catalogue seeded at import", len(appmod.active_courses()) > 0)
    appmod.init_db()
    appmod._seed_if_needed()

    courses = appmod.active_courses()
    check(f"course catalogue seeded ({len(courses)} courses)", len(courses) > 0)

    course = courses[0]
    slug = course["slug"]
    mod = course["modules"][0]
    les = mod["lessons"][0]
    sim_course = next((c for c in courses if c.get("simulation")), None)

    app = appmod.app
    app.config["TESTING"] = True
    cl = app.test_client()

    # --- security headers & CSRF guard ---
    login_get = cl.get("/login")
    check(
        "security headers set on responses",
        login_get.headers.get("X-Content-Type-Options") == "nosniff"
        and login_get.headers.get("X-Frame-Options") == "DENY"
        and login_get.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin",
    )

    r = cl.post("/register", data={"username": "no_csrf", "password": "secret123"})
    check("POST without CSRF token rejected (400)", r.status_code == 400)

    csrf = get_csrf(cl, "/register")
    check("CSRF token rendered in page meta tag", len(csrf) >= 32)

    # --- unauthenticated JSON guard ---
    r = cl.post(
        f"/courses/{slug}/module/{mod['id']}/lesson/{les['id']}/complete",
        headers={"X-CSRF-Token": csrf},
        json={},
    )
    check("unauthenticated JSON endpoint returns 401", r.status_code == 401)

    # --- account lifecycle ---
    r = cl.post(
        "/register",
        data={"username": "smoke_user", "password": "secret123", "csrf_token": csrf},
    )
    check(
        "register new account", r.status_code == 302 and "/login" in r.headers.get("Location", "")
    )

    r = cl.post(
        "/register",
        data={"username": "smoke_user", "password": "secret123", "csrf_token": csrf},
    )
    check(
        "duplicate username rejected",
        r.status_code == 302 and "/register" in r.headers.get("Location", ""),
    )

    r = cl.post(
        "/login",
        data={"username": "smoke_user", "password": "WRONG", "csrf_token": csrf},
    )
    check("wrong password rejected", "/login" in r.headers.get("Location", ""))

    r = cl.post(
        "/login",
        data={"username": "smoke_user", "password": "secret123", "csrf_token": csrf},
    )
    check("login succeeds", r.status_code == 302 and "/dashboard" in r.headers.get("Location", ""))

    csrf = get_csrf(cl, "/dashboard")
    stats_after_first_login = appmod._get_stats("1")
    check(
        "first login of UTC day awards daily NM",
        stats_after_first_login["nautical_miles"] == appmod.NM_DAILY_LOGIN,
    )

    # --- logout requires POST and same-day re-login does not farm daily NM ---
    r = cl.get("/logout")
    check("GET /logout rejected (405)", r.status_code == 405)

    r = cl.post("/logout", data={"csrf_token": csrf})
    check("POST /logout clears session", r.status_code == 302 and "/login" in r.headers["Location"])

    csrf = get_csrf(cl, "/login")
    r = cl.post(
        "/login",
        data={"username": "smoke_user", "password": "secret123", "csrf_token": csrf},
    )
    csrf = get_csrf(cl, "/dashboard")
    stats_after_relogin = appmod._get_stats("1")
    check(
        "same-day login does not re-award daily NM",
        stats_after_relogin["nautical_miles"] == appmod.NM_DAILY_LOGIN
        and stats_after_relogin["total_logins"] == 2,
    )

    # --- pages load ---
    for page in (
        "/dashboard",
        "/courses",
        f"/courses/{slug}",
        "/leaderboard",
        "/profile",
        "/opportunities",
    ):
        r = cl.get(page)
        check(f"page loads: {page}", r.status_code == 200)

    # --- enrolment & payload validation on reward endpoints ---
    r = cl.post(
        f"/courses/{slug}/module/{mod['id']}/lesson/{les['id']}/complete",
        headers={"X-CSRF-Token": csrf},
        json={},
    )
    check("completing lesson without enrolment returns 403", r.status_code == 403)

    if sim_course:
        s = sim_course["slug"]
        r = cl.post(
            f"/courses/{s}/simulation/submit",
            headers={"X-CSRF-Token": csrf},
            json={"score": 85},
        )
        check("submitting simulation without enrolment returns 403", r.status_code == 403)

    # --- the nautical-mile economy ---
    r = cl.post(f"/courses/{slug}/enroll", data={"csrf_token": csrf})
    check("enrol in a course", r.status_code == 302)

    r = cl.post(f"/courses/{slug}/enroll", data={"csrf_token": csrf})
    check(
        "re-enrolling in same course does not inflate courses_enrolled",
        appmod._get_stats("1")["courses_enrolled"] == 1,
    )

    r = cl.post(
        f"/courses/{slug}/module/invalid_mod/lesson/invalid_les/complete",
        headers={"X-CSRF-Token": csrf},
        json={},
    )
    check("completing non-existent lesson returns 404", r.status_code == 404)

    r = cl.post(
        f"/courses/{slug}/module/{mod['id']}/lesson/{les['id']}/complete",
        headers={"X-CSRF-Token": csrf},
        json={},
    )
    j = r.get_json()
    check(f"completing a lesson awards {appmod.NM_LESSON} NM", j.get("awarded") == appmod.NM_LESSON)

    r = cl.post(
        f"/courses/{slug}/module/{mod['id']}/lesson/{les['id']}/complete",
        headers={"X-CSRF-Token": csrf},
        json={},
    )
    check(
        "repeating a lesson awards 0 (no double-dipping)", r.get_json().get("already_done") is True
    )

    if sim_course:
        s = sim_course["slug"]
        cl.post(f"/courses/{s}/enroll", data={"csrf_token": csrf})

        r = cl.post(
            f"/courses/{s}/simulation/submit",
            headers={"X-CSRF-Token": csrf},
            json={"score": "invalid"},
        )
        check("invalid simulation score returns 400 (no 500 crash)", r.status_code == 400)

        r = cl.post(
            f"/courses/{s}/simulation/submit",
            headers={"X-CSRF-Token": csrf},
            json={"score": 85},
        )
        j = r.get_json()
        check("simulation pass awards NM", j.get("passed") and j.get("awarded", 0) > 0)

        r = cl.post(
            f"/courses/{s}/simulation/submit",
            headers={"X-CSRF-Token": csrf},
            json={"score": 85},
        )
        check("repeating a passed simulation awards 0", r.get_json().get("already_done") is True)

    stats = appmod._get_stats("1")
    check("stats persisted to disk", stats["nautical_miles"] > 0)
    check("rank promoted past Deckhand", stats["rank_level"] >= 2)

    # --- POPIA account deletion ---
    r = cl.post(
        "/profile/delete",
        data={"confirm_username": "wrong_name", "csrf_token": csrf},
    )
    check(
        "account deletion rejected without matching username confirmation",
        r.status_code == 302 and appmod.find_user_by_username("smoke_user") is not None,
    )

    r = cl.post(
        "/profile/delete",
        data={"confirm_username": "smoke_user", "csrf_token": csrf},
    )
    check(
        "account deletion removes user, stats, and enrolments",
        r.status_code == 302
        and "/login" in r.headers.get("Location", "")
        and appmod.find_user_by_username("smoke_user") is None
        and appmod.list_enrollment_slugs("1") == [],
    )

    # --- health ---
    r = cl.get("/health")
    check(
        "health endpoint reports DB connected (200)",
        r.status_code == 200 and r.get_json().get("db") == "connected",
    )

    orig_db_path = appmod.DB_PATH
    try:
        appmod.DB_PATH = os.path.join(_TEST_DB, "not_a_directory", "broken.db")
        r = cl.get("/health")
        check(
            "health endpoint returns 503 when DB fails",
            r.status_code == 503 and r.get_json().get("db") == "error",
        )
    finally:
        appmod.DB_PATH = orig_db_path

    print()
    print(f"  {PASS} passed, {FAIL} failed")

    for ext in ("", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            os.remove(_TEST_DB + ext)

    if FAIL == 0:
        print("\n  ALL CHECKS PASSED — LurniqHub is seaworthy.\n")
        return 0
    print("\n  Some checks failed. See the lines marked FAILED above.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
