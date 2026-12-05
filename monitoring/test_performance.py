import json
from statistics import median
from time import perf_counter

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from accounts.models import User
from tenants.models import Room, Tenant
from .models import CameraSource, Incident, IncidentEvidence, SharedCameraFrame


class QueryPerformanceTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user(username='performance-manager')
        cls.room = Room.objects.create(number='PERF-1', capacity=50)
        cls.tenant = Tenant.objects.create(first_name='Test', last_name='Resident', room=cls.room)
        cls.source = CameraSource.objects.create(name='Performance camera', location='Test', room=cls.room)
        for _ in range(30):
            incident = Incident.objects.create(incident_type='bottle', room=cls.room, source=cls.source, assigned_tenant=cls.tenant, verified_by=cls.manager)
            IncidentEvidence.objects.create(incident=incident, image=b'x' * 65536)
        SharedCameraFrame.objects.create(source=cls.source, image=b'jpeg preview')

    def setUp(self):
        self.client.force_authenticate(self.manager)

    def measure(self, path):
        durations = []
        for _ in range(5):
            with CaptureQueriesContext(connection) as queries:
                started = perf_counter()
                response = self.client.get(path)
                durations.append((perf_counter() - started) * 1000)
            self.assertEqual(response.status_code, 200)
        result = {'path': path, 'queries': len(queries), 'median_ms': round(median(durations), 2), 'response_bytes': len(response.content)}
        print('PERFORMANCE ' + json.dumps(result))
        return queries

    def test_alert_feed_has_constant_query_count(self):
        queries = self.measure('/api/incidents/alerts/?after=0')
        self.assertLessEqual(len(queries), 2)
        self.assertFalse(any('"monitoring_incidentevidence"."image"' in query['sql'] for query in queries))

    def test_dashboard_has_bounded_query_count(self):
        self.assertLessEqual(len(self.measure('/api/dashboard/summary/')), 8)

    def test_incident_list_does_not_fetch_image_blobs(self):
        queries = self.measure('/api/incidents/?page_size=30')
        self.assertLessEqual(len(queries), 2)
        self.assertFalse(any('"monitoring_incidentevidence"."image"' in query['sql'] for query in queries))

    def test_current_shared_preview_does_not_write_to_database(self):
        queries = self.measure(f'/api/camera-sources/{self.source.pk}/shared-frame/')
        self.assertFalse(any(query['sql'].lstrip().upper().startswith(('DELETE', 'UPDATE', 'INSERT')) for query in queries))
