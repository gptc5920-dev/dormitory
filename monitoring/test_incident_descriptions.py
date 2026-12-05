from django.test import SimpleTestCase

from .models import Incident
from .serializers import IncidentSerializer
from .detector import Detection
from .incident_descriptions import detection_description


class IncidentDescriptionTests(SimpleTestCase):
    def test_description_adds_visible_context_without_claiming_an_action(self):
        bottle = Detection("bottle", "bottle", 0.9, (5, 5, 25, 25), "yolo")
        person = Detection("person", "person", 0.9, (60, 20, 95, 90), "yolo")
        details = detection_description("bottle", bottle, [bottle, person], (100, 100, 3))
        self.assertIn("upper left", details)
        self.assertIn("1 person, 1 bottle", details)
        self.assertIn("interaction is not established", details)
        self.assertNotIn("drinking", details)

    def test_drinking_description_states_observed_pose_and_uncertainty(self):
        pose = Detection("possible_drinking", "Possible drinking gesture", .8, (30, 30, 70, 70), "pose_bottle_proximity")
        details = detection_description("possible_drinking", pose, [pose], (100, 100, 3))
        self.assertIn("bottle near their mouth and a raised hand", details)
        self.assertIn("possible drinking gesture", details)
        self.assertIn("contents cannot be determined", details)
        self.assertIn("middle center", details)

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
