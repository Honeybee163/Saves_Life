# Blood Connect – security audit & change log (16 Oct 2026)

Method: manual code review of every view, form, template and setting, plus
static checks (compile, template URL names, git history). **I could not run
Django, the test-suite, `pip-audit` or a browser in my environment (no network /
Django not installed), so nothing below has been executed – run the commands in
"Do this next" before deploying.**

## Critical – needs YOU (cannot be fixed in code)
| # | Finding | Action |
|---|---------|--------|
| 1 | The zip you sent contains your real `.env` (Django secret, DB URL, Gemini key, Gmail app password), `db.sqlite3` (donor personal data) and `media/` (a requester proof document). Git history is clean (none were ever committed) – but they were shared outside your machine. | **Rotate everything**: new `DJANGO_SECRET_KEY`, new Neon DB password, new Gemini key, new Gmail app password. Delete the old ones. |
| 2 | Local `.env` has `DEBUG=True`. | Set `DEBUG=False` in Vercel. Code now defaults to False. |
| 3 | A CARTO map key was hard-coded in `donors.html` (visible to every visitor). | Now moved to a server-side tile proxy. **Rotate that key too** – it is in your git history. |

## Fixed in code
**Security**
- Settings: SECRET_KEY must come from env (no insecure fallback in production); `DEBUG` default off; `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` from env; `DATABASE_URL` honoured (SQLite only locally); duplicated `TIME_ZONE` fixed (UTC was silently overriding Asia/Karachi).
- Headers: HSTS, HTTPS redirect, secure/HttpOnly/SameSite cookies, nosniff, `X-Frame-Options: DENY`, referrer policy, COOP, Permissions-Policy, Content-Security-Policy (`DONOR/security.py`).
- Rate limiting: login (per IP and per account), staff login, registration, forgot/reset password, OTP, contact-donor, chatbot, map tiles.
- Auth: logout is now POST-only (prevents logout-CSRF); password min length 8 + Django validators; errors from the chatbot stream no longer leak exception text.
- Admin: path configurable with `ADMIN_URL`; staff panel link follows it; `/media/` is no longer served in DEBUG (proof documents are private, downloaded only through the staff-only view).
- XSS: no `|safe` / `mark_safe` anywhere (verified); all text inputs now reject `< >` and control characters; map popups already escaped.
- API/CORS: no CORS headers are sent (other sites cannot call your JSON endpoints); chatbot endpoints are POST + CSRF + size-limited + rate-limited.
- Uploads: proof images are re-encoded/shrunk (max 1600 px) on upload; type, size and magic-bytes already validated.
- Secrets: `.env.example` added; `.gitignore` fixed (it was ignoring `vercel.json` and `build_files.sh`, which you NEED, and not ignoring `staticfiles_build/`).
- Dependencies: unused `anthropic` and `gunicorn` removed; `Pillow` added (used); Django raised to `>=6.0.8` (6.0.4 predates later security patches).

**Verified OK (no change needed)**
- Passwords are hashed with Django's PBKDF2 (`make_password`/`check_password`).
- Object-level access: every requester/donor view checks the session id against the URL id (no IDOR found); staff views use `staff_required`; cron uses a constant-time secret compare.
- Session is flushed on login (no fixation). Forgot-password never reveals whether an email exists.

## Known limitations / recommended next
- Rate limits use in-memory cache: on Vercel each serverless instance has its own counters. For strict limits use a shared cache (Upstash/Redis or DB cache).
- CSP still allows `'unsafe-inline'` scripts because templates use inline `<script>`. Move scripts to files + nonces to remove it.
- Leaflet / Chart.js load from CDNs without SRI hashes – add `integrity=` or self-host.
- Consider Argon2 (`argon2-cffi`) as the first password hasher; PBKDF2 is acceptable.
- Add 2FA for staff accounts; enable Neon IP/branch protections.
- Uploaded proofs live on local disk: on Vercel they will be lost – move to private object storage (S3/R2, signed URLs).

## Do this next
```bash
pip install -U -r requirements.txt
pip install pip-audit && pip-audit -r requirements.txt
python manage.py check --deploy
python manage.py test DONOR
python manage.py collectstatic --noinput
```

## Update 2 – speed
- Registration no longer waits for the external geocoding service (the cause of the slow save). The account is saved at once; the map location is looked up by a separate background request (`/location/refresh/`) right after the dashboard opens. Geocoding now has a 4 s timeout and one retry (was up to ~7 s of stalls).
- Match search geocodes at most 5 un-located donors per request.
- Gzip responses, render-blocking CSS `@import` replaced by preconnect + `<link>`, email timeout 10 s.
