import math
import os
from datetime import date, datetime, time, timedelta
from functools import wraps

import click
from flask import Flask, g, jsonify, render_template, request
from flask_jwt_extended import (
    JWTManager,
    create_access_token,
    get_jwt_identity,
    jwt_required,
)
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import BadRequest
from dotenv import load_dotenv

from models import (
    Customer,
    Equipment,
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
    voice_note_to_invoice_fields,
)
from utils.text import chat_completion
from utils.voice import speak_text, transcribe_audio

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


@app.get("/voice")
def voice_page():
    return render_template("voice.html")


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
@roles_required(*STAFF_ROLES)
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
    if audio is None or not audio.filename:
        return jsonify({"error": "Upload an audio file in the 'audio' field."}), 400
    #language_code = request.form.get("language_code", "hi-IN")
    language_code = 'hi-IN'
    mode = request.form.get("mode", "codemix")
    if mode not in {"transcribe", "translate", "verbatim", "translit", "codemix"}:
        return jsonify({"error": "Unsupported transcription mode."}), 400
    try:
        result = transcribe_audio(
            audio.read(),
            language_code='auto',
            mode=mode,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@app.post("/api/receptionist/respond")
@roles_required(*ALL_ROLES)
def receptionist_respond():
    body = _json_body()
    if body is None:
        return _bad_json()
    message = body.get("message")
    language_code = body.get("language_code", "hi-IN")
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
                    "business. Reply in the requested language. Ask concise "
                    "questions to understand the customer's service need and "
                    "contact details. Do not invent prices, appointment "
                    "availability, or job status."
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


@app.post("/api/voice/invoice")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
def voice_invoice():
    body = _json_body()
    if body is None:
        return _bad_json()
    transcript = body.get("transcript")
    if not isinstance(transcript, str) or not transcript.strip():
        return jsonify({"error": "transcript is required."}), 400
    language_code = body.get("language_code", "hi-IN")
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
    #language_code = body.get("language_code", "hi-IN")
    language_code = 'auto'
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
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "A payment already exists for that ticket."}), 409
    return jsonify(_payment_json(payment)), 201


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


@app.get("/api/equipment/<int:equipment_id>/history")
@roles_required(UserRole.OWNER, UserRole.ADMIN, UserRole.TECHNICIAN)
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
    return jsonify([
        {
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
        for event in equipment.history
    ])


if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True, port=5000, host="0.0.0.0")
