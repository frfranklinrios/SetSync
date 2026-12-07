#!/usr/bin/env python3
"""Testes de regressão de hardening de segurança (auth, signup, LGPD, exclusão)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test_sec.db"
os.environ["SECRET_KEY"] = "test-secret-key-min-32-chars-long!!"
os.environ["FLASK_ENV"] = "development"


class SecurityHardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import app
        from db import init_db

        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.app = app
        init_db()

    def setUp(self):
        from security import _rate_buckets, _rate_lock

        with _rate_lock:
            _rate_buckets.clear()
        self.client = self.app.test_client()

    def test_password_reset_token_single_use(self):
        from blueprints.auth import _password_fingerprint, _password_reset_serializer
        from db import create_user, get_user_by_email, verify_password

        uid = create_user(
            "replayuser", "replay@test.com", "SenhaAntiga123!", display_name="Replay"
        )
        self.assertTrue(uid)
        user = get_user_by_email("replay@test.com")
        with self.app.app_context():
            token = _password_reset_serializer().dumps(
                {"e": user["email"], "p": _password_fingerprint(user)}
            )

        # Primeiro reset deve funcionar
        resp1 = self.client.post(
            f"/auth/reset/{token}",
            data={"password": "NovaSenhaSegura1!", "confirm": "NovaSenhaSegura1!"},
        )
        self.assertEqual(resp1.status_code, 200)
        self.assertIn("Senha redefinida com sucesso", resp1.get_data(as_text=True))
        self.assertTrue(verify_password(uid, "NovaSenhaSegura1!"))

        # Replay do mesmo token deve ser rejeitado
        resp2 = self.client.post(
            f"/auth/reset/{token}",
            data={"password": "OutraSenhaQualquer1!", "confirm": "OutraSenhaQualquer1!"},
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertIn("inválido ou expirado", resp2.get_data(as_text=True).lower())
        self.assertTrue(verify_password(uid, "NovaSenhaSegura1!"))

    def test_recuperar_senha_per_ip_rate_limit(self):
        with (
            patch("email_service.is_configured", return_value=True),
            patch("whatsapp_service.is_configured", return_value=False),
        ):
            for i in range(15):
                resp = self.client.post(
                    "/auth/recuperar-senha",
                    data={"email": f"naoexiste{i}@example.com"},
                )
                self.assertEqual(resp.status_code, 200)
            resp_blocked = self.client.post(
                "/auth/recuperar-senha",
                data={"email": "naoexiste999@example.com"},
            )
            self.assertIn("muitas tentativas", resp_blocked.get_data(as_text=True).lower())

    def test_login_per_ip_rate_limit(self):
        for i in range(30):
            resp = self.client.post(
                "/auth/login",
                data={"username": f"spray_user_{i}", "password": "wrongpassword"},
            )
            self.assertEqual(resp.status_code, 200)
        resp_blocked = self.client.post(
            "/auth/login",
            data={"username": "spray_user_final", "password": "wrongpassword"},
        )
        self.assertIn("muitas tentativas", resp_blocked.get_data(as_text=True).lower())

    def test_open_redirects_blocked(self):
        from db import create_user

        uid = create_user(
            "rediruser", "redir@test.com", "SenhaForte123!", display_name="Redir"
        )
        with self.client.session_transaction() as sess:
            sess["user_id"] = uid
            sess["username"] = "rediruser"
            sess["display_name"] = "Redir"

        for bad_next in ("https://evil.com/phish", "//evil.com/phish", "/\\evil.com"):
            resp = self.client.get(f"/auth/nome?next={bad_next}")
            self.assertEqual(resp.status_code, 302)
            self.assertNotIn("evil.com", resp.headers.get("Location", ""))

            resp_sair = self.client.get(f"/auth/sair?next={bad_next}")
            self.assertEqual(resp_sair.status_code, 302)
            self.assertNotIn("evil.com", resp_sair.headers.get("Location", ""))

    def test_loja_cors_blocks_localhost_in_production(self):
        with patch.dict(os.environ, {"FLASK_ENV": "production"}):
            resp_local = self.client.get(
                "/auth/me", headers={"Origin": "http://localhost:5173"}
            )
            self.assertNotIn("Access-Control-Allow-Origin", resp_local.headers)

            resp_prod = self.client.get(
                "/auth/me", headers={"Origin": "https://loja.unissono.app"}
            )
            self.assertEqual(
                resp_prod.headers.get("Access-Control-Allow-Origin"),
                "https://loja.unissono.app",
            )

    def test_account_deletion_blocked_while_impersonating(self):
        from db import create_user, get_user

        uid = create_user(
            "impdeluser", "impdel@test.com", "SenhaForte123!", display_name="ImpDel"
        )
        with self.client.session_transaction() as sess:
            sess["user_id"] = uid
            sess["username"] = "impdeluser"
            sess["display_name"] = "ImpDel"
            sess["impersonator_id"] = "master-id"

        resp = self.client.post(
            "/auth/excluir-conta", data={"confirm_username": "impdeluser"}
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIsNotNone(get_user(uid))

    def test_signup_guard_subdomain_and_malformed_email(self):
        from signup_guard import is_blocked_email_domain

        self.assertTrue(is_blocked_email_domain("bot@sub.mailinator.com"))
        self.assertTrue(is_blocked_email_domain("a@gmail.com@mailinator.com"))
        self.assertFalse(is_blocked_email_domain("not-an-email"))

    def test_lgpd_outside_request_context_and_secure_cookie(self):
        from flask import make_response

        from lgpd import apply_consent_cookie, session_tracking_consent

        self.assertIsNone(session_tracking_consent())
        with self.app.test_request_context("/", base_url="https://unissono.app"):
            resp = make_response("ok")
            apply_consent_cookie(resp, True)
            set_cookie = resp.headers.get("Set-Cookie", "")
            self.assertIn("Secure", set_cookie)
            self.assertIn("HttpOnly", set_cookie)

    def test_account_deletion_empty_user_id(self):
        from account_deletion import delete_user_account

        ok, _msg = delete_user_account("")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
