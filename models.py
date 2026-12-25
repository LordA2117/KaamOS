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

Payment:
    1. ID
    2. Customer ID
    3. Ticket ID
    4. Due Date
    5. Method
    6. Status
    7. Amount
"""



