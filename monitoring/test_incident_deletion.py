from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from tenants.models import Room, Tenant
from violations.models import DormitoryRule, Violation, Warning
from .models import CameraSource, Incident


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class IncidentDeletionTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(username="manager", password="StrongPass123!")
        self.incident = Incident.objects.create(incident_type="manual", details="Delete this record")
        self.url = f"/api/incidents/{self.incident.pk}/"

    def test_managers_and_administrators_can_delete_incidents_in_every_status(self):
        for role in [User.Role.MANAGER, User.Role.ADMIN]:
            self.manager.role = role
            self.manager.save()
            self.client.force_authenticate(self.manager)
            for state in Incident.Status.values:
                with self.subTest(role=role, state=state):
                    incident = Incident.objects.create(incident_type="manual", status=state)
                    url = f"/api/incidents/{incident.pk}/"
                    self.assertEqual(self.client.delete(url).status_code, 204)
                    self.assertFalse(Incident.objects.filter(pk=incident.pk).exists())
                    self.assertEqual(self.client.get(url).status_code, 404)
                    self.assertEqual(self.client.delete(url).status_code, 404)

    def test_unauthorized_deletion_keeps_incident(self):
        self.assertEqual(self.client.delete(self.url).status_code, 401)
        self.manager.role = "resident"
        self.manager.save()
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.client.delete(self.url).status_code, 403)
        self.assertTrue(Incident.objects.filter(pk=self.incident.pk).exists())

    def test_delete_retains_linked_records_tenant_room_camera_and_other_incidents(self):
        self.client.force_authenticate(self.manager)
        room = Room.objects.create(number="101")
        tenant = Tenant.objects.create(first_name="Alex", last_name="Tan", room=room)
        camera = CameraSource.objects.create(name="Lobby", location="Lobby", room=room)
        rule = DormitoryRule.objects.create(code="R-001", title="Quiet hours", category="Conduct", description="No noise")
        self.incident.status = Incident.Status.ASSIGNED
        self.incident.assigned_tenant = tenant
        self.incident.room = room
        self.incident.source = camera
        self.incident.verified_by = self.manager
        self.incident.verified_at = timezone.now()
        self.incident.save()
        warning = Warning.objects.create(tenant=tenant, rule=rule, incident=self.incident, message="Keep quiet", issued_by=self.manager)
        violation = Violation.objects.create(tenant=tenant, rule=rule, incident=self.incident, description="Noise", recorded_by=self.manager)
        other = Incident.objects.create(incident_type="manual", details="Keep this record")

        self.assertEqual(self.client.delete(self.url).status_code, 204)
        warning.refresh_from_db()
        violation.refresh_from_db()
        self.assertIsNone(warning.incident_id)
        self.assertIsNone(violation.incident_id)
        self.assertEqual(warning.tenant_id, tenant.pk)
        self.assertEqual(violation.tenant_id, tenant.pk)
        self.assertTrue(Room.objects.filter(pk=room.pk).exists())
        self.assertTrue(Tenant.objects.filter(pk=tenant.pk).exists())
        self.assertTrue(CameraSource.objects.filter(pk=camera.pk).exists())
        self.assertTrue(Incident.objects.filter(pk=other.pk).exists())
        history = self.client.get(f"/api/tenants/{tenant.pk}/history/")
        self.assertEqual(history.status_code, 200)
        self.assertEqual(len(history.data["warnings"]), 1)
        self.assertEqual(len(history.data["violations"]), 1)
        self.assertEqual(self.client.get("/api/dashboard/summary/").data["incidents_today"], 1)
