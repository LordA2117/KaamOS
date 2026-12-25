"""
Users:
    1. ID
    2. Name
    3. Phone
    4. Email
    5. Password
    6. Role

Customer:
    1. ID
    2. Name
    3. Phone
    4. Email (Optional)

Ticket:
    1. Ticket ID
    2. Customer ID (users) # for the customer
    3. Start Date and Time
    4. End Date and Time
    5. Ticket Status ([new, created, technician assigned, in progress, estimate/approval, completed, cancelled])
    6. Technician ID (User[role=Technician])
    7. Service ID
    8. Description
    9. Payment ID (Payment)
    10. Equipment ID
    11. Customer Feedback

Service:
    1. ID
    2. Name
    3. Type

Equipment:
    1. ID
    2. Name
    3. S. No
    4. Brand
    5. Installation Date
    6. Warranty Expiry
    7. Equipment Type
    8. Customer ID
    9. Tickets Associated
    10. History 

Payment:
    1. ID
    2. Customer ID
    3. Ticket ID
    4. Due Date
    5. Method
    6. Status
    7. Amount

Equipment History:
    1. ID
    2. Equipment ID
    3. Ticket ID
    4. Event Type
    5. Event Description
    6. Date
    7. Performed by (User)
    8. Event Result
"""

from datetime import datetime, date
from enum import Enum
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Enum as SQLAlchemyEnum
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class UserRole(str, Enum):
    OWNER = "owner"
    ADMIN = "Admin"
    TECHNICIAN = "Technician"
    CUSTOMER = "Customer"


class TicketStatus(str, Enum):
    NEW = "new"
    CREATED = "Created"
    TECHNICIAN_ASSIGNED = "technician assigned"
    IN_PROGRESS = "in progress"
    ESTIMATE_APPROVAL = "estimate/approval"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


#========================================================
# USERS TABLE
#========================================================

class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(100), nullable = False)
    phone = db.Column(db.String(15), nullable = False, unique = True)
    email = db.Column(db.String(100), nullable = False, unique = True)
    password = db.Column(db.String(255), nullable = False)

    role = db.Column(SQLAlchemyEnum(UserRole, values_callable = lambda enum: [e.value for e in enum]), nullable = False)

    customer_tickets = db.relationship("Ticket", back_populates = "customer", foreign_keys = "Ticket.customer_id")
    assigned_tickets = db.relationship("Ticket", back_populates = "technician", foreign_keys = "Ticket.technician_id")

    def set_password(self, password):
        self.password = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password, password)


#========================================================
# CUSTOMER TABLE
#========================================================

class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(100), nullable = False)
    phone = db.Column(db.String(15), nullable = False, unique = True)
    email = db.Column(db.String(100), nullable = True, unique = True)


#========================================================
# SERVICES TABLE
#========================================================

class Service(db.Model):
    __tablename__ = "services"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(100), nullable = False)
    type = db.Column(db.String(100), nullable = False)

    tickets = db.relationship("Ticket", back_populates = "service")


#========================================================
# EQUIPMENTS TABLE
#========================================================

class Equipment(db.Model):
    __tablename__ = "equipment"

    id = db.Column(db.Integer, primary_key = True)
    name = db.Column(db.String(100), nullable = False)
    serial_number = db.Column(db.String(100), unique = True, nullable = False)
    brand = db.Column(db.String(100), nullable = False)
    installation_date = db.Column(db.Date, nullable = True)
    warranty_expiry = db.Column(db.Date, nullable = True)
    category = db.Column(db.String(100), nullable = True)

    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable = True)

    tickets = db.relationship("Ticket", back_populates = "equipment")
    history = db.relationship("EquipmentHistory", back_populates = "equipment", cascade = "all, delete-orphan", order_by = "EquipmentHistory.event_date")
    customer = db.relationship("Customer")


#========================================================
# TICKETS TABLE
#========================================================

class Ticket(db.Model):
    __tablename__ = "tickets"

    id = db.Column(db.Integer, primary_key = True)
    customer_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = False)
    start_date_time = db.Column(db.DateTime, nullable = False, default = datetime.utcnow)
    end_date_time = db.Column(db.DateTime, nullable = True)

    status = db.Column(SQLAlchemyEnum(TicketStatus, values_callable = lambda enum: [e.value for e in enum]), nullable = False, default = TicketStatus.NEW)

    technician_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    service_id = db.Column(db.Integer, db.ForeignKey("services.id"), nullable = False)
    description = db.Column(db.Text, nullable = True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable = True)
    equipment_id = db.Column(db.Integer, db.ForeignKey("equipment.id"), nullable = True)
    customer_feedback = db.Column(db.Text, nullable = True)

    customer = db.relationship("User", back_populates = "customer_tickets", foreign_keys = [customer_id])
    technician = db.relationship("User", back_populates = "assigned_tickets", foreign_keys = [technician_id])
    service = db.relationship("Service", back_populates = "tickets")
    equipment = db.relationship("Equipment", back_populates = "tickets")
    payment = db.relationship("Payment", back_populates = "ticket", foreign_keys = "Payment.ticket_id", uselist = False)
    history = db.relationship("EquipmentHistory", back_populates = "ticket")


#========================================================
# PAYMENTS TABLE
#========================================================

class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key = True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable = False)
    ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), unique = True, nullable = False)
    due_date = db.Column(db.Date, nullable = False)
    method = db.Column(db.String(50), nullable = False)
    status = db.Column(db.String(50), nullable = False)
    amount = db.Column(db.Float, nullable = False)

    ticket = db.relationship("Ticket", back_populates = "payment", foreign_keys = [ticket_id])
    customer = db.relationship("Customer")


#========================================================
# EQUIPMENT HISTORY
#========================================================

class EquipmentHistory(db.Model):
    __tablename__ = "equipment_history"

    id = db.Column(db.Integer, primary_key = True)
    equipment_id = db.Column(db.Integer, db.ForeignKey("equipment.id"), nullable = False)
    ticket_id = db.Column(db.Integer, db.ForeignKey("tickets.id"), nullable = True)
    event_type = db.Column(db.String(50), nullable = False)
    event_description = db.Column(db.Text, nullable = True)
    event_date = db.Column(db.DateTime, nullable = False, default = datetime.utcnow)
    performed_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable = True)
    parts_replaced = db.Column(db.Text, nullable = True)
    condition_after = db.Column(db.String(100), nullable = True)
    voice_transcript = db.Column(db.Text, nullable = True)

    equipment = db.relationship("Equipment", back_populates = "history")
    ticket = db.relationship("Ticket", back_populates = "history")
    technician = db.relationship("User")