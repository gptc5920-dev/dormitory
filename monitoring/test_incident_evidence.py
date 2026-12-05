from io import BytesIO, StringIO
from tempfile import TemporaryDirectory

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APITestCase

from accounts.models import User
from .models import Incident, IncidentEvidence


class IncidentEvidenceTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="manager", role=User.Role.MANAGER)
        self.client.force_authenticate(self.user)
        image = BytesIO()
        Image.new("RGB", (64, 48), "green").save(image, format="JPEG")
        self.image = image.getvalue()
        self.incident = Incident.objects.create(incident_type="person")
        self.url = f"/api/incidents/{self.incident.pk}/evidence/"

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_database_evidence_works_without_media_files_or_public_media_url(self):
        IncidentEvidence.objects.create(incident=self.incident, image=self.image)
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory, MEDIA_URL="https://wrong.example/media/"):
            record = self.client.get(f'/api/incidents/{self.incident.pk}/').data
            self.assertTrue(record['snapshot'].endswith(self.url))
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, self.image)
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_existing_file_is_supported_and_missing_file_returns_json(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            self.incident.snapshot.save('legacy.jpg', SimpleUploadedFile('legacy.jpg', self.image))
            response = self.client.get(self.url)
            self.assertEqual(b''.join(response.streaming_content), self.image)
            self.incident.snapshot.storage.delete(self.incident.snapshot.name)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 404)
            self.assertIn('missing', response.data['detail'])

    def test_manual_upload_is_persisted_in_database(self):
        upload = SimpleUploadedFile('evidence.jpg', self.image, content_type='image/jpeg')
        response = self.client.post('/api/incidents/', {'incident_type': 'manual', 'snapshot': upload})
        self.assertEqual(response.status_code, 201)
        saved = IncidentEvidence.objects.get(incident_id=response.data['id'])
        self.assertEqual(bytes(saved.image), self.image)
        self.assertTrue(response.data['snapshot'].endswith(f"/api/incidents/{response.data['id']}/evidence/"))

    def test_deleting_incident_deletes_its_database_evidence(self):
        IncidentEvidence.objects.create(incident=self.incident, image=self.image)
        self.client.delete(f'/api/incidents/{self.incident.pk}/')
        self.assertFalse(IncidentEvidence.objects.exists())

    def test_backfill_preserves_available_legacy_images_and_skips_missing_files(self):
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            self.incident.snapshot.save('legacy.jpg', SimpleUploadedFile('legacy.jpg', self.image))
            Incident.objects.create(incident_type='person', snapshot='missing.jpg')
            output = StringIO()
            call_command('backfill_incident_evidence', stdout=output)
            self.assertEqual(bytes(IncidentEvidence.objects.get(incident=self.incident).image), self.image)
            self.assertIn('Copied 1 snapshots. 1 originals', output.getvalue())
