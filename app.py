"""
Club Management System  -  single-file Flask app
Run:  python app.py
Everything (database file, secret key) is stored inside THIS folder.
"""
import os
import re
import secrets
import smtplib
import string
import time
from datetime import datetime, timedelta
from email.message import EmailMessage
from functools import wraps

from dotenv import load_dotenv
from flask import (Flask, abort, flash, redirect, render_template, request,
                   make_response, send_from_directory, session, url_for)
from flask_login import (LoginManager, UserMixin, current_user, login_required,
                         login_user, logout_user)
from flask_sqlalchemy import SQLAlchemy
from jinja2 import DictLoader
from markupsafe import Markup
from sqlalchemy import UniqueConstraint, event, inspect, or_
from sqlalchemy.engine import Engine
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

OTP_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_SECONDS = 30
ADMIN_SIGNUP_CODE = os.getenv("ADMIN_SIGNUP_CODE", "")  # secret code for admin signup


def get_secret_key():
    key = os.getenv("SECRET_KEY")
    if key:
        return key
    path = os.path.join(BASE_DIR, "secret.key")  # created once, then reused
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=get_secret_key(),
    SQLALCHEMY_DATABASE_URI="sqlite:///" + os.path.join(BASE_DIR, "club.db"),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    RESEARCH_UPLOAD_FOLDER=os.path.join(BASE_DIR, "uploads", "research"),
    MAX_CONTENT_LENGTH=20 * 1024 * 1024,
)
db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "home"


@event.listens_for(Engine, "connect")
def sqlite_pragmas(dbapi_conn, _):
    """Faster, safer SQLite settings."""
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()


def now():
    return datetime.now()


# --------------------------------------------------------------------------
# Database models
# --------------------------------------------------------------------------
class User(UserMixin, db.Model):
    __table_args__ = (
        UniqueConstraint("role", "mobile", name="uq_role_mobile"),
        UniqueConstraint("role", "email", name="uq_role_email"),
    )
    id = db.Column(db.Integer, primary_key=True)
    role = db.Column(db.String(10), nullable=False, index=True)  # student / admin
    enrolment_no = db.Column(db.String(30), unique=True)          # students only
    mobile = db.Column(db.String(15), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    email_verified = db.Column(db.Boolean, default=False)
    password_hash = db.Column(db.String(255))
    must_change_password = db.Column(db.Boolean, default=False, nullable=False)
    profile_done = db.Column(db.Boolean, default=False)
    # basic details
    name = db.Column(db.String(100))
    branch = db.Column(db.String(100))
    year = db.Column(db.String(5))
    residence = db.Column(db.String(20))         # Hosteller / Day scholar
    other_club = db.Column(db.Boolean, default=False)
    club_name = db.Column(db.String(100))
    has_backlog = db.Column(db.Boolean, default=False)
    backlog_count = db.Column(db.Integer, default=0)
    # active / waiting / resigned / fired
    status = db.Column(db.String(12), default="active", index=True)
    created_at = db.Column(db.DateTime, default=now)

    @property
    def username(self):
        return self.enrolment_no if self.role == "student" else self.mobile


class Otp(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    code_hash = db.Column(db.String(255))
    expires_at = db.Column(db.DateTime)
    attempts = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=now)


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    deadline = db.Column(db.Date)
    # assigned / done_pending / extension_pending / done
    status = db.Column(db.String(20), default="assigned", index=True)
    created_at = db.Column(db.DateTime, default=now)
    completed_at = db.Column(db.DateTime)
    student = db.relationship("User", foreign_keys=[student_id])


class Attendance(db.Model):
    __table_args__ = (
        UniqueConstraint("student_id", "attendance_date", name="uq_attendance_student_date"),
    )
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    attendance_date = db.Column(db.Date, nullable=False, index=True)
    status = db.Column(db.String(10), nullable=False)  # present / absent / classoff
    marked_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=now)
    student = db.relationship("User", foreign_keys=[student_id])


class Research(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(80), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=now, index=True)
    student = db.relationship("User", foreign_keys=[student_id])


class TaskRequest(db.Model):
    """Student -> admin: 'work done' or 'extend deadline' (shown in admin Messages)."""
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), index=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    kind = db.Column(db.String(10))               # done / extension
    reason = db.Column(db.Text)
    requested_deadline = db.Column(db.Date)
    status = db.Column(db.String(10), default="pending", index=True)  # pending/approved/rejected
    created_at = db.Column(db.DateTime, default=now)
    task = db.relationship("Task")
    student = db.relationship("User", foreign_keys=[student_id])


class Message(db.Model):
    """Notification shown in a user's Message page."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    text = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=now)


class Resignation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(10), default="pending", index=True)  # pending/waiting/approved
    created_at = db.Column(db.DateTime, default=now)
    student = db.relationship("User", foreign_keys=[student_id])


class RejoinRequest(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(10), default="pending", index=True)  # pending / approved
    created_at = db.Column(db.DateTime, default=now)
    reviewed_at = db.Column(db.DateTime)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    student = db.relationship("User", foreign_keys=[student_id])


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def notify(user_id, text):
    db.session.add(Message(user_id=user_id, text=text))


def send_email(to, subject, body):
    """Send via Gmail SMTP. If .env has no email settings, print to the terminal instead."""
    sender = os.getenv("EMAIL_ADDRESS")
    password = os.getenv("EMAIL_APP_PASSWORD")
    if not sender or not password:
        print("\n===== EMAIL (not sent: EMAIL_ADDRESS / EMAIL_APP_PASSWORD missing in .env) =====")
        print(f"To: {to}\nSubject: {subject}\n\n{body}\n" + "=" * 40 + "\n")
        return True
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
            server.login(sender, password.replace(" ", ""))
            server.send_message(msg)
        return True
    except Exception as exc:
        print("Email error:", exc)
        return False


def make_password(length=10):
    chars = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(chars) for _ in range(length))
        if any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw):
            return pw


def issue_otp(user, purpose="verification"):
    """Create + email a fresh OTP. Returns (ok, message)."""
    last = Otp.query.filter_by(user_id=user.id).order_by(Otp.id.desc()).first()
    if last and (now() - last.created_at).total_seconds() < OTP_RESEND_SECONDS:
        return False, f"Please wait {OTP_RESEND_SECONDS} seconds before asking for a new OTP."
    Otp.query.filter_by(user_id=user.id).delete()
    code = f"{secrets.randbelow(1000000):06d}"
    db.session.add(Otp(user_id=user.id, code_hash=generate_password_hash(code),
                       expires_at=now() + timedelta(minutes=OTP_MINUTES)))
    db.session.commit()
    ok = send_email(user.email, f"Your club {purpose} OTP",
                    f"Your OTP is {code}. It is valid for {OTP_MINUTES} minutes.\n"
                    "If you did not request this, ignore this email.")
    return (True, "OTP sent to your email.") if ok else (False, "Could not send the email. Try again later.")


def parse_date(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
ENROL_RE = re.compile(r"^[A-Za-z0-9]{4,25}$")

# --------------------------------------------------------------------------
# CSRF protection + template helpers
# --------------------------------------------------------------------------
@app.before_request
def csrf_protect():
    if request.method == "POST":
        token = session.get("csrf_token")
        if not token or token != request.form.get("csrf_token"):
            abort(400, "Invalid or missing security token. Go back, refresh the page and try again.")


@app.before_request
def require_temporary_password_change():
    if (current_user.is_authenticated and current_user.must_change_password
            and request.endpoint not in ("change_password", "logout", "static")):
        flash("Your admin issued a temporary password. Change it to continue.", "warning")
        return redirect(url_for("change_password"))


@app.context_processor
def inject_helpers():
    def csrf_field():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(16)
        return Markup(f'<input type="hidden" name="csrf_token" value="{session["csrf_token"]}">')

    unread = pending = pending_rejoins = 0
    if current_user.is_authenticated:
        if current_user.role == "student":
            unread = Message.query.filter_by(user_id=current_user.id, is_read=False).count()
        else:
            pending_rejoins = RejoinRequest.query.filter_by(status="pending").count()
            pending = (TaskRequest.query.filter_by(status="pending").count()
                       + Resignation.query.filter(Resignation.status == "pending").count()
                       + pending_rejoins)
    return dict(csrf_field=csrf_field, unread=unread, pending=pending,
                pending_rejoins=pending_rejoins)


def role_required(role):
    def decorator(fn):
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            if current_user.role != role:
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def active_student(fn):
    """Fired / resigned students can only see Profile and Messages."""
    @wraps(fn)
    @role_required("student")
    def wrapper(*args, **kwargs):
        if current_user.status in ("fired", "resigned"):
            flash("Your membership is no longer active.", "warning")
            return redirect(url_for("student_messages"))
        return fn(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# Public pages: home, signup, OTP, details, login, logout
# --------------------------------------------------------------------------
@app.route("/")
def home():
    if current_user.is_authenticated:
        return redirect(url_for(f"{current_user.role}_profile"))
    return render_template("home.html")


def signup_view(role):
    if request.method == "POST":
        mobile = request.form.get("mobile", "").strip()
        email = request.form.get("email", "").strip().lower()
        enrol = request.form.get("enrolment_no", "").strip().upper() if role == "student" else None

        errors = []
        if role == "student" and not ENROL_RE.match(enrol or ""):
            errors.append("Enter a valid enrolment number (letters and digits only).")
        if not MOBILE_RE.match(mobile):
            errors.append("Enter a valid 10-digit mobile number.")
        if not EMAIL_RE.match(email):
            errors.append("Enter a valid email address.")
        if role == "admin":
            if not ADMIN_SIGNUP_CODE:
                errors.append("Admin signup is disabled: set ADMIN_SIGNUP_CODE in the .env file.")
            elif not secrets.compare_digest(request.form.get("admin_code", ""), ADMIN_SIGNUP_CODE):
                errors.append("Wrong admin secret code.")
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("signup.html", role=role, form=request.form)

        # find clashes with already-registered accounts
        clash = User.query.filter(User.role == role, User.profile_done.is_(True),
                                  (User.mobile == mobile) | (User.email == email)).first()
        if not clash and role == "student":
            clash = User.query.filter(User.enrolment_no == enrol, User.profile_done.is_(True)).first()
        if clash:
            flash("An account with these details already exists. Please log in.", "danger")
            return render_template("signup.html", role=role, form=request.form)

        # reuse an unfinished signup of the same person, else create one
        match = [User.email == email, User.mobile == mobile]
        if role == "student":
            match.append(User.enrolment_no == enrol)
        user = User.query.filter(User.role == role, User.profile_done.is_(False), or_(*match)).first()
        if user:
            user.mobile, user.email, user.enrolment_no, user.email_verified = mobile, email, enrol, False
        else:
            user = User(role=role, mobile=mobile, email=email, enrolment_no=enrol)
            db.session.add(user)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            flash("These details clash with another unfinished signup. Use your own details.", "danger")
            return render_template("signup.html", role=role, form=request.form)

        ok, msg = issue_otp(user)
        flash(msg, "success" if ok else "danger")
        session["signup_user_id"] = user.id
        session.pop("verified_user_id", None)
        return redirect(url_for(f"{role}_verify"))
    return render_template("signup.html", role=role, form={})


def verify_view(role):
    user = db.session.get(User, session.get("signup_user_id", 0))
    if not user or user.role != role:
        return redirect(url_for(f"{role}_signup"))
    if request.method == "POST":
        if request.form.get("action") == "resend":
            ok, msg = issue_otp(user)
            flash(msg, "success" if ok else "warning")
            return redirect(url_for(f"{role}_verify"))
        otp = Otp.query.filter_by(user_id=user.id).order_by(Otp.id.desc()).first()
        code = request.form.get("otp", "").strip()
        if not otp or otp.expires_at < now():
            flash("OTP expired. Click 'Resend OTP'.", "danger")
        elif otp.attempts >= OTP_MAX_ATTEMPTS:
            flash("Too many wrong attempts. Click 'Resend OTP'.", "danger")
        elif check_password_hash(otp.code_hash, code):
            user.email_verified = True
            Otp.query.filter_by(user_id=user.id).delete()
            db.session.commit()
            session["verified_user_id"] = user.id
            flash("Email verified. Now fill in your details.", "success")
            return redirect(url_for(f"{role}_details"))
        else:
            otp.attempts += 1
            db.session.commit()
            flash("Wrong OTP. Try again.", "danger")
    return render_template("verify.html", role=role, email=user.email)


def details_view(role):
    user = db.session.get(User, session.get("verified_user_id", 0))
    if not user or user.role != role or not user.email_verified:
        return redirect(url_for(f"{role}_signup"))
    if user.profile_done:
        return redirect(url_for("home"))
    if request.method == "POST":
        f = request.form
        name, branch = f.get("name", "").strip(), f.get("branch", "").strip()
        year, residence = f.get("year", ""), f.get("residence", "")
        other_club = f.get("other_club") == "yes"
        club_name = f.get("club_name", "").strip()
        has_backlog = f.get("has_backlog") == "yes"
        backlog_count = f.get("backlog_count", "0").strip()

        errors = []
        if not name or not branch:
            errors.append("Name and branch are required.")
        if year not in ("1st", "2nd", "3rd", "4th"):
            errors.append("Select your current year.")
        if residence not in ("Hosteller", "Day scholar"):
            errors.append("Select hosteller or day scholar.")
        if other_club and not club_name:
            errors.append("Enter the name of the other club.")
        if has_backlog and not (backlog_count.isdigit() and int(backlog_count) > 0):
            errors.append("Enter the number of backlog subjects.")
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template("details.html", role=role, form=f)

        password = make_password()
        user.name, user.branch, user.year, user.residence = name, branch, year, residence
        user.other_club, user.club_name = other_club, club_name if other_club else None
        user.has_backlog = has_backlog
        user.backlog_count = int(backlog_count) if has_backlog else 0
        user.password_hash = generate_password_hash(password)
        user.profile_done = True
        db.session.commit()

        base = os.getenv("BASE_URL", request.host_url.rstrip("/"))
        login_link = f"{base}{url_for(role + '_login')}"
        sent = send_email(user.email, "Your club login details",
                          f"Hello {name},\n\nYour registration is complete.\n\n"
                          f"Username: {user.username}\nPassword: {password}\n"
                          f"Login page: {login_link}\n\nKeep this password safe.")
        session.pop("signup_user_id", None)
        session.pop("verified_user_id", None)
        return render_template("done.html", role=role, sent=sent, email=user.email)
    return render_template("details.html", role=role, form={})


FAILED = {}  # simple in-memory login throttling: key -> (count, first_time)


def login_view(role):
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        key = (request.remote_addr, username.lower())
        count, first = FAILED.get(key, (0, time.time()))
        if time.time() - first > 300:
            count, first = 0, time.time()
        if count >= 5:
            flash("Too many failed attempts. Try again in a few minutes.", "danger")
            return render_template("login.html", role=role)
        if role == "student":
            user = User.query.filter_by(role="student", enrolment_no=username.upper()).first()
        else:
            user = User.query.filter_by(role="admin", mobile=username).first()
        if user and user.profile_done and check_password_hash(user.password_hash, password):
            FAILED.pop(key, None)
            login_user(user)
            if user.must_change_password:
                flash("Your admin issued a temporary password. Change it now to continue.", "warning")
                return redirect(url_for("change_password"))
            return redirect(url_for(f"{role}_profile"))
        FAILED[key] = (count + 1, first)
        flash("Wrong username or password.", "danger")
    return render_template("login.html", role=role)


# ---- forgot password: username -> OTP to registered email -> new password ----
def find_user(role, username):
    username = username.strip()
    if role == "student":
        return User.query.filter_by(role="student", enrolment_no=username.upper(), profile_done=True).first()
    return User.query.filter_by(role="admin", mobile=username, profile_done=True).first()


def forgot_view(role):
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        user = find_user(role, username)
        if user:
            ok, msg = issue_otp(user, "password reset")
            if not ok and "wait" in msg:
                flash(msg, "warning")
        # same answer whether or not the account exists (does not reveal who is registered)
        session["reset_username"] = username
        session.pop("reset_ok_id", None)
        flash("If this account exists, an OTP was sent to its registered email.", "info")
        return redirect(url_for(f"{role}_reset_verify"))
    return render_template("forgot.html", role=role)


def reset_verify_view(role):
    username = session.get("reset_username")
    if not username:
        return redirect(url_for(f"{role}_forgot"))
    user = find_user(role, username)
    if request.method == "POST":
        otp = Otp.query.filter_by(user_id=user.id).order_by(Otp.id.desc()).first() if user else None
        code = request.form.get("otp", "").strip()
        if not otp or otp.expires_at < now() or otp.attempts >= OTP_MAX_ATTEMPTS:
            flash("Wrong or expired OTP. Request a new one.", "danger")
        elif check_password_hash(otp.code_hash, code):
            Otp.query.filter_by(user_id=user.id).delete()
            db.session.commit()
            session["reset_ok_id"] = user.id
            return redirect(url_for(f"{role}_reset_password"))
        else:
            otp.attempts += 1
            db.session.commit()
            flash("Wrong or expired OTP. Request a new one.", "danger")
    return render_template("reset_verify.html", role=role)


def reset_password_view(role):
    user = db.session.get(User, session.get("reset_ok_id", 0))
    if not user or user.role != role:
        return redirect(url_for(f"{role}_forgot"))
    if request.method == "POST":
        pw, pw2 = request.form.get("password", ""), request.form.get("confirm", "")
        if len(pw) < 8:
            flash("Password must be at least 8 characters.", "danger")
        elif pw != pw2:
            flash("The two passwords do not match.", "danger")
        else:
            user.password_hash = generate_password_hash(pw)
            user.must_change_password = False
            db.session.commit()
            session.pop("reset_ok_id", None)
            session.pop("reset_username", None)
            send_email(user.email, "Your club password was changed",
                       "Your password was just changed. If this was not you, contact the admin.")
            flash("Password changed. Log in with your new password.", "success")
            return redirect(url_for(f"{role}_login"))
    return render_template("reset_password.html", role=role)


@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if not check_password_hash(current_user.password_hash, current_password):
            flash("Your current password is incorrect.", "danger")
        elif len(password) < 8:
            flash("New password must be at least 8 characters.", "danger")
        elif password != confirm:
            flash("The new passwords do not match.", "danger")
        elif check_password_hash(current_user.password_hash, password):
            flash("Choose a password different from your current one.", "warning")
        else:
            current_user.password_hash = generate_password_hash(password)
            current_user.must_change_password = False
            db.session.commit()
            send_email(current_user.email, "Your club password was changed",
                       "Your password was just changed. If this was not you, contact the admin.")
            flash("Password changed successfully.", "success")
            return redirect(url_for(f"{current_user.role}_profile"))
    return render_template("change_password.html")


# explicit routes (one pair per role)
for _role in ("student", "admin"):
    app.add_url_rule(f"/{_role}/signup", f"{_role}_signup", lambda r=_role: signup_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/verify", f"{_role}_verify", lambda r=_role: verify_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/details", f"{_role}_details", lambda r=_role: details_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/login", f"{_role}_login", lambda r=_role: login_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/forgot", f"{_role}_forgot", lambda r=_role: forgot_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/reset-verify", f"{_role}_reset_verify", lambda r=_role: reset_verify_view(r), methods=["GET", "POST"])
    app.add_url_rule(f"/{_role}/reset-password", f"{_role}_reset_password", lambda r=_role: reset_password_view(r), methods=["GET", "POST"])


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("home"))


# --------------------------------------------------------------------------
# Student pages
# --------------------------------------------------------------------------
@app.route("/student/profile")
@role_required("student")
def student_profile():
    tasks = Task.query.filter_by(student_id=current_user.id).all()
    tasks_total = len(tasks)
    tasks_done = sum(task.status == "done" for task in tasks)
    task_progress = round(tasks_done * 100 / tasks_total) if tasks_total else 0
    attendance = Attendance.query.filter_by(student_id=current_user.id).all()
    attendance_days = [record for record in attendance if record.status in ("present", "absent")]
    attendance_present = sum(record.status == "present" for record in attendance_days)
    attendance_percent = round(attendance_present * 100 / len(attendance_days)) if attendance_days else 0
    return render_template("profile.html", u=current_user, tasks_total=tasks_total,
                           tasks_done=tasks_done, task_progress=task_progress,
                           attendance_days=len(attendance_days),
                           attendance_present=attendance_present,
                           attendance_percent=attendance_percent)


@app.route("/student/activity")
@active_student
def student_activity():
    tasks = (Task.query.filter_by(student_id=current_user.id, status="done")
             .order_by(Task.completed_at.desc()).all())
    return render_template("student_activity.html", tasks=tasks)


@app.route("/student/work")
@active_student
def student_work():
    tasks = (Task.query.filter(Task.student_id == current_user.id, Task.status != "done")
             .order_by(Task.deadline).all())
    return render_template("student_work.html", tasks=tasks, today=now().date())


@app.route("/student/task/<int:task_id>/done", methods=["POST"])
@active_student
def task_done(task_id):
    task = Task.query.filter_by(id=task_id, student_id=current_user.id).first_or_404()
    if task.status != "assigned":
        flash("This task already has a pending request.", "warning")
        return redirect(url_for("student_work"))
    task.status = "done_pending"
    db.session.add(TaskRequest(task_id=task.id, student_id=current_user.id, kind="done"))
    db.session.commit()
    flash("Sent to the admin for approval.", "success")
    return redirect(url_for("student_work"))


@app.route("/student/task/<int:task_id>/extension", methods=["POST"])
@active_student
def task_extension(task_id):
    task = Task.query.filter_by(id=task_id, student_id=current_user.id).first_or_404()
    new_date = parse_date(request.form.get("new_deadline"))
    reason = request.form.get("reason", "").strip()
    if task.status != "assigned":
        flash("This task already has a pending request.", "warning")
    elif not new_date or not reason or (task.deadline and new_date <= task.deadline):
        flash("Give a reason and a new deadline later than the current one.", "danger")
    else:
        task.status = "extension_pending"
        db.session.add(TaskRequest(task_id=task.id, student_id=current_user.id, kind="extension",
                                   reason=reason, requested_deadline=new_date))
        db.session.commit()
        flash("Extension request sent to the admin.", "success")
    return redirect(url_for("student_work"))


@app.route("/student/messages")
@role_required("student")
def student_messages():
    msgs = Message.query.filter_by(user_id=current_user.id).order_by(Message.created_at.desc()).all()
    view = [(m.text, m.created_at, m.is_read) for m in msgs]  # read state before marking
    Message.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    return render_template("messages.html", msgs=view)


@app.route("/student/resign", methods=["GET", "POST"])
@active_student
def student_resign():
    existing = (Resignation.query.filter_by(student_id=current_user.id)
                .order_by(Resignation.id.desc()).first())
    if request.method == "POST":
        reason = request.form.get("reason", "").strip()
        if existing and existing.status in ("pending", "waiting"):
            flash("You have already applied.", "warning")
        elif not reason:
            flash("Please write your reason.", "danger")
        else:
            db.session.add(Resignation(student_id=current_user.id, reason=reason))
            db.session.commit()
            flash("Your resignation request was sent to the admin.", "success")
        return redirect(url_for("student_resign"))
    return render_template("student_resign.html", existing=existing)


@app.route("/student/rejoin", methods=["GET", "POST"])
@role_required("student")
def student_rejoin():
    if current_user.status != "resigned":
        flash("Only resigned students can request to rejoin.", "info")
        return redirect(url_for("student_profile"))
    existing = (RejoinRequest.query.filter_by(student_id=current_user.id, status="pending")
                .order_by(RejoinRequest.created_at.desc()).first())
    if request.method == "POST":
        reason = request.form.get("reason", "").strip()
        if existing:
            flash("Your rejoin request is already waiting for admin review.", "warning")
        elif not reason or len(reason) > 2000:
            flash("Please enter a reason (up to 2,000 characters).", "danger")
        else:
            db.session.add(RejoinRequest(student_id=current_user.id, reason=reason))
            db.session.commit()
            flash("Your request was sent to the admin for approval.", "success")
        return redirect(url_for("student_rejoin"))
    return render_template("student_rejoin.html", existing=existing)


@app.route("/research")
@login_required
def research_library():
    if current_user.role == "student" and current_user.status in ("fired", "resigned"):
        flash("Your membership is no longer active.", "warning")
        return redirect(url_for("student_messages"))
    papers = Research.query.order_by(Research.created_at.desc()).limit(200).all()
    return render_template("research_library.html", papers=papers)


@app.route("/student/research/upload", methods=["GET", "POST"])
@active_student
def research_upload():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        upload = request.files.get("research_pdf")
        errors = []
        if not title or len(title) > 200:
            errors.append("Enter a title (up to 200 characters).")
        if not description or len(description) > 5000:
            errors.append("Enter a description (up to 5,000 characters).")
        safe_name = secure_filename(upload.filename or "") if upload else ""
        if not safe_name or not safe_name.lower().endswith(".pdf"):
            errors.append("Choose a PDF file to upload.")
        elif b"%PDF-" not in upload.stream.read(1024):
            errors.append("This file does not appear to be a valid PDF.")
            upload.stream.seek(0)
        else:
            upload.stream.seek(0)
        if errors:
            for error in errors:
                flash(error, "danger")
            return render_template("research_upload.html", title=title, description=description)

        stored_name = secrets.token_hex(20) + ".pdf"
        upload_folder = app.config["RESEARCH_UPLOAD_FOLDER"]
        os.makedirs(upload_folder, exist_ok=True)
        upload.save(os.path.join(upload_folder, stored_name))
        paper = Research(student_id=current_user.id, title=title, description=description,
                         original_filename=safe_name, stored_filename=stored_name)
        db.session.add(paper)
        db.session.commit()
        flash("Your research PDF is now available in the research library.", "success")
        return redirect(url_for("research_library"))
    return render_template("research_upload.html", title="", description="")


@app.route("/research/<int:research_id>/pdf")
@login_required
def research_pdf(research_id):
    if current_user.role == "student" and current_user.status in ("fired", "resigned"):
        abort(403)
    paper = db.session.get(Research, research_id)
    if not paper:
        abort(404)
    response = send_from_directory(app.config["RESEARCH_UPLOAD_FOLDER"], paper.stored_filename,
                                   mimetype="application/pdf", as_attachment=False,
                                   download_name=paper.original_filename)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# --------------------------------------------------------------------------
# Admin pages
# --------------------------------------------------------------------------
@app.route("/admin/profile")
@role_required("admin")
def admin_profile():
    active_students = User.query.filter_by(role="student", profile_done=True, status="active").count()
    waiting_students = User.query.filter_by(role="student", profile_done=True, status="waiting").count()
    pending_requests = TaskRequest.query.filter_by(status="pending").count()
    pending_resignations = Resignation.query.filter_by(status="pending").count()
    pending_rejoins = RejoinRequest.query.filter_by(status="pending").count()
    open_tasks = Task.query.filter(Task.status != "done").count()
    return render_template("profile.html", u=current_user, active_students=active_students,
                           waiting_students=waiting_students, pending_requests=pending_requests,
                           pending_resignations=pending_resignations, pending_rejoins=pending_rejoins,
                           open_tasks=open_tasks)


@app.route("/admin/attendance", methods=["GET", "POST"])
@role_required("admin")
def admin_attendance():
    attendance_date = parse_date(request.values.get("attendance_date") or request.args.get("date")) or now().date()
    students = (User.query.filter(User.role == "student", User.profile_done.is_(True),
                                  User.status.in_(("active", "waiting")))
                .order_by(User.name).all())
    if request.method == "POST":
        for student in students:
            status = request.form.get(f"status_{student.id}", "")
            if status not in ("present", "absent", "classoff"):
                continue
            record = Attendance.query.filter_by(student_id=student.id,
                                                attendance_date=attendance_date).first()
            if record:
                record.status = status
                record.marked_by = current_user.id
            else:
                db.session.add(Attendance(student_id=student.id, attendance_date=attendance_date,
                                          status=status, marked_by=current_user.id))
        db.session.commit()
        flash(f"Attendance saved for {attendance_date:%d %b %Y}.", "success")
        return redirect(url_for("admin_attendance", date=attendance_date.isoformat()))

    records = Attendance.query.filter_by(attendance_date=attendance_date).all()
    marked = {record.student_id: record.status for record in records}
    return render_template("admin_attendance.html", students=students,
                           attendance_date=attendance_date, marked=marked)


@app.route("/admin/students")
@role_required("admin")
def admin_students():
    students = (User.query.filter_by(role="student", profile_done=True)
                .order_by(User.created_at.desc()).all())
    return render_template("admin_students.html", students=students)


@app.route("/admin/student/<int:sid>/reset-password", methods=["POST"])
@role_required("admin")
def admin_reset_student_password(sid):
    student = User.query.filter_by(id=sid, role="student", profile_done=True).first_or_404()
    temporary_password = make_password(length=14)
    student.password_hash = generate_password_hash(temporary_password)
    student.must_change_password = True
    notify(student.id, "An admin reset your password. Sign in with the temporary password they gave you, then change it immediately.")
    db.session.commit()

    response = make_response(render_template("admin_reset_result.html", student=student,
                                             temporary_password=temporary_password))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/admin/student/<int:sid>/fire", methods=["POST"])
@role_required("admin")
def admin_fire(sid):
    s = User.query.filter_by(id=sid, role="student").first_or_404()
    s.status = "fired"
    notify(s.id, "You have been removed from the club by the admin.")
    db.session.commit()
    flash(f"{s.name} was removed from the club.", "info")
    return redirect(url_for("admin_students"))


@app.route("/admin/student/<int:sid>/call", methods=["POST"])
@role_required("admin")
def admin_call(sid):
    s = User.query.filter_by(id=sid, role="student").first_or_404()
    note = request.form.get("note", "").strip()
    notify(s.id, "The admin has called you to meet." + (f" Note: {note}" if note else ""))
    db.session.commit()
    flash(f"{s.name} was called to meet you.", "success")
    return redirect(url_for("admin_students"))


@app.route("/admin/assign")
@role_required("admin")
def admin_assign():
    students = (User.query.filter(User.role == "student", User.profile_done.is_(True),
                                  User.status.in_(("active", "waiting"))).order_by(User.name).all())
    return render_template("admin_assign.html", students=students)


@app.route("/admin/assign/<int:sid>", methods=["GET", "POST"])
@role_required("admin")
def admin_assign_form(sid):
    s = User.query.filter_by(id=sid, role="student").first_or_404()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        deadline = parse_date(request.form.get("deadline"))
        if not title or not deadline:
            flash("Title and a deadline are required.", "danger")
        else:
            db.session.add(Task(student_id=s.id, title=title, deadline=deadline,
                                description=request.form.get("description", "").strip()))
            notify(s.id, f"New work assigned: {title} (deadline {deadline:%d %b %Y}).")
            db.session.commit()
            flash(f"Work assigned to {s.name}.", "success")
            return redirect(url_for("admin_assign"))
    return render_template("admin_assign_form.html", s=s, today=now().date())


@app.route("/admin/messages")
@role_required("admin")
def admin_messages():
    pending = TaskRequest.query.filter_by(status="pending").order_by(TaskRequest.created_at).all()
    history = (TaskRequest.query.filter(TaskRequest.status != "pending")
               .order_by(TaskRequest.id.desc()).limit(20).all())
    return render_template("admin_messages.html", pending=pending, history=history)


@app.route("/admin/request/<int:rid>/<decision>", methods=["POST"])
@role_required("admin")
def admin_request_decide(rid, decision):
    if decision not in ("approve", "reject"):
        abort(404)
    r = TaskRequest.query.filter_by(id=rid, status="pending").first_or_404()
    t = r.task
    if decision == "approve":
        r.status = "approved"
        if r.kind == "done":
            t.status, t.completed_at = "done", now()
            notify(r.student_id, f"Your work '{t.title}' was approved as done.")
        else:
            t.status, t.deadline = "assigned", r.requested_deadline
            notify(r.student_id, f"Deadline extension approved for '{t.title}'. New deadline: {t.deadline:%d %b %Y}.")
    else:
        r.status, t.status = "rejected", "assigned"
        what = "completion" if r.kind == "done" else "deadline extension"
        notify(r.student_id, f"Your {what} request for '{t.title}' was rejected.")
    db.session.commit()
    flash("Decision saved and the student was notified.", "success")
    return redirect(url_for("admin_messages"))


@app.route("/admin/resignations")
@role_required("admin")
def admin_resignations():
    items = Resignation.query.order_by(Resignation.created_at.desc()).all()
    return render_template("admin_resignations.html", items=items)


@app.route("/admin/resignation/<int:rid>/<decision>", methods=["POST"])
@role_required("admin")
def admin_resignation_decide(rid, decision):
    if decision not in ("approve", "wait"):
        abort(404)
    r = Resignation.query.filter(Resignation.id == rid,
                                 Resignation.status.in_(("pending", "waiting"))).first_or_404()
    if decision == "approve":
        r.status, r.student.status = "approved", "resigned"
        notify(r.student_id, "Your resignation was approved. Thank you for your time in the club.")
    else:
        r.status, r.student.status = "waiting", "waiting"
        notify(r.student_id, "Your resignation is on hold (waiting). The admin will contact you.")
    db.session.commit()
    flash("Decision saved and the student was notified.", "success")
    return redirect(url_for("admin_resignations"))


@app.route("/admin/rejoin-requests")
@role_required("admin")
def admin_rejoin_requests():
    items = (RejoinRequest.query.filter_by(status="pending")
             .order_by(RejoinRequest.created_at.asc()).all())
    return render_template("admin_rejoin_requests.html", items=items)


@app.route("/admin/rejoin/<int:rid>/call", methods=["POST"])
@role_required("admin")
def admin_rejoin_call(rid):
    item = RejoinRequest.query.filter_by(id=rid, status="pending").first_or_404()
    note = request.form.get("note", "").strip()
    notify(item.student_id, "The admin would like to speak with you about your rejoin request."
           + (f" Note: {note}" if note else ""))
    db.session.commit()
    flash(f"A meeting request was sent to {item.student.name}. The rejoin request remains pending.", "success")
    return redirect(url_for("admin_rejoin_requests"))


@app.route("/admin/rejoin/<int:rid>/approve", methods=["POST"])
@role_required("admin")
def admin_rejoin_approve(rid):
    item = RejoinRequest.query.filter_by(id=rid, status="pending").first_or_404()
    if item.student.status != "resigned":
        flash("This student is no longer marked as resigned, so the request cannot be approved as a rejoin.", "warning")
        return redirect(url_for("admin_rejoin_requests"))
    item.status = "approved"
    item.reviewed_at = now()
    item.reviewed_by = current_user.id
    item.student.status = "active"
    notify(item.student_id, "Your request to rejoin the club was approved. Welcome back.")
    db.session.commit()
    flash(f"{item.student.name} was approved to rejoin.", "success")
    return redirect(url_for("admin_rejoin_requests"))


# --------------------------------------------------------------------------
# HTML templates (kept in this file so you only need ONE file)
# --------------------------------------------------------------------------
BASE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Club Portal{% endblock %}</title>
<link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
<style>
  :root { --ink:#172554; --accent:#2563eb; --paper:#f3f6fc; --muted:#718096; }
  body { background:var(--paper); color:var(--ink); font-family:Inter,"Segoe UI",system-ui,sans-serif; }
  .topbar { background:#fff; color:var(--ink); border-bottom:1px solid #e6ebf4; }
  .topbar .brand { font-weight:750; letter-spacing:-.3px; }
  .btn-accent { background:var(--accent); border-color:var(--accent); color:#fff; }
  .btn-accent:hover { background:#1d4ed8; border-color:#1d4ed8; color:#fff; }
  .panel { background:#fff; border:1px solid #e4eaf3; border-radius:18px; padding:1.5rem; box-shadow:0 12px 32px rgba(23,37,84,.05); }
  .offcanvas { background:#172554; color:#fff; width:260px; }
  .offcanvas .nav-link { color:#d5def4; padding:.6rem .5rem; border-radius:8px; }
  .offcanvas .nav-link:hover { background:#26386b; color:#fff; }
  .table-responsive { background:#fff; border:1px solid #e4eaf3; border-radius:14px; }
  .auth-page { min-height:100vh; background:radial-gradient(circle at 12% 5%,#e2eaff 0,transparent 30%),#f4f7fc; }
  .auth-page .topbar { display:none; }
  .auth-container { max-width:1120px!important; min-height:100vh; display:flex; align-items:center; padding-top:2rem!important; padding-bottom:2rem!important; }
  .auth-shell { width:100%; min-height:650px; display:grid; grid-template-columns: .94fr 1.06fr; overflow:hidden; background:#fff; border:1px solid rgba(221,230,244,.9); border-radius:28px; box-shadow:0 28px 80px rgba(33,58,112,.13); }
  .brand-panel { position:relative; isolation:isolate; overflow:hidden; display:flex; flex-direction:column; justify-content:space-between; padding:clamp(2rem,4vw,3.5rem); color:#fff; background:linear-gradient(145deg,#173a83 0%,#2563eb 58%,#6558e8 100%); }
  .brand-panel:before,.brand-panel:after { content:""; position:absolute; z-index:-1; border:1px solid rgba(255,255,255,.12); border-radius:50%; }
  .brand-panel:before { width:390px; height:390px; right:-170px; top:12%; box-shadow:0 0 0 38px rgba(255,255,255,.035),0 0 0 78px rgba(255,255,255,.025); }
  .brand-panel:after { width:250px; height:250px; left:-135px; bottom:9%; background:rgba(255,255,255,.045); }
  .brand-lockup { display:flex; align-items:center; gap:.75rem; font-size:1.15rem; font-weight:750; letter-spacing:-.3px; }
  .brand-mark { display:grid; place-items:center; width:40px; height:40px; border-radius:13px; background:rgba(255,255,255,.16); font-size:1.35rem; }
  .brand-copy { max-width:390px; padding:2rem 0; }
  .brand-eyebrow { margin-bottom:1rem; color:#dbeafe; font-size:.74rem; font-weight:750; letter-spacing:.16em; text-transform:uppercase; }
  .brand-copy h1 { max-width:380px; margin:0 0 1rem; font-size:clamp(2.2rem,4vw,3.45rem); font-weight:760; letter-spacing:-.055em; line-height:1.05; }
  .brand-copy p { max-width:360px; margin:0; color:rgba(239,246,255,.82); font-size:1.02rem; line-height:1.7; }
  .brand-benefit { display:flex; align-items:center; gap:.7rem; margin-top:1.8rem; color:#f8fbff; font-size:.92rem; }
  .benefit-icon { display:grid; place-items:center; width:30px; height:30px; border-radius:10px; background:rgba(255,255,255,.15); }
  .brand-foot { color:rgba(239,246,255,.68); font-size:.82rem; }
  .form-panel { display:flex; flex-direction:column; justify-content:center; padding:clamp(2rem,5vw,4.5rem); }
  .form-head { margin-bottom:1.7rem; }
  .form-head h2 { margin:0 0 .55rem; color:#172554; font-size:1.85rem; font-weight:750; letter-spacing:-.045em; }
  .form-head p { margin:0; color:var(--muted); line-height:1.6; }
  .auth-tabs { display:grid; grid-template-columns:1fr 1fr; gap:.35rem; padding:.32rem; margin-bottom:1.5rem; border:1px solid #e7edf6; border-radius:13px; background:#f5f7fb; }
  .auth-tab { display:block; padding:.66rem .8rem; border-radius:10px; color:#68758d; text-align:center; text-decoration:none; font-size:.9rem; font-weight:650; }
  .auth-tab:hover { color:#1d4ed8; }
  .auth-tab.active { color:#1d4ed8; background:#fff; box-shadow:0 2px 8px rgba(23,37,84,.09); }
  .auth-form .form-label { margin-bottom:.45rem; color:#344264; font-size:.86rem; font-weight:650; }
  .auth-form .form-control,.auth-form .form-select { min-height:48px; border:1px solid #dfe6f1; border-radius:11px; padding:.7rem .9rem; color:#172554; background-color:#fff; }
  .auth-form .form-control::placeholder { color:#a0abc0; }
  .auth-form .form-control:focus,.auth-form .form-select:focus { border-color:#7ba5ff; box-shadow:0 0 0 .22rem rgba(37,99,235,.12); }
  .auth-form .form-text { color:#8994a8; font-size:.78rem; }
  .auth-primary { min-height:49px; border:0; border-radius:11px; background:#2563eb; color:#fff; font-weight:700; box-shadow:0 8px 18px rgba(37,99,235,.2); }
  .auth-primary:hover { background:#1d4ed8; color:#fff; }
  .auth-links { color:#77839a; font-size:.88rem; }
  .auth-links a,.auth-text-link { color:#2563eb; font-weight:650; text-decoration:none; }
  .auth-links a:hover,.auth-text-link:hover { text-decoration:underline; }
  .auth-secure { display:flex; justify-content:center; align-items:center; gap:.45rem; margin-top:1.2rem; color:#7e8ba2; font-size:.78rem; }
  .auth-caption { margin:1.15rem 0 0; color:#99a3b5; font-size:.76rem; line-height:1.5; text-align:center; }
  .auth-role-card { height:100%; padding:1.2rem; border:1px solid #e5ebf4; border-radius:15px; background:#fff; }
  .auth-role-card h3 { margin:0 0 .35rem; font-size:1rem; font-weight:730; }
  .auth-role-card p { min-height:2.5rem; margin:0 0 1rem; color:#7a869b; font-size:.82rem; line-height:1.5; }
  .auth-notice { padding:.8rem .9rem; border:1px solid #e2eaf7; border-radius:11px; background:#f7f9fd; color:#65728a; font-size:.85rem; }
  .auth-code { letter-spacing:.3em; text-align:center; font-size:1.2rem!important; font-weight:700; }
  @media(max-width:767.98px) {
    .auth-container { min-height:100vh; padding:1rem!important; }
    .auth-shell { min-height:0; grid-template-columns:1fr; border-radius:22px; }
    .brand-panel { min-height:250px; padding:1.6rem 1.7rem; }
    .brand-copy { padding:1.4rem 0 .7rem; }
    .brand-copy h1 { max-width:520px; font-size:2.2rem; }
    .brand-copy p,.brand-benefit,.brand-foot { display:none; }
    .form-panel { padding:1.7rem; }
  }
  :root { --ink:#effff5; --accent:#45f28a; --paper:#050807; --muted:#a4b6aa; --glow:rgba(69,242,138,.16); }
  body { min-height:100vh; color:#effff5; background:radial-gradient(ellipse at 12% 8%,rgba(35,118,72,.2),transparent 32%),radial-gradient(ellipse at 88% 86%,rgba(25,94,67,.16),transparent 35%),#050807; }
  h1,h2,h3,h4,h5,h6,dt { color:#f2fff6; }
  .text-muted,.text-secondary { color:#9eafa4!important; }
  .topbar { color:#effff5; background:rgba(8,14,11,.86); border-bottom:1px solid rgba(108,255,165,.14); box-shadow:0 8px 32px rgba(0,0,0,.24); backdrop-filter:blur(18px); }
  .topbar .brand { color:#f3fff7; }
  .btn-accent { background:#45f28a; border-color:#45f28a; color:#041008; box-shadow:0 0 22px rgba(69,242,138,.18); }
  .btn-accent:hover { background:#6dffa5; border-color:#6dffa5; color:#031008; box-shadow:0 0 26px rgba(69,242,138,.34); transform:translateY(-1px); }
  .btn-outline-primary { --bs-btn-color:#7cffaa; --bs-btn-border-color:rgba(105,255,160,.45); --bs-btn-hover-color:#041008; --bs-btn-hover-bg:#45f28a; --bs-btn-hover-border-color:#45f28a; }
  .btn-outline-light { --bs-btn-color:#eafff0; --bs-btn-border-color:rgba(220,255,232,.35); --bs-btn-hover-color:#041008; --bs-btn-hover-bg:#45f28a; --bs-btn-hover-border-color:#45f28a; }
  .btn-outline-dark { --bs-btn-color:#c8f6d6; --bs-btn-border-color:rgba(105,255,160,.35); --bs-btn-hover-color:#041008; --bs-btn-hover-bg:#45f28a; --bs-btn-hover-border-color:#45f28a; }
  .btn-outline-danger { --bs-btn-color:#ff9a9a; --bs-btn-border-color:rgba(255,120,120,.4); --bs-btn-hover-color:#160606; }
  .btn-link { color:#75f5a1; }
  .panel { color:#edf9f0; background:linear-gradient(145deg,rgba(16,27,21,.94),rgba(9,16,12,.96)); border:1px solid rgba(111,255,163,.15); border-radius:18px; box-shadow:0 12px 38px rgba(0,0,0,.3),0 0 24px rgba(51,215,116,.045); backdrop-filter:blur(14px); }
  .panel:hover { border-color:rgba(111,255,163,.25); box-shadow:0 16px 42px rgba(0,0,0,.34),0 0 30px rgba(51,215,116,.075); }
  .offcanvas { color:#effff5; background:rgba(7,13,10,.97); border-right:1px solid rgba(111,255,163,.18); box-shadow:16px 0 50px rgba(0,0,0,.45); backdrop-filter:blur(20px); }
  .offcanvas .nav-link { color:#c5d9cb; }
  .offcanvas .nav-link:hover { color:#8affae; background:rgba(69,242,138,.1); }
  .table-responsive { overflow-x:auto; overflow-y:hidden; color:#effff5; background:linear-gradient(145deg,rgba(15,25,19,.96),rgba(8,14,11,.98)); border:1px solid rgba(111,255,163,.16); border-radius:16px; box-shadow:0 14px 40px rgba(0,0,0,.28),0 0 25px rgba(51,215,116,.045); }
  .table { --bs-table-bg:transparent; --bs-table-color:#e9f5ec; --bs-table-border-color:rgba(170,225,184,.12); --bs-table-hover-color:#f5fff7; --bs-table-hover-bg:rgba(69,242,138,.055); color:#e9f5ec; margin-bottom:0; }
  .table thead th { color:#91f6ae; background:rgba(69,242,138,.055); border-bottom-color:rgba(111,255,163,.2); font-size:.78rem; font-weight:700; letter-spacing:.035em; }
  .table tbody td { color:#e2eee5; background:transparent; }
  .table > :not(caption) > * > * { padding:.9rem .85rem; }
  .form-control,.form-select { color:#effff5; color-scheme:dark; background-color:rgba(9,16,12,.92); border-color:rgba(151,202,164,.22); }
  .form-control::placeholder { color:#82958a; }
  .form-control:focus,.form-select:focus { color:#fff; background-color:#0b1510; border-color:#45f28a; box-shadow:0 0 0 .22rem rgba(69,242,138,.13),0 0 20px rgba(69,242,138,.1); }
  .form-check-input { background-color:#101b14; border-color:rgba(151,202,164,.35); }
  .form-check-input:checked { background-color:#45f28a; border-color:#45f28a; }
  .form-label { color:#dceee1; }
  .alert { color:#eaf7ed; background:rgba(15,26,19,.92); border-radius:12px; backdrop-filter:blur(12px); }
  .alert-success { color:#a4ffc0; border-color:rgba(69,242,138,.35); }
  .alert-info { color:#a9e2ff; border-color:rgba(100,200,255,.3); }
  .alert-warning { color:#ffe6a7; border-color:rgba(255,207,102,.35); }
  .alert-danger { color:#ffb1b1; border-color:rgba(255,120,120,.35); }
  .auth-page { background:radial-gradient(ellipse at 10% 12%,rgba(43,154,83,.21),transparent 33%),radial-gradient(ellipse at 90% 88%,rgba(34,116,75,.16),transparent 36%),#050807; }
  .auth-container { background:transparent; }
  .auth-shell { background:linear-gradient(145deg,rgba(13,21,16,.97),rgba(7,12,9,.98)); border-color:rgba(111,255,163,.17); box-shadow:0 30px 90px rgba(0,0,0,.58),0 0 60px rgba(48,222,111,.09); }
  .brand-panel { background:radial-gradient(ellipse at 18% 18%,rgba(62,240,130,.14),transparent 38%),linear-gradient(145deg,#0b1510 0%,#09100c 56%,#101c14 100%); }
  .brand-panel:before { width:390px; height:390px; right:-115px; top:8%; border:0; background:radial-gradient(circle,rgba(68,255,139,.3),rgba(45,212,113,.12) 40%,transparent 72%); filter:blur(28px); opacity:.85; box-shadow:none; }
  .brand-panel:after { width:300px; height:300px; left:-150px; bottom:1%; border:0; background:radial-gradient(circle,rgba(67,227,128,.19),transparent 70%); filter:blur(34px); }
  .brand-mark { color:#a5ffc0; background:rgba(82,255,146,.12); box-shadow:0 0 28px rgba(69,242,138,.12); }
  .brand-eyebrow { color:#8bf5ac; }
  .brand-copy p,.brand-foot { color:rgba(226,248,232,.68); }
  .benefit-icon { color:#9dffb8; background:rgba(82,255,146,.12); }
  .form-panel { color:#edf9f0; background:linear-gradient(145deg,rgba(14,22,17,.88),rgba(8,13,10,.8)); }
  .form-head h2 { color:#f2fff6; }
  .form-head p { color:#a5b7aa; }
  .auth-tabs { border-color:rgba(151,202,164,.14); background:rgba(3,8,5,.62); }
  .auth-tab { color:#a0b1a4; }
  .auth-tab:hover,.auth-tab.active { color:#9bffb7; }
  .auth-tab.active { background:rgba(69,242,138,.09); box-shadow:inset 0 0 0 1px rgba(69,242,138,.19),0 0 18px rgba(69,242,138,.08); }
  .auth-form .form-label { color:#d9ebde; }
  .auth-form .form-control,.auth-form .form-select { color:#f2fff6; background-color:rgba(7,14,10,.88); border-color:rgba(151,202,164,.22); }
  .auth-form .form-control::placeholder { color:#82958a; }
  .auth-form .form-control:focus,.auth-form .form-select:focus { border-color:#45f28a; box-shadow:0 0 0 .22rem rgba(69,242,138,.13),0 0 20px rgba(69,242,138,.1); }
  .auth-form .form-text { color:#91a498; }
  .auth-primary { color:#031008; background:#45f28a; box-shadow:0 0 24px rgba(69,242,138,.22),0 8px 24px rgba(0,0,0,.3); }
  .auth-primary:hover { color:#031008; background:#70ffa5; box-shadow:0 0 34px rgba(69,242,138,.36),0 8px 24px rgba(0,0,0,.3); transform:translateY(-1px); }
  .auth-links,.auth-caption,.auth-secure { color:#98aa9d; }
  .auth-links a,.auth-text-link { color:#7bffa6; }
  .auth-role-card { color:#effff5; background:linear-gradient(145deg,rgba(16,28,20,.9),rgba(8,15,11,.96)); border-color:rgba(111,255,163,.17); box-shadow:inset 0 0 25px rgba(69,242,138,.025); }
  .auth-role-card p { color:#9eafa3; }
  .auth-notice { color:#c9dfcf; background:rgba(69,242,138,.055); border-color:rgba(111,255,163,.18); }
  .auth-secure span { color:#8cffad; }
  .topbar,main.container { transform-origin:left center; transition:transform .3s ease-in-out,filter .3s ease-in-out,border-radius .3s ease-in-out; }
  .offcanvas { transition:transform .3s ease-in-out; }
  body.menu-open { overflow-x:hidden; }
  body.menu-open .topbar,body.menu-open main.container { transform:translateX(245px) scaleX(.94); border-radius:22px; filter:blur(3px) brightness(.56); }
  .profile-heading { display:flex; justify-content:space-between; align-items:center; gap:1rem; margin-bottom:1.25rem; }
  .profile-heading h1 { margin:0 0 .35rem; font-size:clamp(1.6rem,3vw,2.15rem); font-weight:760; letter-spacing:-.045em; }
  .profile-heading p { margin:0; color:#9eafa4; }
  .profile-card { padding:1.35rem; border:1px solid rgba(111,255,163,.16); border-radius:18px; background:linear-gradient(145deg,rgba(16,27,21,.94),rgba(8,14,11,.98)); box-shadow:0 14px 38px rgba(0,0,0,.27),0 0 26px rgba(51,215,116,.045); backdrop-filter:blur(14px); }
  .profile-card-title { display:flex; justify-content:space-between; align-items:center; gap:.8rem; margin-bottom:1rem; }
  .profile-card-title h2 { margin:0; font-size:1rem; font-weight:720; }
  .profile-card-title p { margin:.3rem 0 0; color:#95a79b; font-size:.82rem; }
  .profile-capsules { display:grid; grid-template-columns:repeat(auto-fit,minmax(155px,1fr)); gap:.7rem; }
  .profile-capsule { min-width:0; padding:.85rem .95rem; border:1px solid rgba(151,202,164,.13); border-radius:14px; background:linear-gradient(135deg,rgba(24,39,29,.74),rgba(11,19,14,.9)); }
  .profile-capsule span { display:block; overflow:hidden; color:#92a69a; font-size:.72rem; font-weight:650; letter-spacing:.07em; text-overflow:ellipsis; text-transform:uppercase; white-space:nowrap; }
  .profile-capsule strong { display:block; overflow-wrap:anywhere; margin-top:.35rem; color:#effff4; font-size:.95rem; font-weight:650; }
  .profile-columns { display:grid; grid-template-columns:minmax(0,1.2fr) minmax(280px,.8fr); gap:1rem; align-items:start; }
  .profile-stack { display:grid; gap:1rem; }
  .profile-metric { display:flex; align-items:center; gap:1.1rem; }
  .progress-donut { flex:0 0 118px; display:grid; place-items:center; width:118px; height:118px; border-radius:50%; background:conic-gradient(#45f28a var(--progress),rgba(151,202,164,.13) 0); box-shadow:0 0 28px rgba(69,242,138,.14); }
  .progress-donut-inner { display:grid; place-content:center; width:91px; height:91px; border:1px solid rgba(151,202,164,.12); border-radius:50%; background:#0b120d; text-align:center; }
  .progress-donut-inner strong { color:#effff5; font-size:1.45rem; line-height:1.1; }
  .progress-donut-inner span { color:#92a69a; font-size:.68rem; text-transform:uppercase; }
  .metric-copy h3 { margin:0 0 .35rem; font-size:.98rem; font-weight:700; }
  .metric-copy p { margin:0; color:#9eafa4; font-size:.83rem; line-height:1.5; }
  .metric-number { color:#a0ffba; font-size:1.55rem; font-weight:750; letter-spacing:-.04em; }
  .attendance-track { height:11px; overflow:hidden; margin:.9rem 0 .55rem; border:1px solid rgba(151,202,164,.12); border-radius:99px; background:rgba(151,202,164,.1); }
  .attendance-fill { height:100%; border-radius:inherit; background:linear-gradient(90deg,#28cc70,#91ffb1); box-shadow:0 0 18px rgba(69,242,138,.38); transition:width .7s ease; }
  .profile-stat-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:.8rem; margin-bottom:1rem; }
  .profile-stat { padding:1rem; border:1px solid rgba(111,255,163,.16); border-radius:16px; background:linear-gradient(145deg,rgba(17,30,21,.92),rgba(8,14,11,.97)); box-shadow:0 0 26px rgba(51,215,116,.045); }
  .profile-stat span { display:block; color:#98aa9d; font-size:.76rem; }
  .profile-stat strong { display:block; margin-top:.35rem; color:#a0ffba; font-size:1.6rem; line-height:1; }
  .profile-actions { display:grid; grid-template-columns:repeat(auto-fit,minmax(165px,1fr)); gap:.7rem; }
  .profile-action { display:flex; align-items:center; justify-content:space-between; gap:.7rem; padding:.95rem 1rem; border:1px solid rgba(111,255,163,.16); border-radius:14px; color:#eaffef; background:rgba(69,242,138,.045); text-decoration:none; transition:transform .18s ease,border-color .18s ease,background .18s ease; }
  .profile-action:hover { transform:translateY(-2px); color:#a0ffba; border-color:rgba(111,255,163,.4); background:rgba(69,242,138,.085); }
  .profile-action span:last-child { color:#7cffaa; font-size:1.1rem; }
  .research-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr)); gap:1rem; }
  .research-card { display:flex; flex-direction:column; min-width:0; }
  .research-file-mark { display:grid; place-items:center; width:46px; height:46px; margin-bottom:1rem; border:1px solid rgba(111,255,163,.24); border-radius:14px; color:#9affb8; background:rgba(69,242,138,.09); font-size:.76rem; font-weight:800; letter-spacing:.05em; box-shadow:0 0 22px rgba(69,242,138,.1); }
  .research-card h2 { margin:0 0 .65rem; font-size:1.15rem; font-weight:730; line-height:1.35; }
  .research-description { flex:1; color:#cfddd2; font-size:.9rem; line-height:1.65; white-space:pre-wrap; overflow-wrap:anywhere; }
  .research-meta { display:flex; flex-wrap:wrap; gap:.4rem .8rem; margin-top:.3rem; color:#96aa9b; font-size:.76rem; }
  .research-file-name { overflow:hidden; margin-top:.7rem; color:#83eaa2; font-size:.78rem; text-overflow:ellipsis; white-space:nowrap; }
  .auth-form textarea.form-control { min-height:130px; }
  .auth-form input[type=file]::file-selector-button { color:#dfffea; background:rgba(69,242,138,.1); border:0; border-right:1px solid rgba(111,255,163,.18); }
  @media(max-width:850px) { .profile-columns { grid-template-columns:1fr; } .profile-stat-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
  @media(max-width:520px) { .profile-heading { align-items:flex-start; flex-direction:column; } .profile-metric { align-items:flex-start; flex-direction:column; } .progress-donut { align-self:center; } }
</style></head>
<body class="{% block body_class %}{% endblock %}">
<nav class="topbar py-2 px-3 d-flex align-items-center gap-3">
  {% if current_user.is_authenticated %}
  <button class="btn btn-outline-primary btn-sm" data-bs-toggle="offcanvas" data-bs-target="#menu" aria-label="Open menu">
    &#9776;
    {% if unread or pending %}<span class="badge text-bg-danger">{{ unread or pending }}</span>{% endif %}
  </button>
  {% endif %}
  <span class="brand fs-5">CampusCircle</span>
  {% if current_user.is_authenticated %}<span class="ms-auto small">{{ current_user.name }} ({{ current_user.role }})</span>{% endif %}
</nav>

{% if current_user.is_authenticated %}
<div class="offcanvas offcanvas-start" id="menu" tabindex="-1">
  <div class="offcanvas-header"><h5 class="offcanvas-title">Menu</h5>
    <button class="btn-close btn-close-white" data-bs-dismiss="offcanvas"></button></div>
  <div class="offcanvas-body d-flex flex-column">
    <ul class="nav flex-column">
    {% if current_user.role == 'student' %}
      <li><a class="nav-link" href="{{ url_for('student_profile') }}">My profile</a></li>
      <li><a class="nav-link" href="{{ url_for('student_activity') }}">Activity</a></li>
      <li><a class="nav-link" href="{{ url_for('student_work') }}">Current work assigned</a></li>
      <li><a class="nav-link" href="{{ url_for('research_upload') }}">Upload your research</a></li>
      <li><a class="nav-link" href="{{ url_for('research_library') }}">Go through other research</a></li>
      <li><a class="nav-link" href="{{ url_for('student_messages') }}">Message {% if unread %}<span class="badge text-bg-danger">{{ unread }}</span>{% endif %}</a></li>
      <li><a class="nav-link" href="{{ url_for('student_resign') }}">Apply for resignation</a></li>
      {% if current_user.status == 'resigned' %}<li><a class="nav-link" href="{{ url_for('student_rejoin') }}">Apply to rejoin</a></li>{% endif %}
      <li><a class="nav-link" href="{{ url_for('change_password') }}">Change password</a></li>
    {% else %}
      <li><a class="nav-link" href="{{ url_for('admin_profile') }}">My profile</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_students') }}">List of students joined</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_attendance') }}">Mark attendance</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_assign') }}">Assign work</a></li>
      <li><a class="nav-link" href="{{ url_for('research_library') }}">Go through research</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_messages') }}">Message</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_resignations') }}">Student resignation</a></li>
      <li><a class="nav-link" href="{{ url_for('admin_rejoin_requests') }}">Rejoin requests {% if pending_rejoins %}<span class="badge text-bg-danger">{{ pending_rejoins }}</span>{% endif %}</a></li>
      <li><a class="nav-link" href="{{ url_for('change_password') }}">Change password</a></li>
    {% endif %}
    </ul>
    <form method="post" action="{{ url_for('logout') }}" class="mt-auto">{{ csrf_field() }}
      <button class="btn btn-outline-light w-100">Log out</button></form>
  </div>
</div>
{% endif %}

<main class="container py-4 {% block main_class %}{% endblock %}" style="max-width:{% block width %}900px{% endblock %}">
  {% with messages = get_flashed_messages(with_categories=true) %}
    {% for cat, m in messages %}<div class="alert alert-{{ cat }} py-2">{{ m }}</div>{% endfor %}
  {% endwith %}
  {% block content %}{% endblock %}
</main>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>
<script>
  const portalMenu = document.getElementById('menu');
  if (portalMenu) {
    portalMenu.addEventListener('show.bs.offcanvas', () => document.body.classList.add('menu-open'));
    portalMenu.addEventListener('hide.bs.offcanvas', () => document.body.classList.remove('menu-open'));
  }
</script>
{% block scripts %}{% endblock %}
</body></html>"""

TEMPLATES = {
"base.html": BASE,

"home.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Your campus, connected</div><h1>Make more of your campus life.</h1>
   <p>Find your people, discover student clubs, and keep up with everything happening around campus.</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> One place for clubs, events, and community</div></div>
  <div class="brand-foot">A private student community for your campus.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Welcome to CampusCircle</h2><p>Choose the portal that’s right for you.</p></header>
  <div class="row g-3">
   <div class="col-sm-6"><div class="auth-role-card"><h3>Student portal</h3><p>Join your club, see assigned work, and stay up to date.</p>
    <a class="btn auth-primary w-100 mb-2" href="{{ url_for('student_login') }}">Student sign in</a>
    <div class="text-center"><a class="auth-text-link small" href="{{ url_for('student_signup') }}">Create a student account</a></div></div></div>
   <div class="col-sm-6"><div class="auth-role-card"><h3>Admin portal</h3><p>Manage members, assign work, and review student requests.</p>
    <a class="btn auth-primary w-100 mb-2" href="{{ url_for('admin_login') }}">Admin sign in</a>
    <div class="text-center"><a class="auth-text-link small" href="{{ url_for('admin_signup') }}">Create an admin account</a></div></div></div>
  </div><div class="auth-secure">◈ Private campus access</div>
  <p class="auth-caption">By continuing, you agree to follow your campus community guidelines.</p></section>
</div>{% endblock %}""",

"signup.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Your campus, connected</div>
   <h1>{% if role == 'student' %}Find your place on campus.{% else %}Bring your campus community together.{% endif %}</h1>
   <p>{% if role == 'student' %}Create your account to join the club and keep your activities, tasks, and updates in one place.{% else %}Create your admin account to welcome members and organize club work.{% endif %}</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> A simpler way to stay connected</div></div>
  <div class="brand-foot">A private student community for your campus.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Create your account</h2><p>Start with your contact details. We’ll verify your email.</p></header>
  <div class="auth-tabs"><a class="auth-tab" href="{{ url_for(role + '_login') }}">Sign in</a><a class="auth-tab active" href="{{ url_for(role + '_signup') }}">Create account</a></div>
  <form method="post" class="auth-form">{{ csrf_field() }}
   {% if role == 'student' %}<div class="mb-3"><label class="form-label" for="enrolment_no">Enrollment number</label>
    <input class="form-control" id="enrolment_no" name="enrolment_no" autocomplete="username" placeholder="Enter your enrollment number" value="{{ form.get('enrolment_no','') }}" required></div>{% endif %}
   <div class="mb-3"><label class="form-label" for="mobile">Mobile number</label>
    <input class="form-control" id="mobile" name="mobile" type="tel" inputmode="numeric" autocomplete="tel" maxlength="10" placeholder="Enter your mobile number" value="{{ form.get('mobile','') }}" required></div>
   <div class="mb-3"><label class="form-label" for="email">Email address</label>
    <input class="form-control" id="email" type="email" name="email" autocomplete="email" placeholder="you@college.edu" value="{{ form.get('email','') }}" required>
    <div class="form-text">We’ll send a one-time verification code to this address.</div></div>
   {% if role == 'admin' %}<div class="mb-3"><label class="form-label" for="admin_code">Admin signup code</label>
    <input class="form-control" id="admin_code" type="password" name="admin_code" autocomplete="off" placeholder="Enter your private admin code" required></div>{% endif %}
   <button class="btn auth-primary w-100">Continue to email verification</button>
  </form>
  <p class="auth-caption">Your details stay private and are used to set up your club account.</p>
 </section>
</div>{% endblock %}""",

"verify.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">One quick check</div><h1>Verify your email.</h1>
   <p>We sent a one-time code to your inbox to keep your campus account secure.</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> Your code is valid for 5 minutes</div></div>
  <div class="brand-foot">Can’t find it? Check your spam or promotions folder.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Check your inbox</h2><p>Enter the 6-digit code sent to <strong>{{ email }}</strong>.</p></header>
  <form method="post" class="auth-form">{{ csrf_field() }}
   <div class="mb-3"><label class="form-label" for="otp">Email verification code</label>
    <input class="form-control auth-code" id="otp" name="otp" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="000000" autofocus required></div>
   <button class="btn auth-primary w-100">Verify email</button>
  </form>
  <form method="post" class="mt-3 text-center">{{ csrf_field() }}<input type="hidden" name="action" value="resend">
   <button class="btn btn-link auth-text-link text-decoration-none p-0">Send a new code</button></form>
  <div class="auth-secure">◈ Your account is protected</div></section>
</div>{% endblock %}""",

"details.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Almost there</div><h1>Make it yours.</h1>
   <p>Add a few details so your club admin can get to know you and help you find the right place in the community.</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> Takes less than a minute</div></div>
  <div class="brand-foot">Your profile details are shared with your club admin.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Complete your profile</h2><p>Tell us a little about yourself.</p></header>
<form method="post" class="auth-form">{{ csrf_field() }}
 <div class="row g-3">
  <div class="col-md-6"><label class="form-label">Name</label>
   <input class="form-control" name="name" value="{{ form.get('name','') }}" required></div>
  <div class="col-md-6"><label class="form-label">Branch</label>
   <input class="form-control" name="branch" value="{{ form.get('branch','') }}" required></div>
  <div class="col-md-6"><label class="form-label">Current studying year</label>
   <select class="form-select" name="year" required><option value="">Select</option>
   {% for y in ['1st','2nd','3rd','4th'] %}<option {{ 'selected' if form.get('year')==y }}>{{ y }}</option>{% endfor %}</select></div>
  <div class="col-md-6"><label class="form-label">Hosteller or day scholar</label>
   <select class="form-select" name="residence" required><option value="">Select</option>
   {% for r in ['Hosteller','Day scholar'] %}<option {{ 'selected' if form.get('residence')==r }}>{{ r }}</option>{% endfor %}</select></div>
  <div class="col-md-6"><label class="form-label">Enrolled in any other club?</label>
   <select class="form-select" name="other_club" id="other_club">
    <option value="no">No</option><option value="yes" {{ 'selected' if form.get('other_club')=='yes' }}>Yes</option></select></div>
  <div class="col-md-6" id="club_box" style="display:none"><label class="form-label">Name of the club</label>
   <input class="form-control" name="club_name" value="{{ form.get('club_name','') }}"></div>
  <div class="col-md-6"><label class="form-label">Any backlog in previous semester?</label>
   <select class="form-select" name="has_backlog" id="has_backlog">
    <option value="no">No</option><option value="yes" {{ 'selected' if form.get('has_backlog')=='yes' }}>Yes</option></select></div>
  <div class="col-md-6" id="backlog_box" style="display:none"><label class="form-label">In how many subjects?</label>
   <input class="form-control" type="number" min="1" max="20" name="backlog_count" value="{{ form.get('backlog_count','') }}"></div>
 </div>
 <button class="btn auth-primary w-100 mt-4">Save profile</button>
</form></section>
</div>{% endblock %}
{% block scripts %}<script>
 function toggle(sel, box){ const s=document.getElementById(sel), b=document.getElementById(box);
   const f=()=>b.style.display = s.value==='yes' ? '' : 'none'; s.addEventListener('change', f); f(); }
 toggle('other_club','club_box'); toggle('has_backlog','backlog_box');
</script>{% endblock %}""",

"done.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Welcome aboard</div><h1>Your campus community awaits.</h1>
   <p>Your account is ready. Sign in to see your profile, club updates, and work.</p></div>
  <div class="brand-foot">A private student community for your campus.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>{% if sent %}Registration complete{% else %}Registration saved{% endif %}</h2>
  {% if sent %}<p>Your username and password were emailed to <strong>{{ email }}</strong>.</p>
  {% else %}<p class="text-danger">We could not email your password. Please contact the admin.</p>{% endif %}</header>
  <a class="btn auth-primary w-100 d-flex align-items-center justify-content-center" href="{{ url_for(role + '_login') }}">Go to {{ role }} sign in</a>
  <div class="auth-secure">◈ Keep your login details private</div></section>
</div>{% endblock %}""",

"login.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Your campus, connected</div><h1>Good to have you back.</h1>
   <p>Sign in to pick up where you left off and stay close to your campus community.</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> Your club, work, and messages in one place</div></div>
  <div class="brand-foot">A private student community for your campus.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>{{ role|capitalize }} sign in</h2><p>Enter your details to continue to your portal.</p></header>
  <div class="auth-tabs"><a class="auth-tab active" href="{{ url_for(role + '_login') }}">Sign in</a><a class="auth-tab" href="{{ url_for(role + '_signup') }}">Create account</a></div>
  <form method="post" class="auth-form">{{ csrf_field() }}
   <div class="mb-3"><label class="form-label" for="username">{{ 'Enrollment number' if role=='student' else 'Mobile number' }}</label>
    <input class="form-control" id="username" name="username" autocomplete="username" placeholder="{{ 'Enter your enrollment number' if role=='student' else 'Enter your mobile number' }}" required autofocus></div>
   <div class="mb-3"><label class="form-label" for="password">Password</label>
    <input class="form-control" id="password" type="password" name="password" autocomplete="current-password" placeholder="Enter your password" required></div>
   <div class="d-flex justify-content-end mb-3"><a class="auth-text-link small" href="{{ url_for(role + '_forgot') }}">Forgot password?</a></div>
   <button class="btn auth-primary w-100">Sign in</button>
  </form><div class="auth-secure">◈ Private campus access</div>
  <p class="auth-caption">New to the portal? <a class="auth-text-link" href="{{ url_for(role + '_signup') }}">Create an account</a></p>
 </section>
</div>{% endblock %}""",

"forgot.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Account support</div><h1>Let’s get you back in.</h1>
   <p>We’ll send a verification code to the email address linked to your account.</p></div>
  <div class="brand-foot">Your account stays protected while you reset your password.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Reset your password</h2>
  <p>Enter your {{ 'enrolment number' if role=='student' else 'mobile number' }} and we’ll email you a one-time code.</p></header>
  <form method="post" class="auth-form">{{ csrf_field() }}
   <div class="mb-3"><label class="form-label" for="username">{{ 'Enrolment number' if role=='student' else 'Mobile number' }}</label>
    <input class="form-control" id="username" name="username" autocomplete="username" placeholder="Enter your {{ 'enrolment number' if role=='student' else 'mobile number' }}" required autofocus></div>
   <button class="btn auth-primary w-100">Email me a code</button></form>
  <p class="auth-caption"><a class="auth-text-link" href="{{ url_for(role + '_login') }}">Back to sign in</a></p></section>
</div>{% endblock %}""",

"reset_verify.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Secure reset</div><h1>Verify it’s you.</h1>
   <p>Enter the one-time code from your email to continue resetting your password.</p>
   <div class="brand-benefit"><span class="benefit-icon">✦</span> The code expires in 5 minutes</div></div>
  <div class="brand-foot">Never share verification codes with anyone.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Enter your code</h2><p>Type the 6-digit OTP we sent you.</p></header>
  <form method="post" class="auth-form">{{ csrf_field() }}
   <div class="mb-3"><label class="form-label" for="otp">Email verification code</label>
    <input class="form-control auth-code" id="otp" name="otp" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="000000" autofocus required></div>
   <button class="btn auth-primary w-100">Verify code</button></form>
  <p class="auth-caption"><a class="auth-text-link" href="{{ url_for(role + '_forgot') }}">Request a new code</a></p></section>
</div>{% endblock %}""",

"reset_password.html": """{% extends 'base.html' %}{% block body_class %}auth-page{% endblock %}{% block main_class %}auth-container{% endblock %}{% block width %}1120px{% endblock %}{% block content %}
<div class="auth-shell">
 <aside class="brand-panel"><div class="brand-lockup"><span class="brand-mark">✳</span> CampusCircle</div>
  <div class="brand-copy"><div class="brand-eyebrow">Almost done</div><h1>Choose a new password.</h1>
   <p>Use a password you haven’t used for this account before.</p></div>
  <div class="brand-foot">Keep your password private and secure.</div></aside>
 <section class="form-panel"><header class="form-head"><h2>Set a new password</h2><p>Choose at least 8 characters.</p></header>
  <form method="post" class="auth-form">{{ csrf_field() }}
   <div class="mb-3"><label class="form-label" for="password">New password</label>
    <input class="form-control" id="password" type="password" name="password" minlength="8" autocomplete="new-password" placeholder="Enter a new password" required autofocus></div>
   <div class="mb-3"><label class="form-label" for="confirm">Confirm new password</label>
    <input class="form-control" id="confirm" type="password" name="confirm" minlength="8" autocomplete="new-password" placeholder="Enter it again" required></div>
   <button class="btn auth-primary w-100">Save new password</button></form></section>
</div>{% endblock %}""",

"change_password.html": """{% extends 'base.html' %}{% block width %}720px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Account security</p><h1>Change password</h1><p>Choose a new password of at least 8 characters.</p></div></div>
<section class="profile-card"><form method="post" class="auth-form">{{ csrf_field() }}
 <div class="mb-3"><label class="form-label" for="current_password">Current password</label>
  <input class="form-control" type="password" id="current_password" name="current_password" autocomplete="current-password" required></div>
 <div class="mb-3"><label class="form-label" for="password">New password</label>
  <input class="form-control" type="password" id="password" name="password" minlength="8" autocomplete="new-password" required></div>
 <div class="mb-3"><label class="form-label" for="confirm">Confirm new password</label>
  <input class="form-control" type="password" id="confirm" name="confirm" minlength="8" autocomplete="new-password" required></div>
 <div class="d-flex flex-wrap gap-2"><button class="btn btn-accent">Save new password</button>
  <a class="btn btn-outline-dark" href="{{ url_for(current_user.role + '_profile') }}">Cancel</a></div>
</form></section>{% endblock %}""",

"research_upload.html": """{% extends 'base.html' %}{% block width %}820px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Campus research</p><h1>Upload your research</h1><p>Share your work with club members and admins.</p></div>
 <a class="btn btn-outline-dark" href="{{ url_for('research_library') }}">Research library</a></div>
<section class="profile-card"><form method="post" enctype="multipart/form-data" class="auth-form">{{ csrf_field() }}
 <div class="mb-3"><label class="form-label" for="title">Research title</label>
  <input class="form-control" id="title" name="title" maxlength="200" value="{{ title }}" placeholder="Give your research a clear title" required></div>
 <div class="mb-3"><label class="form-label" for="description">Description</label>
  <textarea class="form-control" id="description" name="description" rows="5" maxlength="5000" placeholder="Summarize the topic, methods, and key findings" required>{{ description }}</textarea>
  <div class="form-text">Up to 5,000 characters.</div></div>
 <div class="mb-3"><label class="form-label" for="research_pdf">Research PDF</label>
  <input class="form-control" id="research_pdf" name="research_pdf" type="file" accept="application/pdf,.pdf" required>
  <div class="form-text">PDF files only; maximum upload size is 20 MB.</div></div>
 <button class="btn btn-accent">Upload research</button>
</form></section>{% endblock %}""",

"research_library.html": """{% extends 'base.html' %}{% block width %}1120px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Campus research</p><h1>Research library</h1><p>Browse research shared by students in your community.</p></div>
 {% if current_user.role == 'student' %}<a class="btn btn-accent" href="{{ url_for('research_upload') }}">Upload your research <span aria-hidden="true">→</span></a>{% endif %}</div>
<div class="research-grid">
 {% for paper in papers %}<article class="profile-card research-card">
  <div class="research-file-mark">PDF</div>
  <h2>{{ paper.title }}</h2><p class="research-description">{{ paper.description }}</p>
  <div class="research-meta"><span>By {{ paper.student.name }}</span><span>{{ paper.student.branch }} · {{ paper.student.year }}</span>
   <span>{{ paper.created_at.strftime('%d %b %Y') }}</span></div>
  <div class="research-file-name">{{ paper.original_filename }}</div>
  <a class="btn btn-accent w-100 mt-3" href="{{ url_for('research_pdf', research_id=paper.id) }}" target="_blank" rel="noopener">Open research PDF</a>
 </article>{% else %}<div class="profile-card text-muted">No research has been shared yet.</div>{% endfor %}
</div>{% endblock %}""",

"profile.html": """{% extends 'base.html' %}{% block width %}1120px{% endblock %}{% block content %}
{% if u.role == 'student' %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Student portal</p><h1>Welcome back, {{ u.name }}.</h1><p>Your profile, work progress, and attendance at a glance.</p></div>
 <a class="btn btn-accent" href="{{ url_for('student_work') }}">View my work <span aria-hidden="true">→</span></a></div>
<div class="profile-columns">
 <section class="profile-card"><div class="profile-card-title"><div><h2>My details</h2><p>Your campus profile</p></div>
  <span class="badge text-bg-{{ 'success' if u.status == 'active' else 'warning' }}">{{ u.status|capitalize }}</span></div>
  <div class="profile-capsules">
   <div class="profile-capsule"><span>Name</span><strong>{{ u.name }}</strong></div>
   <div class="profile-capsule"><span>Enrollment number</span><strong>{{ u.enrolment_no }}</strong></div>
   <div class="profile-capsule"><span>Branch and year</span><strong>{{ u.branch }} · {{ u.year }}</strong></div>
   <div class="profile-capsule"><span>Mobile</span><strong>{{ u.mobile }}</strong></div>
   <div class="profile-capsule"><span>Email</span><strong>{{ u.email }}</strong></div>
   <div class="profile-capsule"><span>Residence</span><strong>{{ u.residence }}</strong></div>
   <div class="profile-capsule"><span>Other club</span><strong>{{ u.club_name if u.other_club else 'None' }}</strong></div>
   <div class="profile-capsule"><span>Backlogs</span><strong>{{ u.backlog_count|string + ' subject(s)' if u.has_backlog else 'None' }}</strong></div>
  </div>
 </section>
 <div class="profile-stack">
  <section class="profile-card"><div class="profile-card-title"><div><h2>Work progress</h2><p>Approved completed tasks</p></div></div>
   <div class="profile-metric"><div class="progress-donut" style="--progress:{{ task_progress }}%" role="img" aria-label="{{ task_progress }} percent of assigned tasks completed">
     <div class="progress-donut-inner"><strong>{{ task_progress }}%</strong><span>complete</span></div></div>
    <div class="metric-copy"><h3>{{ tasks_done }} of {{ tasks_total }} tasks</h3>
     <p>{% if tasks_total %}Keep going—your progress updates as completed work is approved.{% else %}Your progress chart will update when work is assigned.{% endif %}</p>
     <a class="auth-text-link small" href="{{ url_for('student_activity') }}">View completed activity</a></div></div>
  </section>
  <section class="profile-card"><div class="profile-card-title"><div><h2>Attendance</h2><p>Present days, with class-off days excluded</p></div></div>
   <div class="d-flex align-items-baseline justify-content-between gap-2"><span class="metric-number">{{ attendance_percent }}%</span>
    <span class="small text-muted">{{ attendance_present }} / {{ attendance_days }} days present</span></div>
   <div class="attendance-track" role="img" aria-label="Attendance {{ attendance_percent }} percent"><div class="attendance-fill" style="width:{{ attendance_percent }}%"></div></div>
   <p class="small text-muted mb-0">{% if attendance_days %}Your attendance is based on days marked present or absent.{% else %}Your admin hasn’t recorded attendance yet.{% endif %}</p>
  </section>
 </div>
</div>
{% else %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Admin workspace</p><h1>Welcome, {{ u.name }}.</h1><p>Club activity, requests, and member tools in one place.</p></div>
 <a class="btn btn-accent" href="{{ url_for('admin_attendance') }}">Mark attendance <span aria-hidden="true">→</span></a></div>
<div class="profile-stat-grid">
 <div class="profile-stat"><span>Active students</span><strong>{{ active_students }}</strong></div>
 <div class="profile-stat"><span>Waiting status</span><strong>{{ waiting_students }}</strong></div>
 <div class="profile-stat"><span>Open tasks</span><strong>{{ open_tasks }}</strong></div>
 <div class="profile-stat"><span>Requests to review</span><strong>{{ pending_requests + pending_resignations + pending_rejoins }}</strong></div>
</div>
<div class="profile-columns">
 <section class="profile-card"><div class="profile-card-title"><div><h2>Admin details</h2><p>Your account information</p></div><span class="badge text-bg-success">Admin</span></div>
  <div class="profile-capsules">
   <div class="profile-capsule"><span>Name</span><strong>{{ u.name }}</strong></div>
   <div class="profile-capsule"><span>Mobile / username</span><strong>{{ u.mobile }}</strong></div>
   <div class="profile-capsule"><span>Email</span><strong>{{ u.email }}</strong></div>
   <div class="profile-capsule"><span>Branch and year</span><strong>{{ u.branch }} · {{ u.year }}</strong></div>
   <div class="profile-capsule"><span>Residence</span><strong>{{ u.residence }}</strong></div>
   <div class="profile-capsule"><span>Other club</span><strong>{{ u.club_name if u.other_club else 'None' }}</strong></div>
  </div>
 </section>
 <section class="profile-card"><div class="profile-card-title"><div><h2>Quick actions</h2><p>Common club management tasks</p></div></div>
  <div class="profile-actions">
   <a class="profile-action" href="{{ url_for('admin_students') }}"><span>View student list</span><span>→</span></a>
   <a class="profile-action" href="{{ url_for('admin_attendance') }}"><span>Mark attendance</span><span>→</span></a>
   <a class="profile-action" href="{{ url_for('admin_assign') }}"><span>Assign work</span><span>→</span></a>
   <a class="profile-action" href="{{ url_for('admin_messages') }}"><span>Review work requests</span><span>{{ pending_requests }} →</span></a>
   <a class="profile-action" href="{{ url_for('admin_resignations') }}"><span>Review resignations</span><span>{{ pending_resignations }} →</span></a>
   <a class="profile-action" href="{{ url_for('admin_rejoin_requests') }}"><span>Review rejoin requests</span><span>{{ pending_rejoins }} →</span></a>
  </div>
 </section>
</div>
{% endif %}{% endblock %}""",

"student_activity.html": """{% extends 'base.html' %}{% block content %}
<h1 class="h4 mb-3">Activity</h1>
{% if tasks %}<div class="table-responsive"><table class="table mb-0">
 <thead><tr><th>Task</th><th>Deadline</th><th>Completed on</th></tr></thead>
 {% for t in tasks %}<tr><td>{{ t.title }}</td><td>{{ t.deadline.strftime('%d %b %Y') }}</td>
  <td>{{ t.completed_at.strftime('%d %b %Y') }}</td></tr>{% endfor %}</table></div>
{% else %}<div class="panel text-muted">No completed tasks yet.</div>{% endif %}{% endblock %}""",

"student_work.html": """{% extends 'base.html' %}{% block content %}
<h1 class="h4 mb-3">Current work assigned</h1>
{% for t in tasks %}
<div class="panel mb-3">
 <div class="d-flex justify-content-between flex-wrap gap-2">
  <h2 class="h6 mb-1">{{ t.title }}</h2>
  <span class="small {{ 'text-danger' if t.deadline < today else 'text-muted' }}">Deadline: {{ t.deadline.strftime('%d %b %Y') }}</span></div>
 {% if t.description %}<p class="mb-2">{{ t.description }}</p>{% endif %}
 {% if t.status == 'assigned' %}
  <div class="d-flex gap-2 flex-wrap">
   <form method="post" action="{{ url_for('task_done', task_id=t.id) }}">{{ csrf_field() }}
    <button class="btn btn-accent btn-sm">Done</button></form>
   <button class="btn btn-outline-dark btn-sm" data-bs-toggle="collapse" data-bs-target="#ext{{ t.id }}">Request for extension of deadline</button></div>
  <form method="post" action="{{ url_for('task_extension', task_id=t.id) }}" class="collapse mt-3" id="ext{{ t.id }}">{{ csrf_field() }}
   <div class="row g-2"><div class="col-md-4"><input type="date" class="form-control" name="new_deadline" min="{{ t.deadline }}" required></div>
    <div class="col-md-6"><input class="form-control" name="reason" placeholder="Reason" required></div>
    <div class="col-md-2"><button class="btn btn-accent w-100">Send</button></div></div></form>
 {% elif t.status == 'done_pending' %}<span class="badge text-bg-warning">Waiting for admin to approve as done</span>
 {% else %}<span class="badge text-bg-warning">Waiting for admin to decide on extension</span>{% endif %}
</div>
{% else %}<div class="panel text-muted">No work assigned right now.</div>{% endfor %}{% endblock %}""",

"messages.html": """{% extends 'base.html' %}{% block width %}720px{% endblock %}{% block content %}
<h1 class="h4 mb-3">Messages</h1>
{% for text, when, read in msgs %}
<div class="panel mb-2 py-3 {{ '' if read else 'border-success' }}">
 <div>{{ text }}</div><div class="small text-muted">{{ when.strftime('%d %b %Y, %I:%M %p') }}</div></div>
{% else %}<div class="panel text-muted">No messages yet.</div>{% endfor %}{% endblock %}""",

"student_resign.html": """{% extends 'base.html' %}{% block width %}640px{% endblock %}{% block content %}
<div class="panel"><h1 class="h4 mb-3">Apply for resignation</h1>
{% if existing and existing.status in ('pending','waiting') %}
 <div class="alert alert-info mb-0">Your request is <strong>{{ existing.status }}</strong>. Reason you gave: {{ existing.reason }}</div>
{% else %}
 <form method="post">{{ csrf_field() }}
  <label class="form-label">Reason for resignation</label>
  <textarea class="form-control mb-3" name="reason" rows="4" required></textarea>
  <button class="btn btn-accent">Apply</button></form>
{% endif %}</div>{% endblock %}""",

"student_rejoin.html": """{% extends 'base.html' %}{% block width %}720px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Membership</p><h1>Request to rejoin</h1><p>Your request will be reviewed by an admin.</p></div></div>
<section class="profile-card">
 {% if existing %}<div class="profile-card-title"><div><h2>Request awaiting review</h2><p>Submitted {{ existing.created_at.strftime('%d %b %Y') }}</p></div><span class="badge text-bg-warning">Pending</span></div>
  <div class="auth-notice">Your reason: {{ existing.reason }}</div>
 {% else %}<form method="post" class="auth-form">{{ csrf_field() }}
  <div class="mb-3"><label class="form-label" for="reason">Why would you like to rejoin?</label>
   <textarea class="form-control" id="reason" name="reason" rows="5" maxlength="2000" required></textarea></div>
  <button class="btn btn-accent">Send rejoin request</button>
 </form>{% endif %}
</section>{% endblock %}""",

"admin_students.html": """{% extends 'base.html' %}{% block width %}1200px{% endblock %}{% block content %}
<h1 class="h4 mb-3">List of students joined ({{ students|length }})</h1>
<div class="table-responsive"><table class="table align-middle mb-0">
<thead><tr><th>Name</th><th>Enrolment</th><th>Mobile</th><th>Email</th><th>Branch / Year</th><th>Residence</th>
<th>Other club</th><th>Backlog</th><th>Status</th><th>Actions</th></tr></thead>
{% for s in students %}<tr>
 <td>{{ s.name }}</td><td>{{ s.enrolment_no }}</td><td>{{ s.mobile }}</td><td>{{ s.email }}</td>
 <td>{{ s.branch }} / {{ s.year }}</td><td>{{ s.residence }}</td>
 <td>{{ s.club_name if s.other_club else '-' }}</td><td>{{ s.backlog_count if s.has_backlog else '-' }}</td>
 <td><span class="badge text-bg-{{ {'active':'success','waiting':'warning','resigned':'secondary','fired':'danger'}[s.status] }}">{{ s.status }}</span></td>
 <td><form method="post" action="{{ url_for('admin_reset_student_password', sid=s.id) }}" class="mb-1" onsubmit="return confirm('Issue a one-time temporary password for this student?')">{{ csrf_field() }}
   <button class="btn btn-sm btn-outline-dark w-100">Reset password</button></form>
  {% if s.status in ('active','waiting') %}
  <form method="post" action="{{ url_for('admin_call', sid=s.id) }}" class="d-flex gap-1 mb-1">{{ csrf_field() }}
   <input class="form-control form-control-sm" name="note" placeholder="Note (time/place)">
   <button class="btn btn-sm btn-outline-dark">Call</button></form>
  <form method="post" action="{{ url_for('admin_fire', sid=s.id) }}" onsubmit="return confirm('Remove this student from the club?')">{{ csrf_field() }}
   <button class="btn btn-sm btn-danger">Fire</button></form>
 {% endif %}</td></tr>
{% else %}<tr><td colspan="10" class="text-muted p-3">No students have registered yet.</td></tr>{% endfor %}
</table></div>{% endblock %}""",

"admin_reset_result.html": """{% extends 'base.html' %}{% block width %}720px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Admin support</p><h1>Temporary password ready</h1><p>Give this password directly to the verified student.</p></div></div>
<section class="profile-card"><div class="profile-card-title"><div><h2>{{ student.name }}</h2><p>Enrollment: {{ student.enrolment_no }}</p></div>
 <span class="badge text-bg-warning">Change required at next login</span></div>
 <div class="auth-notice mb-3">Copy this password now. It is shown only on this page and is not emailed because the student cannot access their email.</div>
 <label class="form-label" for="temporary-password">One-time temporary password</label>
 <div class="input-group mb-3"><input class="form-control" id="temporary-password" value="{{ temporary_password }}" readonly>
  <button class="btn btn-outline-dark" type="button" onclick="navigator.clipboard.writeText(document.getElementById('temporary-password').value).then(()=>this.textContent='Copied')">Copy</button></div>
 <p class="small text-muted">The student will be required to choose a new password immediately after signing in.</p>
 <a class="btn btn-accent" href="{{ url_for('admin_students') }}">Back to student list</a></section>{% endblock %}""",

"admin_attendance.html": """{% extends 'base.html' %}{% block width %}1200px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Admin tools</p><h1>Mark attendance</h1><p>Choose a date, then mark each active student present, absent, or class off.</p></div></div>
<section class="profile-card mb-3">
 <form method="get" class="row g-2 align-items-end">
  <div class="col-sm-5 col-md-3"><label class="form-label" for="attendance-date">Attendance date</label>
   <input class="form-control" id="attendance-date" type="date" name="date" value="{{ attendance_date.isoformat() }}" required></div>
  <div class="col-auto"><button class="btn btn-outline-dark">Load date</button></div>
 </form>
</section>
<form method="post">{{ csrf_field() }}<input type="hidden" name="attendance_date" value="{{ attendance_date.isoformat() }}">
 <div class="table-responsive"><table class="table align-middle">
  <thead><tr><th>Student</th><th>Enrollment</th><th>Branch / year</th><th>Attendance</th></tr></thead>
  <tbody>{% for s in students %}<tr>
   <td><strong>{{ s.name }}</strong><div class="small text-muted">{{ s.email }}</div></td>
   <td>{{ s.enrolment_no }}</td><td>{{ s.branch }} · {{ s.year }}</td>
   <td><select class="form-select" name="status_{{ s.id }}" aria-label="Attendance for {{ s.name }}">
    <option value="" {{ 'selected' if not marked.get(s.id) }}>Not marked</option>
    <option value="present" {{ 'selected' if marked.get(s.id)=='present' }}>Present</option>
    <option value="absent" {{ 'selected' if marked.get(s.id)=='absent' }}>Absent</option>
    <option value="classoff" {{ 'selected' if marked.get(s.id)=='classoff' }}>Class off</option>
   </select></td>
  </tr>{% else %}<tr><td colspan="4" class="text-muted p-3">No active students to mark.</td></tr>{% endfor %}</tbody>
 </table></div>
 {% if students %}<div class="d-flex flex-wrap justify-content-between align-items-center gap-2 mt-3">
  <span class="small text-muted">Class-off and unmarked days are excluded from attendance percentages.</span>
  <button class="btn btn-accent">Save attendance</button>
 </div>{% endif %}
</form>{% endblock %}""",

"admin_assign.html": """{% extends 'base.html' %}{% block content %}
<h1 class="h4 mb-3">Assign work</h1>
<div class="table-responsive"><table class="table align-middle mb-0">
{% for s in students %}<tr><td>{{ s.name }}</td><td class="text-muted">{{ s.enrolment_no }}</td>
 <td class="text-end"><a class="btn btn-accent btn-sm" href="{{ url_for('admin_assign_form', sid=s.id) }}">Assign work</a></td></tr>
{% else %}<tr><td class="text-muted p-3">No active students.</td></tr>{% endfor %}</table></div>{% endblock %}""",

"admin_assign_form.html": """{% extends 'base.html' %}{% block width %}620px{% endblock %}{% block content %}
<div class="panel"><h1 class="h4 mb-3">Assign work to {{ s.name }}</h1>
<form method="post">{{ csrf_field() }}
 <div class="mb-3"><label class="form-label">Task title</label><input class="form-control" name="title" required></div>
 <div class="mb-3"><label class="form-label">Details</label><textarea class="form-control" name="description" rows="3"></textarea></div>
 <div class="mb-3"><label class="form-label">Deadline</label><input type="date" class="form-control" name="deadline" min="{{ today }}" required></div>
 <button class="btn btn-accent">Assign work</button>
 <a class="btn btn-link" href="{{ url_for('admin_assign') }}">Cancel</a></form></div>{% endblock %}""",

"admin_messages.html": """{% extends 'base.html' %}{% block content %}
<h1 class="h4 mb-3">Messages from students</h1>
{% for r in pending %}
<div class="panel mb-3">
 <div><strong>{{ r.student.name }}</strong> ({{ r.student.enrolment_no }}) -
  {% if r.kind == 'done' %}marked <strong>{{ r.task.title }}</strong> as done.
  {% else %}asks for a deadline extension on <strong>{{ r.task.title }}</strong>:
   {{ r.task.deadline.strftime('%d %b') }} to {{ r.requested_deadline.strftime('%d %b %Y') }}.
   <div class="text-muted">Reason: {{ r.reason }}</div>{% endif %}</div>
 <div class="d-flex gap-2 mt-2">
  <form method="post" action="{{ url_for('admin_request_decide', rid=r.id, decision='approve') }}">{{ csrf_field() }}<button class="btn btn-accent btn-sm">Approve</button></form>
  <form method="post" action="{{ url_for('admin_request_decide', rid=r.id, decision='reject') }}">{{ csrf_field() }}<button class="btn btn-outline-danger btn-sm">Reject</button></form></div>
</div>
{% else %}<div class="panel text-muted mb-3">No pending requests.</div>{% endfor %}
{% if history %}<h2 class="h6 mt-4">Recent decisions</h2>
<div class="table-responsive"><table class="table table-sm mb-0">
{% for r in history %}<tr><td>{{ r.student.name }}</td><td>{{ r.task.title }}</td><td>{{ r.kind }}</td>
 <td><span class="badge text-bg-{{ 'success' if r.status=='approved' else 'danger' }}">{{ r.status }}</span></td></tr>{% endfor %}
</table></div>{% endif %}{% endblock %}""",

"admin_resignations.html": """{% extends 'base.html' %}{% block content %}
<h1 class="h4 mb-3">Student resignation</h1>
{% for r in items %}
<div class="panel mb-3">
 <div><strong>{{ r.student.name }}</strong> ({{ r.student.enrolment_no }}) -
  <span class="badge text-bg-{{ {'pending':'primary','waiting':'warning','approved':'secondary'}[r.status] }}">{{ r.status }}</span></div>
 <div class="text-muted my-1">Reason: {{ r.reason }}</div>
 {% if r.status in ('pending','waiting') %}
 <div class="d-flex gap-2">
  <form method="post" action="{{ url_for('admin_resignation_decide', rid=r.id, decision='approve') }}">{{ csrf_field() }}<button class="btn btn-accent btn-sm">Approve</button></form>
  {% if r.status == 'pending' %}<form method="post" action="{{ url_for('admin_resignation_decide', rid=r.id, decision='wait') }}">{{ csrf_field() }}<button class="btn btn-outline-dark btn-sm">Wait</button></form>{% endif %}
 </div>{% endif %}
</div>
{% else %}<div class="panel text-muted">No resignation requests.</div>{% endfor %}{% endblock %}""",

"admin_rejoin_requests.html": """{% extends 'base.html' %}{% block width %}900px{% endblock %}{% block content %}
<div class="profile-heading"><div><p class="text-uppercase small mb-1">Membership</p><h1>Rejoin requests</h1><p>Call the student before deciding, or approve the request now.</p></div></div>
{% for item in items %}<section class="profile-card mb-3">
 <div class="profile-card-title"><div><h2>{{ item.student.name }}</h2><p>{{ item.student.enrolment_no }} · {{ item.student.branch }} · {{ item.student.year }}</p></div>
  <span class="badge text-bg-warning">Pending</span></div>
 <div class="profile-capsules mb-3">
  <div class="profile-capsule"><span>Mobile</span><strong>{{ item.student.mobile }}</strong></div>
  <div class="profile-capsule"><span>Email</span><strong>{{ item.student.email }}</strong></div>
  <div class="profile-capsule"><span>Requested</span><strong>{{ item.created_at.strftime('%d %b %Y') }}</strong></div>
 </div>
 <div class="auth-notice mb-3"><strong>Reason to rejoin</strong><br>{{ item.reason }}</div>
 <div class="d-flex flex-wrap gap-2 align-items-end">
  <form method="post" action="{{ url_for('admin_rejoin_call', rid=item.id) }}" class="d-flex flex-wrap gap-2 align-items-end">{{ csrf_field() }}
   <div><label class="form-label small" for="call-note-{{ item.id }}">Call before decision (optional note)</label>
    <input class="form-control" id="call-note-{{ item.id }}" name="note" placeholder="Time or place to meet"></div>
   <button class="btn btn-outline-dark">Send call request</button>
  </form>
  <form method="post" action="{{ url_for('admin_rejoin_approve', rid=item.id) }}" onsubmit="return confirm('Approve this student to rejoin the club?')">{{ csrf_field() }}
   <button class="btn btn-accent">Approve rejoin</button>
  </form>
 </div>
</section>{% else %}<div class="profile-card text-muted">No pending rejoin requests.</div>{% endfor %}{% endblock %}""",
}

app.jinja_env.loader = DictLoader(TEMPLATES)

# --------------------------------------------------------------------------
# Run
# --------------------------------------------------------------------------
with app.app_context():
    db.create_all()
    user_columns = {column["name"] for column in inspect(db.engine).get_columns("user")}
    if "must_change_password" not in user_columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE user ADD COLUMN must_change_password BOOLEAN NOT NULL DEFAULT 0"
            )

if __name__ == "__main__":
    host = os.getenv("HOST", "0.0.0.0")      # 0.0.0.0 = reachable from other devices on your Wi-Fi
    port = int(os.getenv("PORT", "5000"))
    print(f"Server running: http://localhost:{port}   (press Ctrl+C to stop)")
    from waitress import serve
    serve(app, host=host, port=port, threads=8)
