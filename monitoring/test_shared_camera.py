from datetime import timedelta
from io import BytesIO
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from .models import CameraSource, SharedCameraFrame


class SharedCameraTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="camera-user", role=User.Role.MANAGER)
        self.client.force_authenticate(self.user)
        self.source = CameraSource.objects.create(name="Webcam", location="Lobby", source_type="webcam")
        self.url = f"/api/camera-sources/{self.source.pk}/shared-frame/"

    def test_shared_frames_are_authenticated_and_expire(self):
        image = BytesIO()
        Image.new("RGB", (100, 80)).save(image, format="JPEG")
        upload = SimpleUploadedFile("frame.jpg", image.getvalue(), content_type="image/jpeg")
        self.assertEqual(self.client.post(self.url, {"frame": upload}).status_code, 204)
        response = self.client.get(self.url)
        self.assertTrue(response.data["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        SharedCameraFrame.objects.filter(source=self.source).update(updated_at=timezone.now() - timedelta(seconds=13))
        self.assertIsNone(self.client.get(self.url).data["image"])
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url).status_code, (401, 403))

    def test_invalid_frames_and_disabled_sources_are_rejected(self):
        upload = SimpleUploadedFile("bad.jpg", b"not a jpeg", content_type="image/jpeg")
        self.assertEqual(self.client.post(self.url, {"frame": upload}).status_code, 400)
        self.source.is_enabled = False
        self.source.save()
        self.assertEqual(self.client.get(self.url).status_code, 400)
