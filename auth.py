"""Auth routes and helpers — login_required, OAuth, sessions."""

from functools import wraps
from urllib.parse import urlsplit
from flask import Blueprint, session, redirect, request, url_for, render_template, jsonify
from authlib.integrations.flask_client import OAuth
from db import get_db
from config import GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET

auth_bp = Blueprint("auth", __name__)

# OAuth client — initialized by app.py calling init_oauth(app)
_oauth = OAuth()
google = None


def init_oauth(app):
    """Register Google OAuth on the Flask app. Called by app.py."""
    global google
    _oauth.init_app(app)
    google = _oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid email profile https://www.googleapis.com/auth/calendar.readonly",
            # PKCE binds the authorization code to this client's verifier, so an
            # intercepted code cannot be redeemed elsewhere.
            "code_challenge_method": "S256",
        },
    )
    return google


def login_required(f):
    """Decorator: return 401 JSON if not logged in."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"error": "Authentication required"}), 401
        return f(*args, **kwargs)
    return decorated


def current_user_id():
    return session.get("user_id")


def safe_next(target):
    """Only allow same-site paths as an OAuth return target.

    Accepts "/" or "/path?q=1"; rejects absolute URLs, protocol-relative
    "//evil.com" and backslash tricks, so ?next= cannot bounce users off-site
    after login.
    """
    if not target or not isinstance(target, str):
        return "/"
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return "/"
    return target


@auth_bp.route("/api/me")
def api_me():
    """Return current user info or null."""
    uid = current_user_id()
    if not uid:
        return jsonify(None)
    db = get_db()
    row = db.execute("SELECT id, email, name, avatar_url FROM users WHERE id=?", (uid,)).fetchone()
    return jsonify(dict(row)) if row else jsonify(None)


@auth_bp.route("/auth/login")
def auth_login():
    if not google.client_id:
        return "Google OAuth not configured — set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET", 500
    redirect_uri = url_for("auth.auth_callback", _external=True)
    session["oauth_next"] = safe_next(request.args.get("next", "/"))
    return google.authorize_redirect(redirect_uri)


@auth_bp.route("/auth/callback")
def auth_callback():
    token = google.authorize_access_token()
    userinfo = token.get("userinfo")
    if not userinfo:
        return "Failed to get user info from Google", 400

    google_id = userinfo["sub"]
    email = userinfo.get("email", "")
    name = userinfo.get("name", email)
    avatar = userinfo.get("picture", "")

    db = get_db()
    row = db.execute("SELECT id FROM users WHERE google_id=?", (google_id,)).fetchone()
    if row:
        db.execute(
            "UPDATE users SET email=?, name=?, avatar_url=? WHERE id=?",
            (email, name, avatar, row["id"]),
        )
        user_id = row["id"]
    else:
        cur = db.execute(
            "INSERT INTO users (google_id, email, name, avatar_url) VALUES (?,?,?,?)",
            (google_id, email, name, avatar),
        )
        user_id = cur.lastrowid
    db.commit()

    session["user_id"] = user_id
    session["google_token"] = token.get("access_token")
    return redirect(safe_next(session.pop("oauth_next", "/")))


@auth_bp.route("/auth/logout")
def auth_logout():
    session.clear()
    return redirect("/")


@auth_bp.route("/")
def index():
    # ?view=<name> deep links straight to a tab. Resolving it here means the
    # correct view is active on first paint — no flash of another tab, and a
    # stable Largest Contentful Paint candidate.
    view = request.args.get("view", "log")
    if view not in {"log", "clinics", "tracker", "trends", "monthly", "income"}:
        view = "log"
    # The session cookie already knows whether someone is signed in, so render
    # the right screen immediately instead of flashing a loader and swapping.
    return render_template(
        "index.html", initial_view=view, logged_in=bool(session.get("user_id"))
    )
