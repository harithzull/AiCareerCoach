import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.email_verification import make_verification_token
from accounts.models import SocialAccount, UserProfile


class AuthLifecycleAndOAuthTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="Strong-Password-123!",
        )
        self.profile = UserProfile.objects.create(user=self.user, field_of_study="Computing/IT", experience_level="Internship")
        self.other = User.objects.create_user(
            username="bob",
            email="bob@example.com",
            password="Strong-Password-456!",
        )

    def test_email_verification_token_flow(self):
        token = make_verification_token(self.user)
        resp = self.client.get(reverse("accounts:verify_email", args=[token]))
        self.assertEqual(resp.status_code, 302)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.email_verified)
        self.assertIsNotNone(self.profile.email_verified_at)

        # Tampered token rejected gracefully
        bad = self.client.get(reverse("accounts:verify_email", args=["invalid-token"]))
        self.assertEqual(bad.status_code, 302)

    def test_password_reset_view_renders_and_accepts_post(self):
        resp = self.client.get(reverse("accounts:password_reset"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Reset your password")
        post = self.client.post(reverse("accounts:password_reset"), {"email": "alice@example.com"})
        self.assertRedirects(post, reverse("accounts:password_reset_done"))

    @override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id", GOOGLE_OAUTH_CLIENT_SECRET="test-secret")
    def test_google_oauth_pkce_creates_verified_user_and_rejects_bad_state(self):
        start = self.client.get(reverse("accounts:google_login"))
        self.assertEqual(start.status_code, 302)
        self.assertIn("accounts.google.com/o/oauth2/v2/auth", start.url)
        self.assertIn("code_challenge_method=S256", start.url)
        state = self.client.session["google_oauth_state"]

        # Forged state rejected
        bad_cb = self.client.get(reverse("accounts:google_callback"), {"code": "abc", "state": "wrong-state"})
        self.assertRedirects(bad_cb, reverse("accounts:login"))

        # Valid callback creates verified user + SocialAccount
        self.client.get(reverse("accounts:google_login"))
        state = self.client.session["google_oauth_state"]

        mock_client = MagicMock()
        mock_token = MagicMock()
        mock_token.json.return_value = {"access_token": "tok-123"}
        mock_info = MagicMock()
        mock_info.json.return_value = {
            "sub": "google-sub-999",
            "email": "newgoogle@example.com",
            "email_verified": True,
            "given_name": "Harith",
            "family_name": "Dev",
        }
        mock_client.__enter__.return_value.post.return_value = mock_token
        mock_client.__enter__.return_value.get.return_value = mock_info

        with patch("httpx.Client", return_value=mock_client):
            cb = self.client.get(reverse("accounts:google_callback"), {"code": "valid-code", "state": state})
        self.assertRedirects(cb, "/dashboard/", fetch_redirect_response=False)
        social = SocialAccount.objects.get(provider="google", provider_sub="google-sub-999")
        self.assertEqual(social.user.email, "newgoogle@example.com")
        self.assertTrue(social.user.profile.email_verified)
        self.assertFalse(social.user.has_usable_password())

    @override_settings(GOOGLE_OAUTH_CLIENT_ID="test-client-id", GOOGLE_OAUTH_CLIENT_SECRET="test-secret")
    def test_google_oauth_blocks_takeover_of_unverified_local_account(self):
        self.client.get(reverse("accounts:google_login"))
        state = self.client.session["google_oauth_state"]

        mock_client = MagicMock()
        mock_token = MagicMock()
        mock_token.json.return_value = {"access_token": "tok-123"}
        mock_info = MagicMock()
        mock_info.json.return_value = {
            "sub": "google-sub-alice",
            "email": "alice@example.com",
            "email_verified": True,
        }
        mock_client.__enter__.return_value.post.return_value = mock_token
        mock_client.__enter__.return_value.get.return_value = mock_info

        with patch("httpx.Client", return_value=mock_client):
            cb = self.client.get(reverse("accounts:google_callback"), {"code": "valid-code", "state": state})
        self.assertRedirects(cb, reverse("accounts:login"))
        self.assertFalse(SocialAccount.objects.filter(provider_sub="google-sub-alice").exists())

    def test_data_export_and_permanent_account_deletion(self):
        self.client.force_login(self.user)
        export = self.client.get(reverse("accounts:export_data"))
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export["Content-Type"], "application/json")
        self.assertIn("no-store", export["Cache-Control"])
        parsed = json.loads(export.content.decode("utf-8"))
        self.assertEqual(parsed["account"]["username"], "alice")
        self.assertEqual(parsed["profile"]["field_of_study"], "Computing/IT")

        # Wrong confirmation does NOT delete
        self.client.post(reverse("accounts:delete_account"), {"confirm_delete": "NO", "password": "Strong-Password-123!"})
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

        # Wrong password does NOT delete
        self.client.post(reverse("accounts:delete_account"), {"confirm_delete": "DELETE", "password": "wrong"})
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

        # Exact confirmation + valid password deletes user & leaves bob intact
        del_resp = self.client.post(
            reverse("accounts:delete_account"),
            {"confirm_delete": "DELETE", "password": "Strong-Password-123!"},
        )
        self.assertRedirects(del_resp, "/")
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.other.pk).exists())

    @override_settings(TURNSTILE_SITE_KEY="site-k", TURNSTILE_SECRET_KEY="secret-k")
    def test_turnstile_blocks_registration_when_missing_token(self):
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "username": "botuser",
                "email": "bot@example.com",
                "password1": "Strong-Password-999!",
                "password2": "Strong-Password-999!",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="botuser").exists())
