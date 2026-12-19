"""Registration, login, and logout endpoints."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from flask import current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from database import db

from ..models import ActivityLog, User
from ..services.audit import write_audit
from . import auth
from .forms import LoginForm, RegistrationForm


def _safe_next_url(candidate: str | None) -> str | None:
    """Allow only app-relative next destinations."""
    if not candidate or "\\" in candidate:
        return None
    parsed = urlsplit(candidate)
    if (
        parsed.scheme
        or parsed.netloc
        or not candidate.startswith("/")
        or candidate.startswith("//")
    ):
        return None
    return candidate


def _fingerprint(kind: str, value: str) -> str:
    key = str(current_app.config["SECRET_KEY"]).encode("utf-8")
    return hmac.new(key, f"{kind}:{value}".encode("utf-8", "replace"), hashlib.sha256).hexdigest()


def _login_rate_limited(identifier: str) -> tuple[bool, str, str]:
    """Use shared audit rows for a small DB-backed per-account and per-IP limit."""
    remote_fp = _fingerprint("ip", request.remote_addr or "unknown")
    account_fp = _fingerprint("account", identifier.strip().lower())
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=15)
    base = select(func.count(ActivityLog.id)).where(
        ActivityLog.action == "auth.login_failed", ActivityLog.created_at >= cutoff
    )
    remote_count = db.session.scalar(base.where(
        ActivityLog.details_json["remote_fingerprint"].as_string() == remote_fp
    )) or 0
    account_count = db.session.scalar(base.where(
        ActivityLog.details_json["account_fingerprint"].as_string() == account_fp
    )) or 0
    limited = remote_count >= 10 or account_count >= 10
    return limited, remote_fp, account_fp


@auth.route("/register", methods=["GET", "POST"])
def register():
    """Register a user after validating fields and checking uniqueness."""
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    form = RegistrationForm()
    if form.validate_on_submit():
        username = form.username.data.strip().lower()
        email = form.email.data.strip().lower()
        existing_user = db.session.execute(
            select(User.id).where(
                or_(
                    func.lower(User.username) == username,
                    func.lower(User.email) == email,
                )
            )
        ).first()
        if existing_user:
            flash("That username or email is already registered.", "error")
            return render_template("auth/register.html", form=form), 409

        user = User(username=username, email=email, role="user")
        user.set_password(form.password.data)
        db.session.add(user)
        try:
            db.session.flush()
            write_audit("auth.registration", actor_id=user.id, entity_type="user", entity_id=user.id,
                        details={"role": "user"})
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("That username or email is already registered.", "error")
            return render_template("auth/register.html", form=form), 409

        flash("Your account is ready. Please log in.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/register.html", form=form)


@auth.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate with username or email and establish a session."""
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

    form = LoginForm()
    if form.validate_on_submit():
        identifier = form.identifier.data.strip().lower()
        limited, remote_fp, account_fp = _login_rate_limited(identifier)
        if limited:
            write_audit("security.login_rate_limited", entity_type="auth",
                        details={"remote_fingerprint": remote_fp, "account_fingerprint": account_fp,
                                 "reason": "rate limit"})
            db.session.commit()
            flash("Too many login attempts. Try again in 15 minutes.", "error")
            return render_template("auth/login.html", form=form), 429
        user = db.session.execute(
            select(User).where(
                or_(
                    func.lower(User.username) == identifier,
                    func.lower(User.email) == identifier,
                )
            )
        ).scalar_one_or_none()

        if user is None or not user.check_password(form.password.data) or not user.is_active:
            write_audit("auth.login_failed", entity_type="auth",
                        details={"remote_fingerprint": remote_fp, "account_fingerprint": account_fp,
                                 "reason": "invalid credentials"})
            db.session.commit()
            flash("Invalid username/email or password.", "error")
            return render_template("auth/login.html", form=form), 401

        destination = _safe_next_url(request.args.get("next"))
        session.clear()
        login_user(user, fresh=True)
        session.permanent = True
        write_audit("auth.login", actor_id=user.id, entity_type="user", entity_id=user.id)
        db.session.commit()
        return redirect(destination or url_for("main.dashboard"))

    return render_template("auth/login.html", form=form)


@auth.post("/logout")
def logout():
    """End the authenticated session; CSRF is enforced globally."""
    actor_id = current_user.id if current_user.is_authenticated else None
    if actor_id is not None:
        write_audit("auth.logout", actor_id=actor_id, entity_type="user", entity_id=actor_id)
        db.session.commit()
    logout_user()
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
