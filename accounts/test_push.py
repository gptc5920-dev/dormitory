import base64
from unittest.mock import Mock, patch

from django.test import override_settings
from rest_framework.test import APITestCase
from pywebpush import WebPushException

from .models import PushSubscription, User
from .push import _send_incident, enqueue_incident_push


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


@override_settings(VAPID_PUBLIC_KEY="public", VAPID_PRIVATE_KEY="private", VAPID_SUBJECT="mailto:admin@example.com")
class PushTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="manager", role=User.Role.MANAGER)
        self.client.force_authenticate(self.user)
        self.data = {"endpoint": "https://fcm.googleapis.com/fcm/send/example", "keys": {"p256dh": b64(b'\x04' + b'x' * 64), "auth": b64(b'y' * 16)}}

    def test_register_delete_and_reject_untrusted_push_hosts(self):
        self.assertEqual(self.client.post('/api/push/subscription/', self.data, format='json').status_code, 204)
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.assertEqual(self.client.post('/api/push/subscription/', self.data, format='json').status_code, 204)
        self.assertEqual(PushSubscription.objects.count(), 1)
        bad = {**self.data, "endpoint": "https://127.0.0.1/internal"}
        self.assertEqual(self.client.post('/api/push/subscription/', bad, format='json').status_code, 400)
        self.assertEqual(self.client.delete('/api/push/subscription/', {"endpoint": self.data['endpoint']}, format='json').status_code, 204)
        self.assertFalse(PushSubscription.objects.exists())
        self.client.force_authenticate(None)
        self.assertIn(self.client.get('/api/push/config/').status_code, (401, 403))

    @patch('accounts.push.webpush')
    def test_sends_only_to_active_opted_in_managers_and_removes_expired(self, send):
        self.client.post('/api/push/subscription/', self.data, format='json')
        other = User.objects.create_user(username='disabled', desktop_alerts=False)
        PushSubscription.objects.create(user=other, endpoint_hash='b' * 64, endpoint='https://fcm.googleapis.com/other', p256dh='x', auth='y')
        _send_incident(17)
        self.assertEqual(send.call_count, 1)
        self.assertIn('/incidents?incident=17', send.call_args.kwargs['data'])
        send.side_effect = WebPushException('gone', response=Mock(status_code=410))
        _send_incident(18)
        self.assertFalse(PushSubscription.objects.filter(user=self.user).exists())

    @patch('accounts.push.executor.submit')
    def test_delivery_starts_only_after_transaction_commit(self, submit):
        with self.captureOnCommitCallbacks(execute=True):
            enqueue_incident_push(123)
            submit.assert_not_called()
        submit.assert_called_once_with(_send_incident, 123)

    @override_settings(VAPID_PUBLIC_KEY='', VAPID_PRIVATE_KEY='', VAPID_SUBJECT='')
    def test_missing_keys_are_reported(self):
        self.assertFalse(self.client.get('/api/push/config/').data['enabled'])
        self.assertEqual(self.client.post('/api/push/subscription/', self.data, format='json').status_code, 503)

    @patch('monitoring.services.enqueue_incident_push')
    def test_detected_anomaly_schedules_push(self, enqueue):
        from tempfile import TemporaryDirectory
        import numpy as np
        from monitoring.detector import Detection
        from monitoring.services import create_detection_incidents

        detection = Detection('bottle', 'bottle', .9, (1, 1, 20, 20), 'yolo')
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            incidents = create_detection_incidents(np.zeros((32, 32, 3), dtype=np.uint8), [detection], 'Lobby')
        enqueue.assert_called_once_with(incidents[0].pk)
