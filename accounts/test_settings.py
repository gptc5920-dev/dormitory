from django.core.cache import cache
from django.test import override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from .models import User


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AccountSettingsTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="staff", password="Original123!", role="manager")
        self.other = User.objects.create_user(username="other", password="Other123!")
        self.token = Token.objects.create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")

    def password_change(self, **changes):
        return self.client.post("/api/auth/change-password/", {
            "current_password": "Original123!",
            "new_password": "ChangedSecure456!",
            "confirm_password": "ChangedSecure456!",
            **changes,
        }, format="json")

    def test_settings_require_authentication(self):
        self.client.credentials()
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)
        self.assertEqual(self.client.patch("/api/auth/me/", {"first_name": "Changed"}).status_code, 401)
        self.assertEqual(self.password_change().status_code, 401)

    def test_profile_and_notification_changes_persist_only_for_current_account(self):
        response = self.client.patch("/api/auth/me/", {
            "id": self.other.pk, "first_name": "Alex", "last_name": "Tan",
            "email": "alex@example.com", "desktop_alerts": False,
            "role": "admin", "is_active": False, "username": "replaced",
            "password": "Unexpected456!", "is_superuser": True,
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.user.first_name, "Alex")
        self.assertEqual(self.user.email, "alex@example.com")
        self.assertFalse(self.user.desktop_alerts)
        self.assertEqual(self.user.role, "manager")
        self.assertEqual(self.user.username, "staff")
        self.assertTrue(self.user.is_active)
        self.assertFalse(self.user.is_superuser)
        self.assertTrue(self.user.check_password("Original123!"))
        self.assertEqual(self.other.first_name, "")
        self.assertTrue(self.other.desktop_alerts)
        saved = self.client.get("/api/auth/me/")
        self.assertEqual(saved.data["last_name"], "Tan")
        self.assertFalse(saved.data["desktop_alerts"])
        self.assertNotIn("password", saved.data)

    def test_invalid_settings_do_not_partially_save(self):
        response = self.client.patch("/api/auth/me/", {
            "first_name": "Changed", "email": "invalid", "desktop_alerts": "invalid",
        }, format="json")
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "")
        self.assertTrue(self.user.desktop_alerts)

    def test_login_returns_saved_notification_preference(self):
        self.user.desktop_alerts = False
        self.user.save()
        self.client.credentials()
        response = self.client.post("/api/auth/login/", {
            "username": "staff", "password": "Original123!",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["user"]["desktop_alerts"])

    def test_wrong_current_password_does_not_revoke_session(self):
        self.assertEqual(self.password_change(current_password="Wrong123!").status_code, 400)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Original123!"))

    def test_mismatched_weak_similar_and_unchanged_passwords_are_rejected(self):
        for new, confirm in [
            ("ChangedSecure456!", "Mismatch123!"), ("12345678", "12345678"),
            ("staff", "staff"), ("Original123!", "Original123!"),
        ]:
            with self.subTest(new=new):
                self.assertEqual(self.password_change(new_password=new, confirm_password=confirm).status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Original123!"))

    def test_password_change_revokes_token_and_preserves_whitespace(self):
        password = "  ChangedSecure456!  "
        response = self.password_change(new_password=password, confirm_password=password)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 401)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(password))
        self.client.credentials()
        self.assertEqual(self.client.post("/api/auth/login/", {
            "username": "staff", "password": "Original123!",
        }).status_code, 400)
        self.assertEqual(self.client.post("/api/auth/login/", {
            "username": "staff", "password": password,
        }).status_code, 200)

    def test_password_change_is_rate_limited(self):
        for _ in range(10):
            self.assertEqual(self.password_change(current_password="Wrong123!").status_code, 400)
        self.assertEqual(self.password_change().status_code, 429)
