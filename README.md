# KaamOS

> Track 05: Stop Procrastinating

AI Operationa manager supporting multiple languages (due to the intrinsic capabilities of sarvam AI).

What it does: Handles the administrative sides of the business like:

1. Customer Calls
2. Creates tickets
3. Schedules jobs
4. Checks payments

## Features (MVP)

> Implement around 3 or 4 at least

| Feature | What it does |
| :---: | :---: |
| Receptionist (implement) | Answer calls |
| Lead Manager (implement) | Captures customer requirements, creates ticket |
| Smart Scheduler (implement) | Appointments |
| Voice to invoice | Voice notes to invoices |
| Payment follow ups (implement) | Follow up on pending payments |
| Business Briefing | Daily spoken summary to owner |

## Business Model

### Tier system

1. Sodium: Low tier, access to minimal features, bookings + voice assistant. `Rs. 699/month`
2. Potassium: Medium Tier, jobs, invoices, follow-ups. `Rs. 1499/month`
3. Caesium: Multiple agents, jobs, invoices, follow ups, analytics, full feature set. `Rs. 2999/month`

## Functions

01. Job Recovery Engine
    - Detects stalled jobs, pending approvals, delayed work and missed payments. Recommends or initiates the next appropriate action.

02. Service Memory Passport
    - Maintains the history of each customer, appliance and service visit.

03. Voice-to-Action Workforce
    - Converts multilingual technician voice notes into structured business operations.

## API

The Flask app serves the dashboard at `/` and provides JSON endpoints:

| Endpoint | Purpose |
| :--- | :--- |
| `GET /api/health` | Basic app health check |
| `POST /api/auth/register` | Register a customer account |
| `POST /api/auth/login` | Exchange email/password for a one-hour JWT access token |
| `GET /api/auth/me` | Return the authenticated user's profile |
| `GET, POST /api/users` | List users or create accounts (owner/admin restricted) |
| `GET, POST /api/customers` | List or create customer payment records |
| `GET, POST /api/services` | List or create services |
| `GET, POST /api/tickets` | List or schedule jobs; list accepts `customer_id` and `status` filters |
| `GET, PATCH /api/tickets/<ticket_id>` | Read or update a job's status, technician, schedule, equipment, or feedback |
| `POST /api/receptionist/respond` | Draft a localized reply to a customer inquiry |
| `POST /api/voice/converse` | Transcribe audio and reply or book a job |
| `POST /api/leads/extract` | Extract lead details from a transcript using Sarvam |
| `POST /api/voice/transcribe` | Transcribe an uploaded audio file; send multipart field `audio` |
| `POST /api/voice/invoice` | Structure a technician voice-note transcript into invoice fields |
| `POST /api/voice/speak` | Convert text to speech; returns base64 audio chunks |
| `GET, POST /api/payments` | List or record payments |
| `PATCH /api/payments/<payment_id>` | Update a payment's status |
| `POST /api/payments/<payment_id>/follow-up` | Draft a localized reminder for an unpaid payment |
| `GET /api/briefing` | Generate a daily briefing; optional `date` and `language_code` query parameters |
| `GET /api/recovery` | Find stalled jobs and overdue payments |
| `GET, POST /api/equipment` | List equipment or create an equipment record |
| `GET, POST /api/equipment/<equipment_id>/history` | Read or add service-history records |

Send JSON request bodies with `Content-Type: application/json`, except for audio
transcription, which uses `multipart/form-data`. Ticket `customer_id` values
refer to `users.id` with the customer role; payment `customer_id` values refer
to the separate `customers` table. Ticket creation also requires an existing
service. Linking equipment to a completed ticket records a service-history
event; authorized staff can also add a manual history record. The ticket detail
page displays the linked equipment's previous service records.

Voice transcription uses Sarvam Dictate's short-clip endpoint first and
automatically switches to its job API for recordings longer than 30 seconds
(up to one hour). The request waits up to five minutes for that job to finish.

## Authentication and roles

Set `JWT_SECRET_KEY` in `.env` to a unique random value of at least 32
characters. Generate one with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`. Do not reuse the
database password or commit the generated secret.

Create the first owner using `python -m flask --app app create-owner`; the command prompts
for account details and a password. Customers may self-register, but privileged
roles cannot. Owners can create any role, while admins can create technician
and customer accounts. The accepted role values are `owner`, `Admin`,
`Technician`, and `Customer`. Passwords are hashed and never returned by the
API.

After login, send the returned token on protected routes as
`Authorization: Bearer <access_token>`. Tokens expire after one hour. Health,
login, and customer registration are public; all other API routes require a
valid token. Owners/admins manage customer, service, and payment records and
access business briefings/recovery reports. Technicians can access only their
assigned tickets and associated equipment history. Customers can access only
their own tickets, create tickets for themselves, and leave feedback on
completed tickets. The receptionist endpoint is available to any authenticated
role.

By 
Abihimanyu and Sathyaseelan
