# DefendMe v1

Students upload a PDF of their own finance work, answer 8 Claude-written questions about it on camera, and get private feedback. Built from the DefendMe v1 PRD.

Everything lives under `/product`. Opening `/` sends you to log in, then to the dashboard. There is no public marketing page; sign-up is linked from the login page.

## Run it locally (5 minutes, no keys needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then delete every line except SECRET_KEY and ADMIN_EMAILS
python wsgi.py                # http://localhost:5000
```

With no keys set, the app runs in **mock mode**. You get sample questions, a placeholder transcript and sample feedback, files are saved to `instance/storage/`, the database is a local SQLite file, and emails print to the terminal. That's enough to click through the whole flow, including recording in the browser.

Run the tests: `pip install pytest && python -m pytest -q tests`

## Go live for the first students

### 1. Supabase (database + file storage)
1. Create a project in an **EU or UK region** (e.g. London `eu-west-2`).
2. **Storage → New bucket** → name `defendme`, **Public: off**.
3. **Project settings → Database → Connection string → URI** (use the *pooler* one) → `DATABASE_URL`.
4. **Project settings → API** → Project URL → `SUPABASE_URL`, `service_role` key → `SUPABASE_SERVICE_KEY` (server only, never in the browser).

Tables are created automatically on first start.

### 2. API keys
| Env var | Where | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | platform.claude.com → API keys | Add billing and a monthly spend limit, with an alert at 80% |
| `OPENAI_API_KEY` | platform.openai.com | Used only for speech-to-text (Whisper). Roughly $0.006 per minute |
| `RESEND_API_KEY` | resend.com | Verify the vantedgeorg.com domain so emails don't land in spam |

Also set `SECRET_KEY` (long random string), `BASE_URL`, `SECURE_COOKIES=true`, `ADMIN_EMAILS` (who gets `/product/admin`) and `ADMIN_ALERT_EMAIL`.

### 3. Deploy
Any host that runs Python works. Render is the simplest option:
- New **Web Service** from the GitHub repo, region Frankfurt
- Build `pip install -r requirements.txt`
- Start `gunicorn wsgi:app --workers 1 --threads 8 --timeout 180`
- Add the env vars above

`INLINE_WORKER=true` runs background jobs inside the web process. That's fine for the first 10 to 50 students. For more, set it to `false` and add a **Background Worker** that runs `python worker.py`. Workers claim jobs atomically, so you can run several.

### 4. Before inviting students
- Replace the draft text on `/privacy` and `/terms` (`app/templates/public/legal.html`), and have it checked.
- Log in with an `ADMIN_EMAILS` account and run one full defence with each of the two test reports (Stripe/PayPal deal note, Lululemon initiation).
- Review the questions and feedback at `/product/admin` → Sessions → Open.

## How it works

```
upload PDF ─► checks 1–7 (pdfcheck.py) ─► attempt: generating_questions
worker ─► Claude call 1 (prompts/questions_v1.txt) ─► in_progress | file_rejected (not finance / not English) | generation_failed (retry button)
browser records each answer (MediaRecorder) ─► uploads right after Stop, with retry
Finish ─► processing ─► worker: transcribe 8 answers ─► Claude call 2 (prompts/feedback_v1.txt) ─► feedback_ready + email
```

| File | What it does |
|---|---|
| `app/config.py` | All settings, work types and interviewer personas |
| `app/pdfcheck.py` | PRD section 9 checks 1–7, text extraction with `[Page n]` markers |
| `app/ai.py` | Claude calls, JSON validation + one retry, cost logging, mock mode |
| `app/jobs.py` | Background jobs (database-backed, no Redis) |
| `app/portal.py` | Student app: onboarding, upload, session, feedback, My defences, profile, export/delete |
| `app/admin.py` | Traction, funnel, retention, ratings, cost, sessions, students, CSV export, delete user |
| `app/storage.py` | Supabase Storage (private bucket, 15-minute signed URLs) or local disk |
| `prompts/` | Versioned prompts. Xuenna edits these; bump `PROMPT_VERSION` to switch |

**Privacy built in:** ownership is checked on every file, recording and feedback request; storage is private and served by signed URLs; uploaded text and transcripts are wrapped in tags and the model is told to ignore instructions inside them; names and emails are never sent to Claude; deleting a defence or an account removes its files from storage immediately.

## Not in this build (from the PRD's should-have and later lists)
- Case library and Resources pages (the CV defence *is* built, as a work type)
- Invite-a-friend link on the dashboard (`?ref=CODE` is already captured at sign-up; only the UI is missing)
- Nightly `daily_metrics` job. The admin dashboard computes everything live, which is fine for the first few hundred students
- "Download my data" downloads the ZIP directly instead of emailing a link
- Follow-up questions (V2). `questions.parent_question_id` is already in the schema

## Merging into vantedgeorg.com later
Copy `app/` modules in as blueprints (`auth`, `portal`, `admin` keep the `/product` prefix), merge `app.css` tokens with the site's, and drop the `/` redirect in `public.py` (it points at the dashboard).
