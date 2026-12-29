import math
import os
import secrets
import uuid
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps

import click
from flask import Flask, g, jsonify, render_template, request, send_file
from flask_jwt_extended import (
    JWTManager,
    create_access_token,
    get_jwt_identity,
    jwt_required,
)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import BadRequest
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

from models import (
    Customer,
    Equipment,
    EquipmentHistory,
    Payment,
    Service,
    Ticket,
    TicketStatus,
    User,
    UserRole,
    db,
)
from utils.business import (
    daily_business_briefing,
    draft_payment_follow_up,
    extract_lead_details,
    find_stalled_jobs_and_payments,
    summarize_service_issue,
    voice_note_to_invoice_fields,
)
from utils.text import chat_completion
from utils.voice import (
    TranscriptionError,
    TranscriptionTimeoutError,
    speak_text,
    transcribe_audio,
)

load_dotenv()

app = Flask(__name__)

# PostgreSQL configuration
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
jwt_secret_key = os.getenv("JWT_SECRET_KEY")
if not jwt_secret_key or len(jwt_secret_key) < 32:
    raise RuntimeError("Set JWT_SECRET_KEY to a secret of at least 32 characters.")
app.config["JWT_SECRET_KEY"] = jwt_secret_key
app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(hours=1)
app.config["JWT_TOKEN_LOCATION"] = ["headers"]
app.config["JWT_HEADER_TYPE"] = "Bearer"

# Initialise database
db.init_app(app)
jwt = JWTManager(app)

STAFF_ROLES = (UserRole.OWNER, UserRole.ADMIN)
ALL_ROLES = tuple(UserRole)

# ---------------------------------------------------------------------------
# Voice recording upload storage (short-lived server-side cache)
# ---------------------------------------------------------------------------
# NOTE: On serverless platforms (Vercel), the app directory is read-only and only
# /tmp is writable. These uploads are short-lived (5-min TTL), so /tmp is safe.
_UPLOAD_LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance", "voice_uploads")
try:
    os.makedirs(_UPLOAD_LOCAL, exist_ok=True)
    UPLOAD_FOLDER = _UPLOAD_LOCAL
except OSError:
    UPLOAD_FOLDER = "/tmp/kaamos_voice_uploads"
    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
UPLOAD_TTL = timedelta(minutes=5)

_uploads_lock = __import__("threading").Lock()
_uploads: dict[str, dict] = {}  # file_id -> {"path", "saved_at", "expires_at"}


def _cleanup_expired_uploads():
    """Remove uploads whose TTL has passed."""
    now = datetime.utcnow()
    with _uploads_lock:
        expired = [fid for fid, meta in _uploads.items() if now > meta["expires_at"]]
        for fid in expired:
            meta = _uploads.pop(fid, None)
            if meta:
                try:
                    if os.path.exists(meta["path"]):
                        os.remove(meta["path"])
                except OSError:
                    pass


def _save_upload(audio) -> str:
    """Save an uploaded audio file to disk and return its file_id."""
    _cleanup_expired_uploads()
    file_id = str(uuid.uuid4())
    ext = os.path.splitext(secure_filename(audio.filename) or "recording.webm")[1] or ".webm"
    stored_name = f"{file_id}{ext}"
    path = os.path.join(UPLOAD_FOLDER, stored_name)
    audio.save(path)
    now = datetime.utcnow()
    with _uploads_lock:
        _uploads[file_id] = {
            "path": path,
            "saved_at": now,
            "expires_at": now + UPLOAD_TTL,
        }
    return file_id


def _get_upload(file_id: str):
    """Return the on-disk path for a file_id, or None if missing/expired."""
    _cleanup_expired_uploads()
    with _uploads_lock:
        meta = _uploads.get(file_id)
    if meta is None or datetime.utcnow() > meta["expires_at"]:
        return None
    return meta["path"]


def _delete_upload(file_id: str) -> None:
    """Delete an upload from disk and the tracking map."""
    with _uploads_lock:
        meta = _uploads.pop(file_id, None)
    if meta:
        try:
            if os.path.exists(meta["path"]):
                os.remove(meta["path"])
        except OSError:
            pass


def _json_body():
    if not request.is_json:
        return None
    try:
        body = request.get_json()
    except BadRequest:
        return None
    return body if isinstance(body, dict) else None


def _bad_json():
    return jsonify({"error": "Request body must be a valid JSON object."}), 400


def _parse_datetime(value, field):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO-8601 datetime string.")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 datetime string.") from exc


def _parse_date(value, field):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO-8601 date string.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 date string.") from exc


def _enum_value(value):
    return value.value if hasattr(value, "value") else value


def _customer_json(customer):
    return {
        "id": customer.id,
        "name": customer.name,
        "phone": customer.phone,
        "email": customer.email,
    }


def _service_json(service):
    return {"id": service.id, "name": service.name, "type": service.type}


def _ticket_json(ticket):
    return {
        "id": ticket.id,
        "customer_id": ticket.customer_id,
        "start_date_time": ticket.start_date_time.isoformat(),
        "end_date_time": (
            ticket.end_date_time.isoformat() if ticket.end_date_time else None
        ),
        "status": _enum_value(ticket.status),
        "technician_id": ticket.technician_id,
        "service_id": ticket.service_id,
        "description": ticket.description,
        "payment_id": ticket.payment_id,
        "equipment_id": ticket.equipment_id,
        "customer_feedback": ticket.customer_feedback,
    }


def _payment_json(payment):
    return {
        "id": payment.id,
        "customer_id": payment.customer_id,
        "ticket_id": payment.ticket_id,
        "due_date": payment.due_date.isoformat(),
        "method": payment.method,
        "status": payment.status,
        "amount": payment.amount,
    }


def _equipment_json(equipment):
    return {
        "id": equipment.id,
        "name": equipment.name,
        "serial_number": equipment.serial_number,
        "brand": equipment.brand,
        "installation_date": (
            equipment.installation_date.isoformat()
            if equipment.installation_date
            else None
        ),
        "warranty_expiry": (
            equipment.warranty_expiry.isoformat()
            if equipment.warranty_expiry
            else None
        ),
        "category": equipment.category,
        "customer_id": equipment.customer_id,
    }


def _equipment_history_json(event):
    return {
        "id": event.id,
        "equipment_id": event.equipment_id,
        "ticket_id": event.ticket_id,
        "event_type": event.event_type,
        "event_description": event.event_description,
        "event_date": event.event_date.isoformat(),
        "performed_by": event.performed_by,
        "parts_replaced": event.parts_replaced,
        "condition_after": event.condition_after,
        "voice_transcript": event.voice_transcript,
    }


def _lead_issue_description(lead, transcript, language_code):
    description = lead.get("issue_description")
    if isinstance(description, str) and description.strip():
        normalized_description = " ".join(description.split()).casefold()
        normalized_transcript = " ".join(transcript.split()).casefold()
        if normalized_description != normalized_transcript:
            return description.strip()
    return summarize_service_issue(transcript, language_code=language_code)


def _user_json(user):
    return {
        "id": user.id,
        "name": user.name,
        "phone": user.phone,
        "email": user.email,
        "role": user.role.value,
    }


def _request_user():
    identity = get_jwt_identity()
    try:
        return db.session.get(User, int(identity))
    except (TypeError, ValueError):
        return None


def _find_or_create_customer(phone, name, email=None):
    """Find a customer user by phone, creating one from the lead when absent."""
    phone = (phone or "").strip()
    user = User.query.filter_by(phone=phone).first()
    if user is not None:
        return user
    email = (email or f"{phone}@kaamos.local").strip().lower()
    base_email = email
    counter = 1
    while User.query.filter_by(email=email).first() is not None:
        email = f"{base_email.split('@')[0]}+{counter}@kaamos.local"
        counter += 1
    user = User(
        name=(name or "Customer").strip() or "Customer",
        email=email,
        phone=phone,
        role=UserRole.CUSTOMER,
    )
    user.set_password(secrets.token_urlsafe(24))
    db.session.add(user)
    db.session.flush()
    return user


def _find_or_create_customer_record(phone, name, email=None):
    """Find or create a Customer record for the given phone.

    The ``users`` table holds login accounts, while the ``customers`` table
    holds the business's customer contacts. This ensures every receptionist
    booking also creates a customer record.
    """
    phone = (phone or "").strip()
    customer = Customer.query.filter_by(phone=phone).first()
    if customer is not None:
        return customer
    customer = Customer(
        name=(name or "Customer").strip() or "Customer",
        phone=phone,
        email=(email or "").strip() or None,
    )
    db.session.add(customer)
    db.session.flush()
    return customer


def _find_or_create_service(name, service_type="General"):
    """Find a service by name (case-insensitive), creating one when absent."""
    name = (name or "Service").strip()
    service = Service.query.filter(func.lower(Service.name) == name.lower()).first()
    if service is not None:
        return service
    service = Service(name=name, type=(service_type or "General").strip())
    db.session.add(service)
    db.session.flush()
    return service


def _parse_preferred_time(value):
    """Parse a customer's preferred time into a datetime, defaulting to now."""
    if not value:
        return None
    value = str(value).strip()
    for candidate in (value, value.replace("Z", "+00:00")):
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            pass
    try:
        return datetime.combine(date.today(), time.fromisoformat(value))
    except ValueError:
        return None


def roles_required(*allowed_roles):
    def decorator(view):
        @wraps(view)
        @jwt_required()
        def wrapped(*args, **kwargs):
            user = _request_user()
            if user is None:
                return jsonify({"error": "Authenticated user no longer exists."}), 401
            if user.role not in allowed_roles:
                return jsonify({"error": "You are not allowed to perform this action."}), 403
            g.current_user = user
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _user_fields_error(body):
    name = body.get("name")
    email = body.get("email")
    phone = body.get("phone")
    password = body.get("password")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        return "name must be a non-empty string of at most 100 characters."
    if not isinstance(email, str) or not email.strip() or len(email.strip()) > 100:
        return "email must be a non-empty string of at most 100 characters."
    if not isinstance(phone, str) or not phone.strip() or len(phone.strip()) > 15:
        return "phone must be a non-empty string of at most 15 characters."
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        return "password must be between 12 and 128 characters."
    return None


def _new_user(body, role):
    return User(
        name=body["name"].strip(),
        email=body["email"].strip().lower(),
        phone=body["phone"].strip(),
        role=role,
    )


@jwt.unauthorized_loader
def missing_jwt(_reason):
    return jsonify({"error": "Authentication is required."}), 401


@jwt.invalid_token_loader
def invalid_jwt(_reason):
    return jsonify({"error": "The access token is invalid."}), 401


@jwt.expired_token_loader
def expired_jwt(_jwt_header, _jwt_payload):
    return jsonify({"error": "The access token has expired."}), 401


@app.get("/")
def index():
    return render_template("index.html")


# Frontend routes (server-rendered Jinja2 templates that consume the JSON API).
@app.get("/login")
def login_page():
    return render_template("login.html")


@app.get("/register")
def register_page():
    return render_template("register.html")


@app.get("/tickets")
def tickets_page():
    return render_template("tickets.html")


@app.get("/tickets/new")
def new_ticket_page():
    return render_template("create_ticket.html")


@app.get("/tickets/<int:ticket_id>")
def ticket_page(ticket_id):
    return render_template("ticket_detail.html", ticket_id=ticket_id)


@app.get("/services")
def services_page():
    return render_template("services.html")


@app.get("/customers")
def customers_page():
    return render_template("customers.html")


@app.get("/payments")
def payments_page():
    return render_template("payments.html")


@app.get("/leads")
def leads_page():
    return render_template("leads.html")


@app.get("/receptionist")
def receptionist_page():
    return render_template("receptionist.html")


@app.get("/briefing")
def briefing_page():
    return render_template("briefing.html")


@app.get("/recovery")
def recovery_page():
    return render_template("recovery.html")


@app.get("/api/health")
def health():
    return jsonify({"status": "ok"})


@app.post("/api/auth/login")
def login():
    body = _json_body()
    if body is None:
        return _bad_json()
    email = body.get("email")
    password = body.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        return jsonify({"error": "Invalid email or password."}), 401
    user = User.query.filter_by(email=email.strip().lower()).first()
    if user is None or not user.check_password(password):
        return jsonify({"error": "Invalid email or password."}), 401
    return jsonify({
        "access_token": create_access_token(identity=str(user.id)),
        "token_type": "Bearer",
        "user": _user_json(user),
    })


@app.post("/api/auth/logout")
def logout():
    """Log out the current user.

    JWT is stateless, so the server cannot revoke the token. The client is
    responsible for clearing the stored access token. This endpoint exists for
    API completeness and to give clients a single place to call on sign-out.
    """
    return jsonify({"message": "Logged out successfully."})


@app.post("/api/auth/register")
def register_customer():
    body = _json_body()
    if body is None:
        return _bad_json()
    error = _user_fields_error(body)
    if error:
        return jsonify({"error": error}), 400
    user = _new_user(body, UserRole.CUSTOMER)
    user.set_password(body["password"])
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A user with that email or phone already exists."}), 409
    return jsonify({
        "access_token": create_access_token(identity=str(user.id)),
        "token_type": "Bearer",
        "user": _user_json(user),
    }), 201


@app.get("/api/auth/me")
@roles_required(*ALL_ROLES)
def auth_me():
    return jsonify(_user_json(g.current_user))


@app.get("/api/users")
@roles_required(*STAFF_ROLES)
def list_users():
    users = User.query.order_by(User.id).all()
    return jsonify([_user_json(user) for user in users])


@app.post("/api/users")
@roles_required(*STAFF_ROLES)
def create_user():
    body = _json_body()
    if body is None:
        return _bad_json()
    error = _user_fields_error(body)
    if error:
        return jsonify({"error": error}), 400
    try:
        role = UserRole(body.get("role"))
    except (TypeError, ValueError):
        return jsonify({"error": "role must be one of the defined user roles."}), 400
    if role in STAFF_ROLES and g.current_user.role != UserRole.OWNER:
        return jsonify({"error": "Only an owner can create owner or admin accounts."}), 403
    user = _new_user(body, role)
    user.set_password(body["password"])
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A user with that email or phone already exists."}), 409
    return jsonify(_user_json(user)), 201


@app.cli.command("create-owner")
def create_owner():
    """Create the initial owner account from an interactive prompt."""
    if User.query.filter_by(role=UserRole.OWNER).first() is not None:
        raise click.ClickException(
            "An owner already exists; use the authenticated user-management API."
        )
    email = click.prompt("Owner email").strip().lower()
    name = click.prompt("Owner name").strip()
    phone = click.prompt("Owner phone").strip()
    password = click.prompt(
        "Owner password",
        hide_input=True,
        confirmation_prompt=True,
    )
    fields = {"email": email, "name": name, "phone": phone, "password": password}
    error = _user_fields_error(fields)
    if error:
        raise click.ClickException(error)
    owner = _new_user(fields, UserRole.OWNER)
    owner.set_password(password)
    db.session.add(owner)
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise click.ClickException("A user with that email or phone already exists.") from exc
    click.echo("Owner account created.")


@app.get("/api/customers")
@roles_required(*STAFF_ROLES)
def list_customers():
    customers = Customer.query.order_by(Customer.id).all()
    return jsonify([_customer_json(customer) for customer in customers])


@app.post("/api/customers")
@roles_required(*STAFF_ROLES)
def create_customer():
    body = _json_body()
    if body is None:
        return _bad_json()
    name = body.get("name")
    phone = body.get("phone")
    email = body.get("email")
    if not isinstance(name, str) or not name.strip():
        return jsonify({"error": "name is required."}), 400
    if not isinstance(phone, str) or not phone.strip():
        return jsonify({"error": "phone is required."}), 400
    if email is not None and not isinstance(email, str):
        return jsonify({"error": "email must be a string or null."}), 400

    customer = Customer(
        name=name.strip(),
        phone=phone.strip(),
        email=email.strip() if email else None,
    )
    db.session.add(customer)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A customer with that phone or email already exists."}), 409
    return jsonify(_customer_json(customer)), 201


@app.get("/api/services")
@roles_required(*ALL_ROLES)
def list_services():
    services = Service.query.order_by(Service.id).all()
    return jsonify([_service_json(service) for service in services])


@app.post("/api/services")
@roles_required(UserRole.OWNER)
def create_service():
    body = _json_body()
    if body is None:
        return _bad_json()
    name, service_type = body.get("name"), body.get("type")
    if not isinstance(name, str) or not name.strip():
        return jsonify({"error": "name is required."}), 400
    if not isinstance(service_type, str) or not service_type.strip():
        return jsonify({"error": "type is required."}), 400

    service = Service(name=name.strip(), type=service_type.strip())
    db.session.add(service)
    db.session.commit()
    return jsonify(_service_json(service)), 201


@app.get("/api/tickets")
@roles_required(*ALL_ROLES)
def list_tickets():
    query = Ticket.query
    customer_id = request.args.get("customer_id", type=int)
    user = g.current_user
    if user.role == UserRole.CUSTOMER:
        if customer_id is not None and customer_id != user.id:
            return jsonify({"error": "You can only view your own tickets."}), 403
        query = query.filter_by(customer_id=user.id)
    elif user.role == UserRole.TECHNICIAN:
        query = query.filter_by(technician_id=user.id)
        if customer_id is not None:
            query = query.filter_by(customer_id=customer_id)
    elif customer_id is not None:
        query = query.filter_by(customer_id=customer_id)
    status = request.args.get("status")
    if status:
        try:
            query = query.filter_by(status=TicketStatus(status))
        except ValueError:
            return jsonify({"error": "Unknown ticket status."}), 400
    return jsonify(
        [_ticket_json(ticket) for ticket in query.order_by(Ticket.start_date_time).all()]
    )


@app.post("/api/tickets")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.CUSTOMER)
def create_ticket():
    body = _json_body()
    if body is None:
        return _bad_json()

    try:
        requested_customer_id = body.get("customer_id")
        if (
            requested_customer_id is None
            and g.current_user.role == UserRole.CUSTOMER
        ):
            requested_customer_id = g.current_user.id
        customer_id = int(requested_customer_id)
        service_id = int(body["service_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "customer_id and service_id are required integers."}), 400
    if (
        g.current_user.role == UserRole.CUSTOMER
        and customer_id != g.current_user.id
    ):
        return jsonify({"error": "You can only create tickets for yourself."}), 403
    customer_user = db.session.get(User, customer_id)
    if customer_user is None:
        return jsonify({"error": "Customer user was not found."}), 404
    if customer_user.role != UserRole.CUSTOMER:
        return jsonify({"error": "customer_id must identify a customer user."}), 400
    if db.session.get(Service, service_id) is None:
        return jsonify({"error": "Service was not found."}), 404
    description = body.get("description")
    if description is not None and not isinstance(description, str):
        return jsonify({"error": "description must be a string or null."}), 400

    try:
        start = _parse_datetime(body.get("start_date_time"), "start_date_time")
        end = _parse_datetime(body.get("end_date_time"), "end_date_time")
        status = TicketStatus(body.get("status", TicketStatus.NEW.value))
        technician_id = body.get("technician_id")
        equipment_id = body.get("equipment_id")
        if g.current_user.role == UserRole.CUSTOMER:
            if status != TicketStatus.NEW:
                return jsonify({"error": "Customer-created tickets must start as new."}), 403
            if technician_id is not None or equipment_id is not None or end is not None:
                return jsonify({
                    "error": "Customers cannot assign technicians, equipment, or end times."
                }), 403
        if technician_id is not None:
            technician_id = int(technician_id)
            technician = db.session.get(User, technician_id)
            if technician is None or technician.role != UserRole.TECHNICIAN:
                return jsonify({"error": "technician_id must identify a technician."}), 400
        if equipment_id is not None:
            equipment_id = int(equipment_id)
            if db.session.get(Equipment, equipment_id) is None:
                return jsonify({"error": "Equipment was not found."}), 404
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400

    ticket = Ticket(
        customer_id=customer_id,
        service_id=service_id,
        start_date_time=start or datetime.utcnow(),
        end_date_time=end,
        status=status,
        technician_id=technician_id,
        equipment_id=equipment_id,
        description=description,
    )
    db.session.add(ticket)
    db.session.commit()
    return jsonify(_ticket_json(ticket)), 201


@app.get("/api/tickets/<int:ticket_id>")
@roles_required(*ALL_ROLES)
def get_ticket(ticket_id):
    ticket = db.session.get(Ticket, ticket_id)
    if ticket is None:
        return jsonify({"error": "Ticket was not found."}), 404
    if (
        g.current_user.role == UserRole.CUSTOMER
        and ticket.customer_id != g.current_user.id
    ):
        return jsonify({"error": "You are not allowed to view this ticket."}), 403
    if (
        g.current_user.role == UserRole.TECHNICIAN
        and ticket.technician_id != g.current_user.id
    ):
        return jsonify({"error": "You are not allowed to view this ticket."}), 403
    return jsonify(_ticket_json(ticket))


@app.patch("/api/tickets/<int:ticket_id>")
@roles_required(*ALL_ROLES)
def update_ticket(ticket_id):
    body = _json_body()
    if body is None:
        return _bad_json()
    ticket = db.session.get(Ticket, ticket_id)
    if ticket is None:
        return jsonify({"error": "Ticket was not found."}), 404
    previous_status = ticket.status
    user = g.current_user
    technician_user = user.role == UserRole.TECHNICIAN
    customer_user = user.role == UserRole.CUSTOMER
    if technician_user and ticket.technician_id != user.id:
        return jsonify({"error": "You are not assigned to this ticket."}), 403
    if customer_user and (
        ticket.customer_id != user.id
        or ticket.status != TicketStatus.COMPLETED
    ):
        return jsonify({"error": "You cannot update this ticket."}), 403

    allowed_fields = {
        "status",
        "technician_id",
        "start_date_time",
        "end_date_time",
        "description",
        "customer_feedback",
        "equipment_id",
    }
    if not body or set(body) - allowed_fields:
        return jsonify({"error": "Provide one or more supported ticket fields."}), 400
    if customer_user and set(body) - {"customer_feedback"}:
        return jsonify({"error": "Customers may only submit ticket feedback."}), 403
    if technician_user and set(body) - {
        "status",
        "description",
        "customer_feedback",
        "end_date_time",
    }:
        return jsonify({"error": "Technicians cannot change these ticket fields."}), 403

    try:
        if "status" in body:
            new_status = TicketStatus(body["status"])
            if technician_user and new_status not in {
                TicketStatus.TECHNICIAN_ASSIGNED,
                TicketStatus.IN_PROGRESS,
                TicketStatus.ESTIMATE_APPROVAL,
                TicketStatus.COMPLETED,
            }:
                return jsonify({"error": "Technicians cannot set this ticket status."}), 403
            ticket.status = new_status
        if "technician_id" in body:
            value = body["technician_id"]
            if value is None:
                ticket.technician_id = None
            else:
                technician = db.session.get(User, int(value))
                if technician is None or technician.role != UserRole.TECHNICIAN:
                    return jsonify({"error": "technician_id must identify a technician."}), 400
                ticket.technician_id = technician.id
        for field in ("start_date_time", "end_date_time"):
            if field in body:
                setattr(ticket, field, _parse_datetime(body[field], field))
        if "equipment_id" in body:
            value = body["equipment_id"]
            if value is None:
                ticket.equipment_id = None
            else:
                equipment = db.session.get(Equipment, int(value))
                if equipment is None:
                    return jsonify({"error": "Equipment was not found."}), 404
                ticket.equipment_id = equipment.id
        for field in ("description", "customer_feedback"):
            if field in body:
                value = body[field]
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"{field} must be a string or null.")
                setattr(ticket, field, value)
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400

    if (
        previous_status != TicketStatus.COMPLETED
        and ticket.status == TicketStatus.COMPLETED
        and ticket.equipment_id is not None
        and EquipmentHistory.query.filter_by(
            ticket_id=ticket.id,
            equipment_id=ticket.equipment_id,
        ).first()
        is None
    ):
        db.session.add(
            EquipmentHistory(
                equipment_id=ticket.equipment_id,
                ticket_id=ticket.id,
                event_type="service_completed",
                event_description=ticket.description,
                performed_by=user.id,
            )
        )
    db.session.commit()
    return jsonify(_ticket_json(ticket))


@app.post("/api/leads/extract")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def extract_lead():
    body = _json_body()
    if body is None:
        return _bad_json()
    transcript = body.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        return jsonify({"error": "transcript is required."}), 400
    # language_code = body.get("language_code", "hi-IN")
    language_code = 'auto'
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400
    return jsonify(extract_lead_details(transcript, language_code=language_code))


@app.post("/api/voice/transcribe")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def transcribe_voice():
    audio = request.files.get("audio")
    file_id = request.form.get("file_id")
    language_code = request.form.get("language_code", "auto")
    mode = request.form.get("mode", "codemix")
    if mode not in {"transcribe", "translate", "verbatim", "translit", "codemix"}:
        return jsonify({"error": "Unsupported transcription mode."}), 400

    if audio is None or not audio.filename:
        if not file_id:
            return jsonify({"error": "Upload an audio file in the 'audio' field or provide a file_id."}), 400
        path = _get_upload(file_id)
        if path is None:
            return jsonify({"error": "Upload not found or expired."}), 404
        with open(path, "rb") as fh:
            audio_bytes = fh.read()
        _delete_upload(file_id)
    else:
        audio_bytes = audio.read()

    try:
        result = transcribe_audio(
            audio_bytes,
            language_code=language_code,
            mode=mode,
        )
    except TranscriptionTimeoutError as exc:
        return jsonify({"error": str(exc)}), 504
    except TranscriptionError as exc:
        return jsonify({"error": str(exc)}), 502
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@app.post("/api/voice/upload")
@roles_required(*ALL_ROLES)
def voice_upload():
    """Save a voice recording to the server for short-term use (5 min TTL)."""
    audio = request.files.get("audio")
    if audio is None or not audio.filename:
        return jsonify({"error": "Upload an audio file in the 'audio' field."}), 400
    file_id = _save_upload(audio)
    meta = _uploads[file_id]
    return jsonify({
        "file_id": file_id,
        "filename": secure_filename(audio.filename) or "recording.webm",
        "url": f"/api/voice/uploads/{file_id}",
        "expires_at": meta["expires_at"].isoformat(),
    }), 201


@app.get("/api/voice/uploads/<file_id>")
@roles_required(*ALL_ROLES)
def voice_upload_get(file_id):
    """Serve a previously uploaded voice recording while it is still valid."""
    path = _get_upload(file_id)
    if path is None:
        return jsonify({"error": "Upload not found or expired."}), 404
    return send_file(path)


@app.post("/api/voice/booking-prompt")
@roles_required(*ALL_ROLES)
def voice_booking_prompt():
    """Generate a spoken prompt asking the customer to state booking details.

    Prompts the user to provide their name, address, service request, and
    phone number before recording a voice booking.
    """
    reply = chat_completion(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are KaamOS, a polite receptionist for a local service "
                    "business. Ask the customer to state their name, address, "
                    "the service they need, and their phone number so you can "
                    "book a job. Keep it short, friendly, and spoken. Do not "
                    "invent prices or availability."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Generate a short spoken prompt asking the customer for "
                    "their name, address, service request, and phone number."
                ),
            },
        ],
        temperature=0.4,
    )
    try:
        spoken = speak_text(reply, language_code="auto")
        audios = getattr(spoken, "audios", None) or []
        audio_b64 = audios[0] if audios else None
    except Exception:
        audio_b64 = None
    return jsonify({
        "prompt": reply,
        "audio": audio_b64,
        "language_code": "auto",
    })


@app.post("/api/voice/converse")
@roles_required(*ALL_ROLES)
def voice_converse():
    """Full voice conversation: record -> transcribe (auto-detect) ->
    process (reply or book) -> text-to-speech (in detected language) -> delete.

    Accepts either a multipart ``audio`` file or a JSON ``file_id``.
    ``mode`` can be ``reply`` (receptionist reply) or ``book`` (book a job).
    """
    _cleanup_expired_uploads()
    if request.is_json:
        body = request.get_json() or {}
        mode = body.get("mode", "reply")
        language_code = body.get("language_code", "auto")
        file_id = body.get("file_id")
    else:
        mode = request.form.get("mode", "reply")
        language_code = request.form.get("language_code", "auto")
        file_id = request.form.get("file_id")

    audio_bytes = None
    if file_id:
        path = _get_upload(file_id)
        if path is None:
            return jsonify({"error": "Upload not found or expired."}), 404
        with open(path, "rb") as fh:
            audio_bytes = fh.read()
    elif not request.is_json and request.files.get("audio"):
        audio_bytes = request.files["audio"].read()
    else:
        return jsonify({"error": "Provide an audio file or a file_id."}), 400

    if not audio_bytes:
        return jsonify({"error": "No audio data received."}), 400

    # 1. Transcribe with auto-detected language.
    try:
        transcription = transcribe_audio(audio_bytes, language_code="unknown", mode="codemix")
    except TranscriptionTimeoutError as exc:
        _delete_upload(file_id) if file_id else None
        return jsonify({"error": str(exc)}), 504
    except TranscriptionError as exc:
        _delete_upload(file_id) if file_id else None
        return jsonify({"error": str(exc)}), 502
    except ValueError as exc:
        _delete_upload(file_id) if file_id else None
        return jsonify({"error": str(exc)}), 400
    transcript = transcription.get("text") or transcription.get("transcript") or ""
    detected_lang = transcription.get("language_code") or language_code or "auto"

    if not transcript.strip():
        _delete_upload(file_id) if file_id else None
        return jsonify({"error": "Could not transcribe the audio."}), 400

    # 2. Process based on mode.
    result = {}
    if mode == "book":
        # Book a job from the transcript.
        lead = extract_lead_details(transcript, language_code=detected_lang)
        phone = (lead.get("phone") or "").strip()
        if not phone:
            _delete_upload(file_id) if file_id else None
            return jsonify({
                "error": "Could not extract a phone number from the conversation.",
                "transcript": transcript,
                "language_code": detected_lang,
                "lead": lead,
            }), 400
        customer = _find_or_create_customer(phone, lead.get("customer_name", ""))
        _find_or_create_customer_record(
            phone, lead.get("customer_name", ""), lead.get("email")
        )
        service = _find_or_create_service(lead.get("service_required", "Service"), "General")
        start = _parse_preferred_time(lead.get("preferred_time", ""))
        try:
            status = TicketStatus(lead.get("suggested_status") or TicketStatus.NEW.value)
        except ValueError:
            status = TicketStatus.NEW
        ticket = Ticket(
            customer_id=customer.id,
            service_id=service.id,
            start_date_time=start or datetime.utcnow(),
            status=status,
            description=_lead_issue_description(lead, transcript, detected_lang),
        )
        db.session.add(ticket)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            _delete_upload(file_id) if file_id else None
            return jsonify({
                "error": "Could not create the job.",
                "transcript": transcript,
                "language_code": detected_lang,
                "lead": lead,
            }), 409
        reply = chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are KaamOS, a polite receptionist for a local service "
                        "business. Confirm the job booking in the requested language. "
                        "Mention the service and scheduled time, and that a technician "
                        "will be assigned shortly. Keep it concise and friendly. Do not "
                        "invent prices."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Language: {detected_lang}\n"
                        f"Customer: {customer.name}\n"
                        f"Service: {service.name}\n"
                        f"Scheduled: {ticket.start_date_time.isoformat()}\n"
                        f"Original message: {transcript}"
                    ),
                },
            ],
            temperature=0.4,
        )
        result = {
            "ticket": _ticket_json(ticket),
            "customer": _user_json(customer),
            "service": _service_json(service),
            "lead": lead,
        }
    else:
        # Receptionist reply.
        reply = chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are KaamOS, a polite receptionist for a local service "
                        "business. Reply in the same language as the customer's "
                        "message. Ask concise questions to understand the customer's "
                        "service need and contact details. Do not invent prices, "
                        "appointment availability, or job status."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Language: {detected_lang}\nCustomer: {transcript}",
                },
            ],
            temperature=0.4,
        )
        result = {}

    # 3. Text-to-speech in the detected language.
    audio_b64 = None
    try:
        spoken = speak_text(reply, language_code=detected_lang)
        audios = getattr(spoken, "audios", None) or []
        if audios:
            audio_b64 = audios[0]
    except Exception:
        audio_b64 = None

    # 4. Delete the uploaded recording after processing.
    _delete_upload(file_id) if file_id else None

    return jsonify({
        "transcript": transcript,
        "language_code": detected_lang,
        "mode": mode,
        "reply": reply,
        "audio": audio_b64,
        **result,
    })


@app.post("/api/receptionist/respond")
@roles_required(*ALL_ROLES)
def receptionist_respond():
    body = _json_body()
    if body is None:
        return _bad_json()
    message = body.get("message")
    language_code = body.get("language_code", "auto")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"error": "message is required."}), 400
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400

    reply = chat_completion(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are KaamOS, a polite receptionist for a local service "
                    "business. Reply in the same language as the customer's "
                    "message. Ask concise questions to understand the customer's "
                    "service need and contact details. Do not invent prices, "
                    "appointment availability, or job status."
                ),
            },
            {
                "role": "user",
                "content": f"Language: {language_code}\nCustomer: {message.strip()}",
            },
        ],
        temperature=0.4,
    )
    return jsonify({"reply": reply, "language_code": language_code})


@app.post("/api/receptionist/book")
@roles_required(*ALL_ROLES)
def receptionist_book():
    """Draft a reply and automatically create + schedule a job from the call.

    Extracts structured lead details from the customer message, finds (or
    creates) the customer and service records, and books a ticket using the
    customer's preferred time. Returns the created ticket plus a localized
    confirmation reply.
    """
    body = _json_body()
    if body is None:
        return _bad_json()
    message = body.get("message")
    language_code = body.get("language_code", "auto")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"error": "message is required."}), 400
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400

    lead = extract_lead_details(message.strip(), language_code=language_code)
    phone = (lead.get("phone") or "").strip()
    if not phone:
        return jsonify({
            "error": "Could not extract a phone number from the conversation.",
            "lead": lead,
        }), 400

    customer = _find_or_create_customer(phone, lead.get("customer_name", ""))
    _find_or_create_customer_record(
        phone, lead.get("customer_name", ""), lead.get("email")
    )
    service = _find_or_create_service(lead.get("service_required", "Service"), "General")

    start = _parse_preferred_time(lead.get("preferred_time", ""))
    suggested_status = lead.get("suggested_status") or TicketStatus.NEW.value
    try:
        status = TicketStatus(suggested_status)
    except ValueError:
        status = TicketStatus.NEW

    ticket = Ticket(
        customer_id=customer.id,
        service_id=service.id,
        start_date_time=start or datetime.utcnow(),
        status=status,
        description=_lead_issue_description(lead, message.strip(), language_code),
    )
    db.session.add(ticket)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": "Could not create the job. Please try again.",
            "lead": lead,
        }), 409

    reply = chat_completion(
        messages=[
            {
                "role": "system",
                "content": (
                    "You are KaamOS, a polite receptionist for a local service "
                    "business. Confirm the job booking in the requested language. "
                    "Mention the service and scheduled time, and that a technician "
                    "will be assigned shortly. Keep it concise and friendly. Do not "
                    "invent prices."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Language: {language_code}\n"
                    f"Customer: {customer.name}\n"
                    f"Service: {service.name}\n"
                    f"Scheduled: {ticket.start_date_time.isoformat()}\n"
                    f"Original message: {message.strip()}"
                ),
            },
        ],
        temperature=0.4,
    )

    return jsonify({
        "ticket": _ticket_json(ticket),
        "customer": _user_json(customer),
        "service": _service_json(service),
        "lead": lead,
        "reply": reply,
        "language_code": language_code,
    }), 201


@app.post("/api/voice/invoice")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def voice_invoice():
    body = _json_body()
    if body is None:
        return _bad_json()
    transcript = body.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        return jsonify({"error": "transcript is required."}), 400
    language_code = body.get("language_code", "auto")
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400
    return jsonify(
        voice_note_to_invoice_fields(transcript, language_code=language_code)
    )


@app.post("/api/voice/speak")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def speak():
    body = _json_body()
    if body is None:
        return _bad_json()
    text = body.get("text")
    language_code = body.get("language_code", "auto")
    if not isinstance(text, str) or not text.strip():
        return jsonify({"error": "text is required."}), 400
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400
    response = speak_text(text, language_code=language_code)
    return jsonify({"audios": response.audios, "language_code": language_code})


@app.get("/api/payments")
@roles_required(*STAFF_ROLES)
def list_payments():
    payments = Payment.query.order_by(Payment.due_date).all()
    return jsonify([_payment_json(payment) for payment in payments])


@app.post("/api/payments")
@roles_required(*STAFF_ROLES)
def create_payment():
    body = _json_body()
    if body is None:
        return _bad_json()
    try:
        customer_id = int(body["customer_id"])
        ticket_id = int(body["ticket_id"])
        due_date = _parse_date(body.get("due_date"), "due_date")
        amount = float(body["amount"])
    except (KeyError, TypeError, ValueError) as exc:
        message = str(exc) or (
            "customer_id, ticket_id, due_date, and amount are required."
        )
        return jsonify({"error": message}), 400
    if not math.isfinite(amount) or amount < 0:
        return jsonify({"error": "amount must be a finite non-negative number."}), 400
    customer = db.session.get(Customer, customer_id)
    ticket = db.session.get(Ticket, ticket_id)
    if customer is None or ticket is None:
        return jsonify({"error": "Customer or ticket was not found."}), 404
    method, status = body.get("method"), body.get("status", "pending")
    if not isinstance(method, str) or not method.strip():
        return jsonify({"error": "method is required."}), 400
    if not isinstance(status, str) or not status.strip():
        return jsonify({"error": "status must be a non-empty string."}), 400
    payment = Payment(
        customer_id=customer_id,
        ticket_id=ticket_id,
        due_date=due_date,
        method=method.strip(),
        status=status.strip(),
        amount=amount,
    )
    db.session.add(payment)
    try:
        db.session.flush()
        ticket.payment_id = payment.id
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A payment already exists for that ticket."}), 409
    return jsonify(_payment_json(payment)), 201


@app.patch("/api/payments/<int:payment_id>")
@roles_required(*STAFF_ROLES)
def update_payment(payment_id):
    body = _json_body()
    if body is None:
        return _bad_json()
    if set(body) != {"status"}:
        return jsonify({"error": "Only the payment status can be updated."}), 400
    status = body.get("status")
    if not isinstance(status, str) or status.strip().lower() not in {
        "pending",
        "paid",
        "completed",
    }:
        return jsonify({"error": "status must be pending, paid, or completed."}), 400
    payment = db.session.get(Payment, payment_id)
    if payment is None:
        return jsonify({"error": "Payment was not found."}), 404
    payment.status = status.strip().lower()
    db.session.commit()
    return jsonify(_payment_json(payment))


@app.post("/api/payments/<int:payment_id>/follow-up")
@roles_required(*STAFF_ROLES)
def payment_follow_up(payment_id):
    payment = db.session.get(Payment, payment_id)
    if payment is None:
        return jsonify({"error": "Payment was not found."}), 404
    if payment.status.strip().lower() in {"paid", "completed"}:
        return jsonify({"error": "A follow-up cannot be drafted for a paid payment."}), 409
    body = _json_body() if request.data else {}
    if body is None:
        return _bad_json()
    language_code = body.get("language_code", "hi-IN")
    if not isinstance(language_code, str):
        return jsonify({"error": "language_code must be a string."}), 400
    message = draft_payment_follow_up(
        {
            "amount": payment.amount,
            "due_date": payment.due_date.isoformat(),
            "ticket_id": payment.ticket_id,
        },
        customer_name=payment.customer.name,
        language_code=language_code,
    )
    return jsonify({"payment_id": payment.id, "message": message})


@app.get("/api/briefing")
@roles_required(*STAFF_ROLES)
def briefing():
    requested_date = request.args.get("date")
    try:
        briefing_date = _parse_date(requested_date, "date") if requested_date else date.today()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    start = datetime.combine(briefing_date, time.min)
    end = start + timedelta(days=1)
    tickets = Ticket.query.filter(
        Ticket.start_date_time >= start,
        Ticket.start_date_time < end,
    ).all()
    payments = Payment.query.filter(Payment.status.notin_(("paid", "completed"))).all()
    language_code = request.args.get("language_code", "hi-IN")
    summary = daily_business_briefing(
        tickets,
        payments,
        language_code=language_code,
    )
    return jsonify({"date": briefing_date.isoformat(), "summary": summary})


@app.get("/api/recovery")
@roles_required(*STAFF_ROLES)
def recovery():
    tickets = Ticket.query.all()
    payments = Payment.query.all()
    return jsonify(find_stalled_jobs_and_payments(tickets, payments))


@app.get("/api/equipment")
@roles_required(*ALL_ROLES)
def list_equipment():
    query = Equipment.query
    if g.current_user.role == UserRole.TECHNICIAN:
        query = (
            query.join(Ticket, Ticket.equipment_id == Equipment.id)
            .filter(Ticket.technician_id == g.current_user.id)
            .distinct()
        )
    elif g.current_user.role == UserRole.CUSTOMER:
        customer = Customer.query.filter_by(phone=g.current_user.phone).first()
        if customer is None:
            return jsonify([])
        query = query.filter_by(customer_id=customer.id)
    return jsonify([
        _equipment_json(equipment)
        for equipment in query.order_by(Equipment.name, Equipment.id).all()
    ])


@app.post("/api/equipment")
@roles_required(*STAFF_ROLES)
def create_equipment():
    body = _json_body()
    if body is None:
        return _bad_json()
    name = body.get("name")
    serial_number = body.get("serial_number")
    brand = body.get("brand")
    category = body.get("category")
    for field, value in (
        ("name", name),
        ("serial_number", serial_number),
        ("brand", brand),
    ):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100:
            return jsonify({
                "error": f"{field} must be a non-empty string of at most 100 characters."
            }), 400
    if category is not None and (
        not isinstance(category, str) or len(category.strip()) > 100
    ):
        return jsonify({"error": "category must be a string of at most 100 characters."}), 400

    customer_id = body.get("customer_id")
    if customer_id is not None:
        try:
            customer_id = int(customer_id)
        except (TypeError, ValueError):
            return jsonify({"error": "customer_id must be an integer or null."}), 400
        if db.session.get(Customer, customer_id) is None:
            return jsonify({"error": "Customer was not found."}), 404
    try:
        installation_date = (
            _parse_date(body["installation_date"], "installation_date")
            if body.get("installation_date") is not None
            else None
        )
        warranty_expiry = (
            _parse_date(body["warranty_expiry"], "warranty_expiry")
            if body.get("warranty_expiry") is not None
            else None
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    equipment = Equipment(
        name=name.strip(),
        serial_number=serial_number.strip(),
        brand=brand.strip(),
        category=category.strip() or None if category is not None else None,
        customer_id=customer_id,
        installation_date=installation_date,
        warranty_expiry=warranty_expiry,
    )
    db.session.add(equipment)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "An equipment record with that serial number already exists."}), 409
    return jsonify(_equipment_json(equipment)), 201


@app.get("/api/equipment/<int:equipment_id>/history")
@roles_required(*ALL_ROLES)
def equipment_history(equipment_id):
    equipment = db.session.get(Equipment, equipment_id)
    if equipment is None:
        return jsonify({"error": "Equipment was not found."}), 404
    if g.current_user.role == UserRole.TECHNICIAN:
        assigned_ticket = Ticket.query.filter_by(
            equipment_id=equipment_id,
            technician_id=g.current_user.id,
        ).first()
        if assigned_ticket is None:
            return jsonify({"error": "You are not assigned to this equipment."}), 403
    elif g.current_user.role == UserRole.CUSTOMER:
        customer = Customer.query.filter_by(phone=g.current_user.phone).first()
        owns_equipment = customer is not None and equipment.customer_id == customer.id
        has_own_ticket = Ticket.query.filter_by(
            equipment_id=equipment_id,
            customer_id=g.current_user.id,
        ).first() is not None
        if not owns_equipment and not has_own_ticket:
            return jsonify({"error": "You are not allowed to view this equipment history."}), 403
    return jsonify([_equipment_history_json(event) for event in equipment.history])


@app.post("/api/equipment/<int:equipment_id>/history")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def create_equipment_history(equipment_id):
    body = _json_body()
    if body is None:
        return _bad_json()
    equipment = db.session.get(Equipment, equipment_id)
    if equipment is None:
        return jsonify({"error": "Equipment was not found."}), 404

    event_type = body.get("event_type")
    if not isinstance(event_type, str) or not event_type.strip() or len(event_type.strip()) > 50:
        return jsonify({"error": "event_type must be a non-empty string of at most 50 characters."}), 400
    ticket_id = body.get("ticket_id")
    ticket = None
    if ticket_id is not None:
        try:
            ticket_id = int(ticket_id)
        except (TypeError, ValueError):
            return jsonify({"error": "ticket_id must be an integer or null."}), 400
        ticket = db.session.get(Ticket, ticket_id)
        if ticket is None:
            return jsonify({"error": "Ticket was not found."}), 404
        if ticket.equipment_id != equipment_id:
            return jsonify({"error": "Ticket is not linked to this equipment."}), 400
    if (
        g.current_user.role == UserRole.TECHNICIAN
        and (ticket is None or ticket.technician_id != g.current_user.id)
    ):
        return jsonify({"error": "You may only record history for equipment on your assigned tickets."}), 403

    text_fields = {
        "event_description": None,
        "parts_replaced": None,
        "condition_after": 100,
        "voice_transcript": None,
    }
    values = {}
    for field, max_length in text_fields.items():
        value = body.get(field)
        if value is not None and not isinstance(value, str):
            return jsonify({"error": f"{field} must be a string or null."}), 400
        if value is not None and max_length is not None and len(value) > max_length:
            return jsonify({"error": f"{field} must be at most {max_length} characters."}), 400
        values[field] = value.strip() if isinstance(value, str) else None
    try:
        event_date = (
            _parse_datetime(body["event_date"], "event_date")
            if body.get("event_date") is not None
            else datetime.now(timezone.utc).replace(tzinfo=None)
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    event = EquipmentHistory(
        equipment_id=equipment_id,
        ticket_id=ticket.id if ticket else None,
        event_type=event_type.strip(),
        event_date=event_date,
        performed_by=g.current_user.id,
        **values,
    )
    db.session.add(event)
    db.session.commit()
    return jsonify(_equipment_history_json(event)), 201


DEFAULT_OWNER_EMAIL = os.getenv("OWNER_DEFAULT_EMAIL", "owner@kaamos.local")
DEFAULT_OWNER_PASSWORD = os.getenv(
    "OWNER_DEFAULT_PASSWORD", "ownerpassword123"
)

DEFAULT_SERVICES = [
    ("AC Repair", "Repair / Installation"),
    ("Plumbing", "Repair / Maintenance"),
    ("Electrical", "Repair / Installation"),
    ("Appliance Repair", "Repair / Service"),
]


def _seed_default_owner():
    """Seed the first owner account from ``OWNER_DEFAULT_EMAIL`` /
    ``OWNER_DEFAULT_PASSWORD`` env vars (with fallbacks) when no owner exists."""
    if User.query.filter_by(role=UserRole.OWNER).first() is not None:
        return
    owner = User(
        name="Owner",
        email=DEFAULT_OWNER_EMAIL.strip().lower(),
        phone="9000000000",
        role=UserRole.OWNER,
    )
    owner.set_password(DEFAULT_OWNER_PASSWORD)
    db.session.add(owner)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()


def _seed_default_services():
    """Seed a small set of default services so the business can take bookings
    right away. Only runs when the services table is empty."""
    if Service.query.first() is not None:
        return
    for name, service_type in DEFAULT_SERVICES:
        db.session.add(Service(name=name, type=service_type))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()


def _init_db():
    """Create tables and seed defaults. Idempotent — safe to call on import."""
    with app.app_context():
        db.create_all()
        _seed_default_owner()
        _seed_default_services()


if __name__ == "__main__":
    _init_db()
    app.run(debug=False, port=5000, host="0.0.0.0")


# Initialize the database on import as well (needed for serverless platforms
# like Vercel where app.py is imported, never executed as __main__).
_init_db()
