"""
KaamOS domain utilities built on the sarvamai voice/text primitives.

Implements the hackathon MVP features:

* Lead Manager      - capture customer requirements from a call -> ticket fields
* Voice-to-Invoice  - structure a technician voice note -> invoice fields
* Business Briefing - daily spoken summary for the business owner
* Job Recovery      - flag stalled jobs, pending approvals, delayed work,
                      missed payments and suggest next actions
* Payment Follow-ups- draft translated follow-up messages for customers

Functions operate on plain dicts *or* SQLAlchemy model instances (User,
Customer, Ticket, Payment from models.py) through a small duck-typing helper,
so this module never imports the Flask app or touches app.py.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Union

if TYPE_CHECKING:
    from models import Customer, Payment, Ticket, User  # noqa: F401

from . import DEFAULT_LANGUAGE, get_client, normalize_language_code
from .text import chat_completion, json_chat, translate_text

# Ticket statuses that indicate a job has not yet reached completion.
_OPEN_STATUSES = {"new", "created", "technician assigned", "in progress", "estimate/approval"}

# Statuses considered stalled when they have not moved for a while.
_STALLED_STATUSES = {"new", "created", "technician assigned", "estimate/approval"}

# Hours after which an open job is considered stalled.
_STALLED_HOURS = 48
# Days after which an in-progress job is considered delayed.
_DELAYED_DAYS = 7


def _get(obj: Union[dict, Any], name: str, default: Any = None) -> Any:
    """Read an attribute from a dict or an object, returning ``default`` if absent."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _to_dict(obj: Union[dict, Any]) -> dict:
    if isinstance(obj, dict):
        return obj
    return {k: getattr(obj, k) for k in obj.__dict__ if not k.startswith("_")} if hasattr(obj, "__dict__") else {}


def _is_iso(value: Any) -> bool:
    return isinstance(value, (str, datetime, date))


def _parse_instant(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Lead Manager
# ---------------------------------------------------------------------------

def extract_lead_details(
    transcript: str,
    *,
    language_code: str = DEFAULT_LANGUAGE,
) -> Dict[str, Any]:
    """Lead Manager: extract customer requirements from a call transcript.

    Uses Sarvam chat (sarvam-105b-conversations) to read a multilingual
    transcript and return structured ticket fields. Returns a dict with keys:

    ``customer_name``, ``phone``, ``service_required``, ``locality``,
    ``preferred_time``, ``contact_details``, ``issue_description``,
    ``suggested_status`` (one of ``new``/``created``).

    Missing fields are returned as empty strings. Never raises on bad JSON -
    it degrades gracefully to empty values.
    """
    if not transcript or not transcript.strip():
        return {
            "customer_name": "",
            "phone": "",
            "service_required": "",
            "locality": "",
            "preferred_time": "",
            "contact_details": "",
            "issue_description": transcript or "",
            "suggested_status": "new",
        }

    resolved_language = normalize_language_code(language_code)
    system_prompt = (
        "You are KaamOS's Lead Manager for a small service business (AC "
        "repair, electrician, plumbing, appliance repair). Read the customer "
        "call transcript (may be in Hindi, Kannada, Tamil, English or code-mix) "
        "and extract the lead into JSON. Output ONLY valid JSON, no markdown.\n"
        "The customer was explicitly asked to state their name, address, "
        "service request, and phone number. Extract these fields carefully:\n"
        "customer_name (name), phone (phone number), service_required (service "
        "requested), locality (address/location), preferred_time, "
        "contact_details, issue_description, suggested_status ('new' or "
        "'created'). Write issue_description as a concise technician-ready "
        "summary, not a verbatim copy of the conversation. Include the "
        "reported symptom and requested work, omit greetings/contact details, "
        "and do not add facts that were not stated. Keep it in the customer's "
        "language. Omit unknown fields as empty strings."
    )
    user_prompt = (
        f"Language: {resolved_language}\nTranscript:\n\"\"\"{transcript}\"\"\""
    )

    raw = json_chat(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.3,
    )
    return _parse_json(raw, {
        "customer_name": "",
        "phone": "",
        "service_required": "",
        "locality": "",
        "preferred_time": "",
        "contact_details": "",
        "issue_description": transcript,
        "suggested_status": "new",
    })


def summarize_service_issue(
    transcript: str,
    *,
    language_code: str = DEFAULT_LANGUAGE,
) -> str:
    """Turn a call transcript into a concise, technician-ready work description."""
    if not transcript or not transcript.strip():
        return ""
    language = normalize_language_code(language_code)
    summary = chat_completion(
        messages=[
            {
                "role": "system",
                "content": (
                    "Rewrite the customer's message as one concise service-job "
                    "description for a technician. Do not copy the dialogue "
                    "verbatim. Keep the customer's language, preserve stated "
                    "symptoms and requested work, omit greetings and personal "
                    "details, and do not infer causes, repairs, or facts. Output "
                    "only the description."
                ),
            },
            {
                "role": "user",
                "content": f"Language: {language}\nCustomer message: {transcript.strip()}",
            },
        ],
        temperature=0.2,
        max_tokens=120,
    ).strip().strip('"')
    return summary or transcript.strip()


# ---------------------------------------------------------------------------
# Voice-to-Invoice
# ---------------------------------------------------------------------------

def voice_note_to_invoice_fields(
    transcript: str,
    *,
    language_code: str = DEFAULT_LANGUAGE,
) -> Dict[str, Any]:
    """Voice-to-Invoice: structure a technician voice note into invoice fields.

    Example voice note: "Rajajinagar job completed, changed capacitor, collect
    1800."

    Returns a dict with keys: ``customer_name``/``location``, ``job_completed``
    (bool), ``work_done``, ``items`` (list of parts replaced), ``amount``
    (float), ``currency`` (``"INR"``), ``payment_status`` (``"pending"``/
    ``"paid"``), ``suggested_maintenance_reminder`` (days) and
    ``raw_transcript``. Degrades gracefully on bad JSON.
    """
    if not transcript or not transcript.strip():
        return {
            "customer_name": "",
            "location": "",
            "job_completed": False,
            "work_done": "",
            "items": [],
            "amount": 0.0,
            "currency": "INR",
            "payment_status": "pending",
            "suggested_maintenance_reminder_days": 90,
            "raw_transcript": transcript or "",
        }

    resolved_language = normalize_language_code(language_code)
    system_prompt = (
        "You are KaamOS's Voice-to-Invoice assistant. A technician dictates a "
        "completed job voice note (may be in Hindi, Kannada, Tamil, English or "
        "code-mix). Turn it into structured invoice JSON. Output ONLY valid "
        "JSON, no markdown.\n"
        "Fields: customer_name, location, job_completed (bool), work_done, "
        "items (list of parts replaced), amount (number), currency (\"INR\"), "
        "payment_status (\"pending\" or \"paid\"), "
        "suggested_maintenance_reminder_days (number, default 90)."
    )
    user_prompt = (
        f"Language: {resolved_language}\nVoice note:\n\"\"\"{transcript}\"\"\""
    )

    raw = json_chat(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.3,
    )
    fields = _parse_json(raw, {
        "customer_name": "",
        "location": "",
        "job_completed": False,
        "work_done": transcript,
        "items": [],
        "amount": 0.0,
        "currency": "INR",
        "payment_status": "pending",
        "suggested_maintenance_reminder_days": 90,
    })
    fields["raw_transcript"] = transcript
    return fields


# ---------------------------------------------------------------------------
# Business Briefing
# ---------------------------------------------------------------------------

def daily_business_briefing(
    tickets: Sequence[Union[dict, Any]],
    payments: Sequence[Union[dict, Any]],
    customers: Optional[Sequence[Union[dict, Any]]] = None,
    *,
    language_code: str = DEFAULT_LANGUAGE,
) -> str:
    """Business Briefing: a daily spoken summary for the business owner.

    Summarises today's tickets, their statuses and pending payments into a
    short, speakable summary in the owner's language (via Sarvam chat +
    translation if needed). Returns the summary text.
    """
    resolved_language = normalize_language_code(language_code)

    ticket_summaries = []
    for t in tickets or []:
        ticket_summaries.append(
            {
                "id": _get(t, "id"),
                "customer": _get(t, "customer_id"),
                "technician": _get(t, "technician_id"),
                "service": _get(t, "service_id"),
                "status": _get(t, "status"),
                "started": str(_get(t, "start_date_time")),
                "description": _get(t, "description"),
            }
        )

    payment_summaries = []
    for p in payments or []:
        payment_summaries.append(
            {
                "id": _get(p, "id"),
                "ticket": _get(p, "ticket_id"),
                "customer": _get(p, "customer_id"),
                "status": _get(p, "status"),
                "due_date": str(_get(p, "due_date")),
                "amount": _get(p, "amount"),
            }
        )

    system_prompt = (
        "You are KaamOS, an AI operations manager for a small service "
        "business. Write a short, friendly, spoken daily briefing for the "
        "business owner covering: jobs booked today, jobs in progress, jobs "
        "completed, and pending payments/amounts to collect. Keep it under "
        "60 seconds when spoken, plain text, no markdown, no bullet symbols "
        "that sound awkward aloud."
    )
    user_prompt = (
        f"Language: {resolved_language}\n"
        f"Tickets: {json.dumps(ticket_summaries, ensure_ascii=False)}\n"
        f"Payments: {json.dumps(payment_summaries, ensure_ascii=False)}\n"
    )

    summary = chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        model="sarvam-105b-conversations",
        temperature=0.5,
    )

    # If the owner speaks a language other than English, translate the
    # briefing into it so it can be spoken directly.
    if resolved_language != "en-IN":
        try:
            return translate_text(summary, source_language_code="en-IN", target_language_code=resolved_language)
        except Exception:
            return summary
    return summary


# ---------------------------------------------------------------------------
# Job Recovery Engine
# ---------------------------------------------------------------------------

def find_stalled_jobs_and_payments(
    tickets: Sequence[Union[dict, Any]],
    payments: Sequence[Union[dict, Any]],
    *,
    reference_time: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Job Recovery Engine: flag stalled jobs, pending approvals, delayed work,
    missed payments and suggest the next action for each.

    Deterministic rules (no API call):

    * Ticket open (new/created/technician assigned) and untouched > 48h
      -> stalled, action: assign a technician / call the customer.
    * Ticket in estimate/approval and untouched > 48h
      -> pending approval, action: follow up with the customer.
    * Ticket in progress > 7 days
      -> delayed work, action: check with the technician.
    * Payment unpaid and due date passed
      -> missed payment, action: send a payment follow-up.

    Returns a list of dicts: ``kind``, ``ticket_id``, ``customer_id``,
    ``technician_id``, ``amount``, ``due_date``, ``reason``, ``suggested_action``,
    ``severity`` (``high``/``medium``).
    """
    now = reference_time or datetime.utcnow()
    today = date.today()
    flagged: List[Dict[str, Any]] = []

    for t in tickets or []:
        status = str(_get(t, "status", "")).strip().lower()
        started = _parse_instant(_get(t, "start_date_time"))
        ticket_id = _get(t, "id")
        customer_id = _get(t, "customer_id")
        technician_id = _get(t, "technician_id")

        if status in _STALLED_STATUSES and started is not None:
            age = now - started
            if age > timedelta(hours=_STALLED_HOURS):
                flagged.append({
                    "kind": "stalled_job",
                    "ticket_id": ticket_id,
                    "customer_id": customer_id,
                    "technician_id": technician_id,
                    "reason": f"Job '{status}' untouched for {int(age.total_seconds() // 3600)}h.",
                    "suggested_action": "Assign a technician or call the customer to confirm.",
                    "severity": "high" if age > timedelta(hours=96) else "medium",
                })
        elif status == "in progress" and started is not None:
            age = now - started
            if age > timedelta(days=_DELAYED_DAYS):
                flagged.append({
                    "kind": "delayed_work",
                    "ticket_id": ticket_id,
                    "customer_id": customer_id,
                    "technician_id": technician_id,
                    "reason": f"Job in progress for {age.days} day(s).",
                    "suggested_action": "Check with the technician for blockers.",
                    "severity": "medium",
                })
        elif status == "estimate/approval" and started is not None:
            age = now - started
            if age > timedelta(hours=_STALLED_HOURS):
                flagged.append({
                    "kind": "pending_approval",
                    "ticket_id": ticket_id,
                    "customer_id": customer_id,
                    "technician_id": technician_id,
                    "reason": "Estimate awaiting customer approval for over 48h.",
                    "suggested_action": "Follow up with the customer for approval.",
                    "severity": "medium",
                })

    for p in payments or []:
        status = str(_get(p, "status", "")).strip().lower()
        due = _parse_instant(_get(p, "due_date"))
        if status not in {"paid", "completed"} and due is not None and due.date() < today:
            flagged.append({
                "kind": "missed_payment",
                "ticket_id": _get(p, "ticket_id"),
                "customer_id": _get(p, "customer_id"),
                "technician_id": None,
                "amount": _get(p, "amount"),
                "due_date": str(due.date()),
                "reason": f"Payment of {_get(p, 'amount')} was due on {due.date()} and is still {status}.",
                "suggested_action": "Send the customer a payment follow-up reminder.",
                "severity": "high",
            })

    return flagged


def draft_payment_follow_up(
    flagged_payment: Dict[str, Any],
    customer_name: str = "Valued Customer",
    *,
    language_code: str = DEFAULT_LANGUAGE,
) -> str:
    """Payment Follow-ups: draft a polite payment reminder message.

    Uses Sarvam chat to draft the reminder, then translates it into the
    customer's language so it can be sent over WhatsApp/SMS or spoken.
    """
    resolved_language = normalize_language_code(language_code)
    amount = flagged_payment.get("amount", "")
    due = flagged_payment.get("due_date", "")
    ticket_id = flagged_payment.get("ticket_id", "")

    system_prompt = (
        "You draft short, polite payment follow-up messages for a small "
        "service business. Output ONLY the message text, no markdown, no "
        "labels like 'Message:'."
    )
    user_prompt = (
        f"Remind customer {customer_name} to pay Rs. {amount} for ticket "
        f"#{ticket_id}, which was due on {due}. Keep it friendly and under "
        "two short sentences."
    )

    message = chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        model="sarvam-105b-conversations",
        temperature=0.5,
    )

    if resolved_language != "en-IN":
        try:
            return translate_text(message, source_language_code="en-IN", target_language_code=resolved_language)
        except Exception:
            return message
    return message


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_json(raw: str, fallback: Dict[str, Any]) -> Dict[str, Any]:
    """Parse a JSON blob from an LLM reply, falling back to ``fallback``."""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(raw[start:end + 1])
            except (json.JSONDecodeError, TypeError):
                return fallback
        return fallback


def localize_for_customer(
    text: str,
    *,
    customer_language_code: str,
) -> str:
    """Translate a message into a customer's preferred language."""
    if not text or not text.strip():
        return ""
    resolved = normalize_language_code(customer_language_code)
    if resolved == "en-IN":
        return text
    return translate_text(text, source_language_code="en-IN", target_language_code=resolved)


__all__ = [
    "extract_lead_details",
    "summarize_service_issue",
    "voice_note_to_invoice_fields",
    "daily_business_briefing",
    "find_stalled_jobs_and_payments",
    "draft_payment_follow_up",
    "localize_for_customer",
]
