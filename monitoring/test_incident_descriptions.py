from django.test import SimpleTestCase

from .models import Incident
from .serializers import IncidentSerializer


class IncidentDescriptionTests(SimpleTestCase):
    def test_legacy_detection_is_presented_as_a_sentence(self):
        incident = Incident(
            incident_type="bottle",
            details="Automated bottle; method: yolo. Manager verification required. Alcohol content cannot be determined; staff must review the evidence.",
            detected_labels=[{"incident_type": "bottle", "label": "bottle", "method": "yolo"}],
        )
        details = IncidentSerializer(incident).data["details"]
        self.assertIn("A bottle was detected", details)
        self.assertIn("contents cannot be determined", details)
        self.assertNotIn("yolo", details)

    def test_edited_and_manual_details_are_preserved(self):
        incident = Incident(incident_type="manual", details="A resident reported loud music.")
        self.assertEqual(IncidentSerializer(incident).data["details"], incident.details)
        incident.incident_type = "bottle"
        incident.detected_labels = [{"incident_type": "bottle", "label": "bottle", "method": "yolo"}]
        self.assertEqual(IncidentSerializer(incident).data["details"], incident.details)
