import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app, default_database_path


class InvitationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = str(Path(self.temp_dir.name) / "test.sqlite3")
        app = create_app(
            {
                "TESTING": True,
                "DATABASE": database_path,
                "SECRET_KEY": "test-only-secret",
            }
        )
        self.client = app.test_client()
        self.database_path = database_path

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_signup_login_and_password_hashing(self) -> None:
        response = self.client.post(
            "/api/signup",
            json={"email": "Guest@example.com", "password": "long-password-1"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json["authenticated"])

        connection = sqlite3.connect(self.database_path)
        try:
            password_hash = connection.execute(
                "SELECT password_hash FROM users WHERE email = ?", ("guest@example.com",)
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertNotEqual(password_hash, "long-password-1")

        self.client.post("/api/logout")
        wrong_password = self.client.post(
            "/api/login",
            json={"email": "guest@example.com", "password": "wrong-password"},
        )
        self.assertEqual(wrong_password.status_code, 401)
        login = self.client.post(
            "/api/login",
            json={"email": "guest@example.com", "password": "long-password-1"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json["email"], "guest@example.com")

    def test_invitation_requires_login_and_share_is_public(self) -> None:
        unauthorized = self.client.get("/api/invitation")
        self.assertEqual(unauthorized.status_code, 401)
        self.client.post(
            "/api/signup",
            json={"email": "share@example.com", "password": "long-password-2"},
        )
        invitation = {
            "couple": {"brideName": "आशा", "groomName": "अमन"},
            "hosts": {},
            "event": {"titleHindi": "शुभ विवाह"},
            "venue": {"name": "Rose Hall"},
            "schedule": {"events": [{"title": "विवाह"}]},
            "design": {"template": "floral"},
            "media": {},
            "footer": {},
        }
        saved = self.client.put("/api/invitation", json={"invitation": invitation})
        self.assertEqual(saved.status_code, 200)
        token = saved.json["token"]

        public_invitation = self.client.get(f"/api/shared/{token}")
        self.assertEqual(public_invitation.status_code, 200)
        self.assertEqual(public_invitation.json["invitation"], invitation)

        self.client.post("/api/logout")
        private_invitation = self.client.get("/api/invitation")
        self.assertEqual(private_invitation.status_code, 401)

    def test_duplicate_email_and_short_password_are_rejected(self) -> None:
        short_password = self.client.post(
            "/api/signup", json={"email": "a@example.com", "password": "short"}
        )
        self.assertEqual(short_password.status_code, 400)
        self.client.post(
            "/api/signup", json={"email": "a@example.com", "password": "long-password-3"}
        )
        duplicate = self.client.post(
            "/api/signup", json={"email": "A@example.com", "password": "long-password-4"}
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_invitations_are_isolated_per_account(self) -> None:
        self.client.post(
            "/api/signup",
            json={"email": "first@example.com", "password": "long-password-5"},
        )
        invitation = {
            "couple": {},
            "hosts": {},
            "event": {},
            "venue": {},
            "schedule": {"events": []},
            "media": {},
            "footer": {},
        }
        self.client.put("/api/invitation", json={"invitation": invitation})
        self.client.post("/api/logout")
        self.client.post(
            "/api/signup",
            json={"email": "second@example.com", "password": "long-password-6"},
        )
        response = self.client.get("/api/invitation")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json["invitation"])

    def test_database_path_uses_writable_vercel_temp_directory(self) -> None:
        with patch.dict(os.environ, {"VERCEL": "1"}):
            path = default_database_path("/var/task/instance")
        self.assertEqual(path, str(Path(tempfile.gettempdir()) / "wedding_invites.sqlite3"))

        with patch.dict(os.environ):
            os.environ.pop("VERCEL", None)
            local_path = default_database_path("project/instance")
        self.assertEqual(local_path, str(Path("project/instance") / "wedding_invites.sqlite3"))


if __name__ == "__main__":
    unittest.main()