import json
import os
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sarvamai.errors.bad_request_error import BadRequestError

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET_KEY"] = "workflow-tests-secret-key-at-least-32-characters"

import app as app_module
import utils.voice as voice_utils
from app import app
from models import (
    Customer,
    Equipment,
    EquipmentHistory,
    Payment,
    Service,
    Ticket,
    User,
    UserRole,
    db,
)
from utils.business import extract_lead_details


class WorkflowFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.client = app.test_client()

    def setUp(self):
        with app.app_context():
            db.create_all()
            db.session.query(Ticket).update(
                {Ticket.payment_id: None},
                synchronize_session=False,
            )
            for model in (
                EquipmentHistory,
                Payment,
                Ticket,
                Equipment,
                Service,
                Customer,
                User,
            ):
                db.session.query(model).delete(synchronize_session=False)
            db.session.commit()
            admin = User(
                name="Test Owner",
                email="owner@example.test",
                phone="9000000000",
                role=UserRole.OWNER,
            )
            admin.set_password("test-password-long-enough")
            db.session.add(admin)
            db.session.commit()
        response = self.client.post(
            "/api/auth/login",
            json={
                "email": "owner@example.test",
                "password": "test-password-long-enough",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.headers = {
            "Authorization": f"Bearer {response.get_json()['access_token']}"
        }

    def _records(self):
        with app.app_context():
            customer_user = User(
                name="Test Customer",
                email="customer@example.test",
                phone="9000000001",
                role=UserRole.CUSTOMER,
            )
            customer_user.set_password("test-password-long-enough")
            customer = Customer(
                name="Test Customer",
                phone="9000000001",
                email="crm-customer@example.test",
            )
            service = Service(name="AC Repair", type="Repair")
            db.session.add_all([customer_user, customer, service])
            db.session.commit()
            return customer_user.id, customer.id, service.id

    def test_services_page_does_not_require_auth_on_navigation(self):
        page = self.client.get("/services")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            self.client.get("/api/services").status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api/services", headers=self.headers).status_code,
            200,
        )

    def test_voice_page_route_is_available(self):
        page = self.client.get("/voice")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Voice tools", page.data)

    def test_payment_endpoints_record_track_and_link_payment(self):
        customer_user_id, customer_id, service_id = self._records()
        with app.app_context():
            ticket = Ticket(customer_id=customer_user_id, service_id=service_id)
            db.session.add(ticket)
            db.session.commit()
            ticket_id = ticket.id

        created = self.client.post(
            "/api/payments",
            headers=self.headers,
            json={
                "customer_id": customer_id,
                "ticket_id": ticket_id,
                "due_date": "2026-03-20",
                "method": "UPI",
                "status": "pending",
                "amount": 1250,
            },
        )
        self.assertEqual(created.status_code, 201)
        payment_id = created.get_json()["id"]
        ticket_response = self.client.get(
            f"/api/tickets/{ticket_id}", headers=self.headers
        )
        self.assertEqual(ticket_response.get_json()["payment_id"], payment_id)
        self.assertEqual(
            self.client.get("/api/payments", headers=self.headers).get_json()[0]["id"],
            payment_id,
        )
        payment_page = self.client.get("/payments")
        self.assertEqual(payment_page.status_code, 200)
        self.assertIn(b"markPaid", payment_page.data)

        with patch.object(
            app_module,
            "draft_payment_follow_up",
            return_value="Payment reminder",
        ):
            follow_up = self.client.post(
                f"/api/payments/{payment_id}/follow-up",
                headers=self.headers,
                json={"language_code": "en-IN"},
            )
        self.assertEqual(follow_up.status_code, 200)

        updated = self.client.patch(
            f"/api/payments/{payment_id}",
            headers=self.headers,
            json={"status": "paid"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["status"], "paid")
        self.assertEqual(
            self.client.post(
                f"/api/payments/{payment_id}/follow-up",
                headers=self.headers,
                json={"language_code": "en-IN"},
            ).status_code,
            409,
        )

    def test_equipment_history_is_recorded_and_readable(self):
        customer_user_id, _, service_id = self._records()
        equipment_response = self.client.post(
            "/api/equipment",
            headers=self.headers,
            json={
                "name": "Split AC",
                "serial_number": "AC-1001",
                "brand": "Example",
                "category": "Air conditioner",
            },
        )
        self.assertEqual(equipment_response.status_code, 201)
        equipment_id = equipment_response.get_json()["id"]

        ticket_response = self.client.post(
            "/api/tickets",
            headers=self.headers,
            json={
                "customer_id": customer_user_id,
                "service_id": service_id,
                "equipment_id": equipment_id,
                "description": "AC not cooling; inspect airflow.",
            },
        )
        self.assertEqual(ticket_response.status_code, 201)
        ticket_id = ticket_response.get_json()["id"]
        create_page = self.client.get("/tickets/new")
        detail_page = self.client.get(f"/tickets/{ticket_id}")
        self.assertIn(b'id="equipmentSelect"', create_page.data)
        self.assertIn(b"Equipment service history", detail_page.data)

        completed = self.client.patch(
            f"/api/tickets/{ticket_id}",
            headers=self.headers,
            json={"status": "completed"},
        )
        self.assertEqual(completed.status_code, 200)
        history = self.client.get(
            f"/api/equipment/{equipment_id}/history", headers=self.headers
        ).get_json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["event_type"], "service_completed")
        self.assertEqual(history[0]["ticket_id"], ticket_id)

        manual_record = self.client.post(
            f"/api/equipment/{equipment_id}/history",
            headers=self.headers,
            json={
                "ticket_id": ticket_id,
                "event_type": "inspection",
                "event_description": "Checked the unit after repair.",
                "parts_replaced": "Filter",
                "condition_after": "Operating normally",
            },
        )
        self.assertEqual(manual_record.status_code, 201)
        self.assertEqual(
            {
                event["event_type"]
                for event in self.client.get(
                    f"/api/equipment/{equipment_id}/history", headers=self.headers
                ).get_json()
            },
            {"service_completed", "inspection"},
        )
        self.assertEqual(
            self.client.get("/api/equipment", headers=self.headers).status_code,
            200,
        )

        customer_login = self.client.post(
            "/api/auth/login",
            json={
                "email": "customer@example.test",
                "password": "test-password-long-enough",
            },
        )
        customer_headers = {
            "Authorization": f"Bearer {customer_login.get_json()['access_token']}"
        }
        self.assertEqual(
            self.client.get(
                f"/api/equipment/{equipment_id}/history",
                headers=customer_headers,
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                f"/api/equipment/{equipment_id}/history",
                headers=customer_headers,
                json={"event_type": "customer-note"},
            ).status_code,
            403,
        )

    def test_voice_booking_summarizes_verbatim_extraction(self):
        transcript = "Hello, my AC is not cooling and I need someone to check it."
        lead = {
            "customer_name": "Test Customer",
            "phone": "9000000002",
            "service_required": "AC Repair",
            "preferred_time": "",
            "suggested_status": "new",
            "issue_description": transcript,
        }
        summary = "AC is not cooling; inspect the unit."
        with (
            patch.object(
                app_module,
                "transcribe_audio",
                return_value={"text": transcript, "language_code": "en-IN"},
            ),
            patch.object(app_module, "extract_lead_details", return_value=lead),
            patch.object(
                app_module,
                "summarize_service_issue",
                return_value=summary,
            ) as summarize,
            patch.object(app_module, "chat_completion", return_value="Booking confirmed."),
            patch.object(
                app_module,
                "speak_text",
                return_value=type("Spoken", (), {"audios": []})(),
            ),
        ):
            response = self.client.post(
                "/api/voice/converse",
                headers=self.headers,
                data={
                    "mode": "book",
                    "audio": (BytesIO(b"fake audio"), "recording.webm"),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["ticket"]["description"], summary)
        summarize.assert_called_once_with(transcript, language_code="en-IN")

    def test_long_voice_recording_falls_back_to_dictate_job(self):
        long_clip_error = BadRequestError(
            {
                "error": {
                    "message": (
                        "Audio is longer than the 30 s limit for a clip. "
                        "Send longer recordings as a job."
                    )
                }
            }
        )
        result = SimpleNamespace(
            transcript="Raw transcript",
            text="Finished transcript",
            language_code="en-IN",
            degraded=None,
            output=None,
        )
        jobs = SimpleNamespace(
            create=Mock(return_value=SimpleNamespace(job_id="job-1")),
            get=Mock(
                side_effect=[
                    SimpleNamespace(job_state="Running"),
                    SimpleNamespace(job_state="Completed", result=result),
                ]
            ),
            delete=Mock(),
        )
        client = SimpleNamespace(
            dictate=SimpleNamespace(
                transcribe=Mock(side_effect=long_clip_error),
                jobs=jobs,
            )
        )
        with (
            patch.object(voice_utils, "get_client", return_value=client),
            patch("utils.voice.time.sleep"),
        ):
            transcription = voice_utils.transcribe_audio(
                b"audio longer than 30 seconds",
                language_code="en-IN",
                mode="codemix",
            )
        self.assertEqual(transcription["text"], "Finished transcript")
        self.assertEqual(transcription["transcript"], "Raw transcript")
        jobs.create.assert_called_once_with(
            file=b"audio longer than 30 seconds",
            language_code="en-in",
            mode="codemix",
        )
        jobs.delete.assert_called_once_with("job-1")

    def test_voice_converse_returns_provider_errors_without_500(self):
        with patch.object(
            app_module,
            "transcribe_audio",
            side_effect=voice_utils.TranscriptionError("Provider job failed."),
        ):
            response = self.client.post(
                "/api/voice/converse",
                headers=self.headers,
                data={
                    "audio": (BytesIO(b"audio"), "recording.webm"),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.get_json()["error"], "Provider job failed.")

    def test_text_receptionist_uses_summarized_ticket_description(self):
        message = "Hi, my refrigerator is not staying cold. Please send a repair person."
        lead = {
            "customer_name": "Test Customer",
            "phone": "9000000003",
            "service_required": "Appliance Repair",
            "preferred_time": "",
            "suggested_status": "new",
            "issue_description": message,
        }
        summary = "Refrigerator is not maintaining a cold temperature; inspect and repair."
        with (
            patch.object(app_module, "extract_lead_details", return_value=lead),
            patch.object(
                app_module,
                "summarize_service_issue",
                return_value=summary,
            ) as summarize,
            patch.object(app_module, "chat_completion", return_value="Booking confirmed."),
        ):
            response = self.client.post(
                "/api/receptionist/book",
                headers=self.headers,
                json={"message": message, "language_code": "en-IN"},
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["ticket"]["description"], summary)
        summarize.assert_called_once_with(message, language_code="en-IN")

    def test_lead_extraction_prompt_requires_rephrased_summary(self):
        transcript = "My AC is not cooling."
        fields = {
            "customer_name": "",
            "phone": "",
            "service_required": "AC repair",
            "locality": "",
            "preferred_time": "",
            "contact_details": "",
            "issue_description": "AC is not cooling.",
            "suggested_status": "new",
        }
        with patch(
            "utils.business.json_chat",
            return_value=json.dumps(fields),
        ) as json_chat:
            result = extract_lead_details(transcript, language_code="en-IN")
        system_prompt = json_chat.call_args.kwargs["messages"][0]["content"]
        self.assertIn("concise technician-ready summary", system_prompt)
        self.assertIn("not a verbatim copy", system_prompt)
        self.assertEqual(result["issue_description"], fields["issue_description"])


if __name__ == "__main__":
    unittest.main()
