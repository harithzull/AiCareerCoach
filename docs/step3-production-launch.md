# Step 3 Production Launch Guide (Beginner-Friendly)

This guide walks you through deploying **CareerCoach** live on **Render** (easiest first deploy, with Managed PostgreSQL + free automatic HTTPS) — or via Docker on Railway / Fly.io / any VPS.

---

## 1. Before You Deploy (5-Minute Hygiene Check)

1. Push your `step1/core-product-cohesion` branch (or merge it into `main`) to GitHub.
2. Delete old local SQLite backups (`db.sqlite3.phase*-backup-*`) from your local folder if you no longer need them (they are already `.gitignore`d and never pushed).
3. Never reuse any old `DJANGO_SECRET_KEY` from local development. Render generates a fresh cryptographically random secret automatically via `render.yaml`.

---

## 2. Deploy on Render in ~10 Minutes (Recommended First Deploy)

1. Create a free account at [render.com](https://render.com) and connect your GitHub account.
2. Click **New + → Blueprint**, select your `Ai Career Coach` repository, and select the branch containing `render.yaml`.
3. Render reads `render.yaml` and automatically creates:
   - **careercoach-db** (Managed PostgreSQL)
   - **careercoach-web** (Python 3.13 + Gunicorn + WhiteNoise + `/healthz/` check)
4. Fill in the prompted environment variables:
   - `DJANGO_ALLOWED_HOSTS`: Set to your Render hostname (e.g., `careercoach-web.onrender.com` — add your custom domain later comma-separated, e.g., `careercoach-web.onrender.com,careercoach.my`).
   - `GROQ_API_KEY`: Paste your Groq API key (also set a monthly spend cap inside your Groq Console!).
   - Leave optional keys blank at first if you want to verify the core app immediately, then add Google OAuth, Email SMTP, and R2 right after!
5. Click **Apply**. Render will:
   - Install lean web dependencies from `requirements-web.txt` (~250 MB, zero PyTorch bloat)
   - Collect static files (`collectstatic --noinput`)
   - Run `migrate`, `import_data`, and `seed_career_enrichment` automatically
   - Start Gunicorn and verify `/healthz/` returns `{"status": "ok"}`.

---

## 3. Enable Persistent Private Resume Storage (Cloudflare R2 — Free Tier)

Render's default container filesystem resets on redeploys. Before inviting external users to upload resumes, connect a private **Cloudflare R2** bucket (10 GB/month free, zero egress fees):

1. In Cloudflare Dashboard → **R2 Object Storage → Create bucket** (e.g., `careercoach-resumes-private`). Keep **Public Access DISABLED**.
2. Create an **R2 API Token** with **Object Read & Write** permission scoped strictly to that bucket.
3. In Render → **careercoach-web → Environment**, set:
   - `RESUME_STORAGE_BACKEND=s3`
   - `RESUME_S3_BUCKET=careercoach-resumes-private`
   - `RESUME_S3_ENDPOINT_URL=https://<YOUR_ACCOUNT_ID>.r2.cloudflarestorage.com`
   - `RESUME_S3_REGION=auto`
   - `RESUME_S3_ACCESS_KEY_ID=<your-r2-access-key>`
   - `RESUME_S3_SECRET_ACCESS_KEY=<your-r2-secret-key>`
4. Redeploy and test uploading + downloading + deleting a test PDF resume.

---

## 4. Enable Google Sign-In

1. Open [Google Cloud Console → APIs & Services → Credentials](https://console.cloud.google.com/apis/credentials).
2. Configure the **OAuth Consent Screen** (External, scopes: `openid`, `email`, `profile`; link your `/privacy/` and `/terms/` URLs).
3. Click **Create Credentials → OAuth Client ID → Web application**.
4. Under **Authorized redirect URIs**, add:
   - `https://<your-live-domain>/accounts/google/callback/`
   - (Optional local dev): `http://127.0.0.1:8000/accounts/google/callback/`
5. Copy **Client ID** and **Client Secret** into Render environment variables:
   - `GOOGLE_OAUTH_CLIENT_ID`
   - `GOOGLE_OAUTH_CLIENT_SECRET`
6. The **"Continue with Google"** button appears automatically on Sign In and Register!

---

## 5. Enable Real Emails (Password Reset & Verification)

Use **Resend** or **Brevo** (both have generous free tiers for transactional emails):
- `EMAIL_HOST` (e.g., `smtp.resend.com` or `smtp-relay.brevo.com`)
- `EMAIL_PORT=587`
- `EMAIL_USE_TLS=true`
- `EMAIL_HOST_USER`
- `EMAIL_HOST_PASSWORD`
- `DEFAULT_FROM_EMAIL=CareerCoach <noreply@yourdomain.com>`

---

## 6. Optional Safety & Monitoring Extras

- **Bot Protection:** Create a free Cloudflare Turnstile widget and set `TURNSTILE_SITE_KEY` + `TURNSTILE_SECRET_KEY`.
- **Error Tracking:** Create a free Sentry project and set `SENTRY_DSN` (`send_default_pii=False` is enforced automatically).
- **Scheduled Maintenance:** Schedule a daily cron job (Render Cron Job or GitHub Actions) running:
  ```bash
  python manage.py cleanup_security_counters
  python manage.py cleanup_resume_uploads
  ```

---

## 7. Post-Deploy Smoke Test Checklist

Before sharing your live URL publicly, verify each item on the live HTTPS domain:
- [ ] `GET /healthz/` returns `200 {"status": "ok"}`
- [ ] `/` landing page, `/demo/`, `/privacy/`, `/terms/`, `/ai-disclosure/` load cleanly with zero console errors
- [ ] Create an account (and test **Continue with Google** if configured)
- [ ] Test **Forgot Password** email delivery
- [ ] Complete Profile (`Career Changer` + `Student`), Assessment 2.0, and check Explainable Career Matches
- [ ] Upload a real PDF/DOCX resume -> Analyze -> Confirm a skill -> Activate for guidance -> Verify match updates -> Delete resume
- [ ] Run a Job Description Match + Mock Interview + Coach Chat stream + Career Plan PDF download
- [ ] Test **Account & Privacy → Download my data (.json)** and **Permanently delete account** on a test account
- [ ] Run `python manage.py check --deploy` inside the live Render shell
