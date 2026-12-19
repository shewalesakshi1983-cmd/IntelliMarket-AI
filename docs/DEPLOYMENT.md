# IntelliMarket-AI Deployment Guide

## Overview

IntelliMarket-AI is a Flask-based market intelligence web application with a MySQL 8.0 backend. It supports two deployment modes:

- **Development**: Flask's built-in development server (`python run.py`)
- **Production**: Waitress WSGI server (`waitress-serve --call run:create_app`) with `APP_ENV=production`

## Prerequisites

| Component | Minimum Version |
|-----------|-----------------|
| Python | 3.10 |
| MySQL | 8.0 |
| pip | latest |
| virtualenv / venv | built-in |

## 1. Clone and Prepare the Application

```bash
# Clone the repository (or use existing workspace)
cd /path/to/IntelliMarket-AI

# Create a virtual environment
python -m venv venv

# Activate it
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate
```

## 2. Install Dependencies

### Development
```bash
pip install -r requirements.txt
```

### Production
```bash
pip install -r requirements-prod.txt
```

`requirements-prod.txt` includes everything in `requirements.txt` plus `waitress` (production WSGI server).

## 3. Configure Environment Variables

Copy the example environment file and fill in production values:

```bash
cp .env.example .env
```

### Required `.env` settings

| Variable | Description | Example |
|----------|-------------|---------|
| `APP_ENV` | Set to `production` for production deployments | `production` |
| `SECRET_KEY` | Random secret, at least 32 characters | `q2jLjI29GqsaceY51cN2_gXhCzod6oH7hFHqKa9l1I8G4BlkU3_ZMlG-ohQSLGRF` |
| `FLASK_DEBUG` | Set to `0` in production | `0` |
| `SESSION_COOKIE_SECURE` | `1` for HTTPS production | `1` |
| `LOG_LEVEL` | Logging verbosity | `INFO` |
| `DB_HOST` | MySQL host | `127.0.0.1` |
| `DB_PORT` | MySQL port | `3306` |
| `DB_NAME` | Database name | `intellimarket_db` |
| `DB_USER` | Dedicated database user (not root in prod) | `intellimarket_app` |
| `DB_PASSWORD` | Database user password | `STRONG_PASSWORD` |

### Optional LLM settings (leave empty for local analysis)

| Variable | Description |
|----------|-------------|
| `LLM_PROVIDER` | OpenAI-compatible provider name |
| `LLM_MODEL` | Model to use (default: `gpt-4o-mini`) |
| `LLM_API_KEY` | Provider API key |
| `LLM_BASE_URL` | API base URL |
| `LLM_TIMEOUT_SECONDS` | Request timeout (default: `15`) |

### Generate a SECRET_KEY

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

> **Security warning**: Never commit `.env` to version control. Never use the `.env.example` placeholder values in production.

## 4. Initialize the Database

Ensure MySQL 8.0 is running and the target database exists:

```bash
# Create the database (run as MySQL root or admin)
mysql -u root -p -e "CREATE DATABASE intellimarket_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
```

Then initialize tables and seed data:

```bash
python init_db.py
```

## 5. Run the Application

### Development

```bash
APP_ENV=development python run.py
```

The app will be available at `http://127.0.0.1:5000`. Flask's development server auto-reloads on code changes. **Do not use this in production.**

### Production

```bash
APP_ENV=production waitress-serve --call run:create_app
```

Waitress listens on `http://0.0.0.0:8080` by default. To change host/port:

```bash
APP_ENV=production waitress-serve --call --host=0.0.0.0 --port=8080 run:create_app
```

> **Note**: `run.py` explicitly refuses to start Flask's dev server when `APP_ENV=production`. Use Waitress (or another production WSGI server like Gunicorn on Linux) instead.

## 6. Reverse Proxy (Recommended for Production)

Put a reverse proxy (nginx, Apache, Caddy, or a cloud load balancer) in front of Waitress for TLS termination, static asset serving, and request buffering.

Example nginx snippet:

```nginx
server {
    listen 80;
    server_name your-domain.com;
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl;
    server_name your-domain.com;

    ssl_certificate /path/to/fullchain.pem;
    ssl_certificate_key /path/to/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /static/ {
        alias /path/to/IntelliMarket-AI/app/static/;
    }
}
```

Ensure `PREFERRED_URL_SCHEME=https` is set (already configured in `ProductionConfig`) so Flask generates correct HTTPS URLs.

## 7. File Storage Directories

The application writes to the following directories. Ensure they exist and are writable by the application user:

| Directory | Purpose |
|-----------|---------|
| `uploads/datasets/` | User-uploaded CSV/Excel datasets |
| `reports/generated/` | Generated PDF/HTML reports |
| `models/trained/` | Trained predictive models |

Create them if missing:

```bash
mkdir -p uploads/datasets reports/generated models/trained
```

## 8. Health Check

The application exposes a health endpoint:

```bash
curl http://127.0.0.1:5000/health
```

Expected response: HTTP 200 with `{"status": "ok"}`.

## 9. Running Tests

```bash
# Install test dependencies (already in requirements.txt)
pip install pytest

# Run the full test suite
pytest tests/
```

Expected: 125 tests passing across 16 pytest-collectable test files (`tests/test_database_connection.py` is a 17th file but a standalone connectivity script, not a pytest case).

## 10. Production Security Checklist

- [ ] `APP_ENV=production`
- [ ] `SECRET_KEY` is at least 32 random characters
- [ ] `FLASK_DEBUG=0`
- [ ] `SESSION_COOKIE_SECURE=1` (requires HTTPS)
- [ ] `DB_USER` is a dedicated, non-root MySQL user with limited privileges
- [ ] `DB_PASSWORD` is strong and unique
- [ ] `.env` is excluded from version control (`.gitignore`)
- [ ] Reverse proxy terminates TLS (HTTPS)
- [ ] Waitress (or Gunicorn) is used instead of Flask dev server
- [ ] File storage directories have correct permissions

The application performs production validation at startup and will refuse to start if any required production setting is missing or insecure (see `app/__init__.py:60-92`).

## 11. Stopping and Restarting

- **Development**: Press `Ctrl+C` in the terminal running `python run.py`
- **Production**: Press `Ctrl+C` or send `SIGTERM` to the Waitress process. If managed by a process supervisor (systemd, supervisord, Docker), restart via that supervisor.

## 12. What This Is Not

This document covers functional deployment of the application. It does **not** constitute a production-readiness audit, security penetration test, or SLA commitment. Perform your own security review and load testing before exposing the application to public traffic.
