# Blood Connect - Django Blood Donor Project
#readme

## Features

- Donor registration
- Requester registration with proof document + admin verification
- Blood requests created only by verified (approved) requesters
- Automatic blood-group matching: a new blood request is sent to every eligible donor
- Donor availability rules (accepted request / 2-month post-donation cooldown), enforced in the backend
- Address-based geocoding using OpenStreetMap Nominatim
- Saved latitude/longitude so donors do not need to enter coordinates
- Leaflet map with hospital + multiple donor markers
- Distance-based donor matching score
- Donor dashboard: accept, reject or cancel an accepted request
- Requester dashboard: track requests, cancel a donor request or a whole blood request
- Donor contact information is shown to requester only after acceptance
- Admin pages for donors, requesters (verification) and blood requests (donation completion)

## What's new

| Feature | How it works |
|---|---|
| **Requester types** | Register as *Patient Attendant*, *Blood Bank / Hospital* or *NGO*. Each gets its own registration rules and dashboard wording. |
| **Attendant verification** | A Patient Attendant must upload a document from the hospital (admission slip, doctor's blood slip or hospital request letter - an ID card is not accepted) *and* confirm their email with a 6-digit code (10 min validity, 5 attempts, 60 s resend limit, only a hash is stored). The code only proves the email is real: **an admin must review the document before the attendant can create requests**, and staff cannot approve an attendant whose email is unverified or who has no document. An attendant may have at most `ATTENDANT_MAX_ACTIVE_NEEDS` (3) live requests. Hospitals / blood banks / NGOs upload their licence / registration as before. |
| **Request expiry** | A request nobody accepts expires after 6 h (Urgent / Critical) or 12 h (Normal) - see `NEED_EXPIRY_HOURS` in settings. Pending donor requests are released, donors are never contacted again, and the requester is emailed. A request with an accepted donor never expires. |
| **Urgency levels** | *Normal*, *Urgent* and *Critical* (formerly "Emergency"; old rows are renamed by migration `0016`). A request is no longer sent to every donor at once - the best-ranked donors are alerted in **waves** (`DISPATCH_WAVES` in settings): Critical alerts 25 donors immediately and 25 more every 10 min, Urgent 10 now and 10 more every 30 min, Normal 5 now and 5 more every 2 h, until someone accepts or the request expires. Critical emails are marked `[CRITICAL]`. |
| **Radius filter** | The donor page has *5 km / 10 km / 20 km / Any distance* buttons. They filter the list and the map instantly, draw the circle on the map and can be linked (`?radius=10`). Leaflet + OpenStreetMap, no paid API. |
| **Smart donor ranking** | Every donor gets a 0-100 score (see below). Distance uses the **Haversine formula** (`DONOR/ranking.py`). The requester sees a *Why this rank?* breakdown on each card. |
| **Admin analytics** | Staff panel -> Analytics: Chart.js charts for requests by blood group, fulfilled vs expired / cancelled, average donor response time, requests per day. |
| **Donor history** | Donor -> My History: donations, accepted requests, lives saved, badges (First drop, 3 / 5 / 10 / 25 lives saved, Always ready) and a PDF certificate per confirmed donation. |
| **Cooldown reminder** | The day the 2-month rest ends the donor gets "Ab aap dobara donate kar sakte hain." by email (retried if SMTP fails, never sent twice). |

### Smart donor ranking

| Part | Max | How it is worked out |
|---|---|---|
| Distance | 40 | Haversine distance to the hospital; 40 pts at 0 km falling in a straight line to 0 pts at 25 km. |
| Rest | 25 | Days since the last donation, up to 180 days (the 2-month rest is a floor). Never donated counts as about 108 days. |
| Said yes before | 20 | Smoothed acceptance rate `(accepted + 1) / (answered + 2)`, so new donors start in the middle. Requests that were withdrawn before the donor answered do not count against them. |
| Experience | 15 | Donations really completed, up to 5. |

The weights are constants at the top of `DONOR/ranking.py`. The same score decides **who is alerted first** (waves above) and the order on the requester's donor page.

### Scheduled jobs

Expiry and reminder emails are time-based. They run (a) lazily whenever a donor / requester opens
their pages, (b) from `GET /cron/maintenance/` and (c) with `python manage.py run_maintenance`.

* Waves of donor alerts (see *Urgency levels*) are also advanced by these jobs, so a Critical request widens every 10 min only if the job runs that often (or someone opens a page). On Vercel Hobby the daily schedule means: use an external scheduler hitting `/cron/maintenance/` every 5-10 min, or Vercel Pro.
* **Vercel**: set `CRON_SECRET` in the project's environment variables. `vercel.json` already
  schedules the endpoint daily (Hobby plans allow one run per day; on Pro use e.g. `0 * * * *`
  for hourly).
* **Other hosts**: run `python manage.py run_maintenance` from cron every hour.
* Optional: `SITE_URL=https://your-domain` adds links to emails.

## Important workflow

### 1. Requester registration (verification only)

A requester registers with **email, phone, hospital name, city, proof document type,
proof document upload, password and confirm password** - nothing else. No blood group
is asked here.

- Proof: PDF/JPG/JPEG/PNG/WEBP, max 5 MB, content checked, stored under a random name.
- The account starts as **Pending**. Until an admin approves it, every requester feature
  (create blood request, find/contact donors, cancel, ...) is refused by the server
  (HTTP 403 with "Requester verification is required before creating a blood request.").
- Admin Panel -> Requesters: review email, phone, hospital, city, proof type, the uploaded
  proof, registration time and status, then **Approve / Verify** or **Reject** (with a reason).
  The approving/rejecting admin and the time are stored.

### 2. Blood request (after approval)

An approved requester clicks **New Blood Request** and chooses the **required blood group**
(plus units, urgency, date/time, patient). The system automatically creates a request for
every eligible donor of that blood group - no manual sending by the admin.

### 3. Donor availability rules

A donor receives new requests, and is shown to requesters and on the map, only if:

| Situation | Donor is |
|---|---|
| Accepted a request and the donation is not completed/cancelled | **Unavailable** |
| Donation completed and the 2-month cooldown has not ended | **Unavailable** |
| Request cancelled (by donor, requester or admin) and no donation happened | **Available again** |
| 2-month cooldown ended | **Available again** |

Accepting a request is **not** a donation. An admin confirms the real donation in
Admin -> Blood requests -> *Mark donation completed* (with the actual donation date). The
next available date is exactly two calendar months later (6 Oct -> 6 Dec). Availability is
derived from the data (see `eligible_donors()` in `DONOR/models.py`), so it does not depend on
a background job.

## Setup

Open a terminal inside the folder containing `manage.py`.

### 1. Create and activate a virtual environment

Windows:

```bash
python -m venv venv
venv\Scripts\activate
```

macOS/Linux:

```bash
python3 -m venv venv
source venv/bin/activate
```

### 2. Install packages

```bash
pip install -r requirements.txt
```

### 3. Apply migrations

```bash
python manage.py migrate
```

This applies all migrations, including `0013`/`0014` (requester verification audit fields and donor-request lifecycle timestamps) and `0016` (Emergency -> Critical, hospital document types). Existing data is kept; the old rejection data is moved to the new `rejected_*` fields automatically.

### 4. Optional: create admin user

```bash
python manage.py createsuperuser
```

### 5. Run the server

```bash
python manage.py runserver
```

Open:

```text
http://127.0.0.1:8000/
```

## Notes about the donor dashboard

This version uses the Django session created during donor registration to open the donor dashboard. It is suitable for the current project/demo flow.

For a production deployment, add Django authentication so donors and requesters have real accounts and only the authenticated donor can access their requests.

## Geocoding

The project uses OpenStreetMap Nominatim through `geopy`.

Users enter normal locations such as:

- Johar Town, Lahore
- Model Town, Lahore
- Shaukat Khanum Hospital, Lahore

They do not enter latitude/longitude manually.

Coordinates are saved in the database after successful geocoding, so the app does not repeatedly geocode the same donor/requester on every page load.

## Database

The project currently contains the SQLite database that was included in the uploaded project. Run:

```bash
python manage.py migrate
```

before starting the updated application.


## Running the tests

```bash
python manage.py test DONOR
```

Geocoding is mocked and uploads go to a temporary folder, so the tests need no network. Run them
with `DATABASE_URL` unset (or pointing to a throw-away database) - never against production data.

## Vercel deployment

This project uses PostgreSQL in production. SQLite is only a local-development fallback.

In Vercel, open **Project Settings -> Environment Variables** and add these variables for **Production** (and Preview if you use preview deployments):

```text
DJANGO_SECRET_KEY=<a-long-random-secret>
DATABASE_URL=<your-hosted-postgresql-connection-string>
```

Do not upload or commit `.env`. The repository contains `.env.example` only.

After changing environment variables, redeploy the project. The Vercel runtime automatically sets `VERCEL=1`; the Django settings use that to require the production database and secret key.

The project also requires `geopy` at runtime for the donor/requester location matching logic, so it is included in `requirements.txt`.

### Proof documents on Vercel

Requester proof documents are saved with Django's default file storage (the local `media/`
folder). Vercel's filesystem is read-only/ephemeral, so for production configure persistent
object storage (for example S3-compatible storage via `STORAGES["default"]`). Proof files are only
ever served through the staff-only admin view, never as public URLs.
