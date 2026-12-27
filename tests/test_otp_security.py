import copy
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from flask import Flask

import db
from auth import init_auth


class _Snapshot:
    exists = True

    def __init__(self, data):
        self._data = copy.deepcopy(data)

    def to_dict(self):
        return copy.deepcopy(self._data)


class _Document:
    def __init__(self, data):
        self.data = data

    def get(self, transaction=None):
        return _Snapshot(self.data)

    def set(self, values, merge=False):
        if merge:
            self.data.update(copy.deepcopy(values))
        else:
            self.data = copy.deepcopy(values)

    def update(self, values):
        self.data.update(copy.deepcopy(values))


class _Transaction:
    def set(self, document, values, merge=False):
        document.set(values, merge=merge)

    def update(self, document, values):
        document.update(values)


class _FirestoreClient:
    def transaction(self):
        return _Transaction()


class OtpSecurityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2030, 1, 1, tzinfo=UTC)
        self.document = _Document(
            {
                "verified": False,
                "otp_code": "123456",
                "otp_expires_at": self.now + timedelta(minutes=10),
                "otp_attempts": 0,
                "otp_sent_at": [self.now - timedelta(minutes=2)],
            }
        )
        self.patches = (
            patch("db._user_ref", return_value=self.document),
            patch("db._client", return_value=_FirestoreClient()),
            patch("db._now", return_value=self.now),
            patch("db.firestore.transactional", side_effect=lambda function: function),
        )
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def test_fifth_incorrect_attempt_invalidates_otp(self):
        for _ in range(5):
            self.assertFalse(db.verify_otp("user-1", "000000"))

        self.assertIsNone(self.document.data["otp_code"])
        self.assertIsNone(self.document.data["otp_expires_at"])
        self.assertEqual(self.document.data["otp_attempts"], 5)
        self.assertFalse(db.verify_otp("user-1", "123456"))

    def test_successful_verification_invalidates_otp(self):
        self.assertTrue(db.verify_otp("user-1", "123456"))
        self.assertTrue(self.document.data["verified"])
        self.assertIsNone(self.document.data["otp_code"])
        self.assertIsNone(self.document.data["otp_expires_at"])
        self.assertFalse(db.verify_otp("user-1", "123456"))

    def test_expired_code_is_invalidated(self):
        self.document.data["otp_expires_at"] = self.now - timedelta(seconds=1)

        self.assertFalse(db.verify_otp("user-1", "123456"))
        self.assertIsNone(self.document.data["otp_code"])
        self.assertIsNone(self.document.data["otp_expires_at"])

    def test_resend_rate_limit_enforces_cooldown_and_hourly_cap(self):
        self.document.data["otp_sent_at"] = [
            self.now - timedelta(seconds=30),
        ]
        with self.assertRaises(db.OTPResendRateLimitError):
            db.save_otp("user-1", "654321")

        self.document.data["otp_sent_at"] = [
            self.now - timedelta(minutes=5),
            self.now - timedelta(minutes=4),
            self.now - timedelta(minutes=3),
            self.now - timedelta(minutes=2),
            self.now - timedelta(minutes=1),
        ]
        with self.assertRaises(db.OTPResendRateLimitError):
            db.save_otp("user-1", "654321")

    def test_registration_generates_otp_with_secrets(self):
        app = Flask(
            __name__,
            template_folder=Path(__file__).resolve().parents[1] / "templates",
        )
        app.secret_key = "test-secret"
        init_auth(app)
        client = app.test_client()
        with (
            patch("auth.db.create_user", return_value={"id": "user-1"}),
            patch("auth.secrets.randbelow", return_value=0) as randbelow,
            patch("auth.db.save_otp") as save_otp,
            patch("auth.email_utils.send_otp_email", return_value=True) as send_email,
        ):
            client.post(
                "/register",
                data={
                    "username": "jane",
                    "full_name": "Jane Smith",
                    "email": "jane@example.com",
                    "password": "secure-password",
                    "confirm_password": "secure-password",
                },
            )

        randbelow.assert_called_once_with(900_000)
        save_otp.assert_called_once_with("user-1", "100000")
        self.assertEqual(send_email.call_args.args[1], "100000")

    def test_resend_endpoint_surfaces_account_rate_limit(self):
        app = Flask(
            __name__, template_folder=Path(__file__).resolve().parents[1] / "templates"
        )
        app.secret_key = "test-secret"
        init_auth(app)
        client = app.test_client()
        with (
            patch("auth.db.get_user_by_id", return_value={"email": "jane@example.com"}),
            patch(
                "auth.db.save_otp",
                side_effect=db.OTPResendRateLimitError("Please wait before retrying."),
            ),
            patch("auth.email_utils.send_otp_email") as send_email,
        ):
            with client.session_transaction() as session:
                session["verify_user_id"] = "user-1"
            response = client.post("/verify", data={"action": "resend"})

        self.assertIn(b"Please wait before retrying.", response.data)
        send_email.assert_not_called()


if __name__ == "__main__":
    unittest.main()
