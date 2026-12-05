from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import hashlib

import numpy as np
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .detector import Detection, LightweightDetector, ModelBackend
from .models import DetectionConfirmation
from .services import confirm_detections, create_detection_incidents


class DetectorQualityTests(SimpleTestCase):
    def test_missing_model_is_retried_when_installed_and_inference_errors_are_exposed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "model.pt"
            backend = ModelBackend(path)
            backend.load()
            self.assertIsNone(backend.model)
            path.write_bytes(b"new model")
            model = Mock(names={0: "bottle"})
            with patch("ultralytics.YOLO", return_value=model) as load:
                backend.load()
                load.assert_called_once()
                self.assertEqual(backend.labels, {"bottle"})
                model.predict.side_effect = RuntimeError("unsupported runtime")
                self.assertEqual(backend.predict(np.zeros((10, 10, 3))), [])
                self.assertIn("unsupported runtime", backend.error)

    @override_settings(ENABLE_FIRE_VISUAL_CUES=False)
    def test_gray_wall_cannot_generate_heuristic_smoke(self):
        detector = LightweightDetector()
        for backend in (detector.objects, detector.hazards, detector.pose):
            backend.predict = Mock(return_value=[])
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[20:160, 70:230] = 140
        self.assertEqual(detector.detect(frame), [])
        self.assertNotIn("possible_smoke", [item.incident_type for item in detector._detect_visual_cues(frame)])

    def test_model_labels_and_per_class_thresholds_preserve_bottles(self):
        def box(class_id, confidence):
            return SimpleNamespace(cls=[class_id], conf=[confidence], xyxy=np.array([[20, 30, 70, 150]]))
        result = SimpleNamespace(names={0: "bottle", 1: "smoke", 2: "chair"}, boxes=[box(0, .40), box(1, .40), box(2, .99)])
        detections = LightweightDetector._boxes([result], {"bottle": .35, "possible_smoke": .55}, "yolo")
        self.assertEqual([item.incident_type for item in detections], ["bottle"])

    def test_capabilities_reflect_actual_classes_and_runtime_errors(self):
        detector = LightweightDetector()
        for backend in (detector.objects, detector.hazards, detector.pose):
            backend.load = Mock()
            backend.error = ""
        detector.objects.model = SimpleNamespace(names={0: "smoke"})
        detector.hazards.model = None
        detector.pose.model = SimpleNamespace(names={0: "person"})
        capabilities = detector.status()["capabilities"]
        self.assertFalse(capabilities["bottle"]["ready"])
        self.assertTrue(capabilities["smoke"]["ready"])
        self.assertFalse(capabilities["possible_drinking"]["ready"])
        detector.objects.model.names = {0: "bottle"}
        detector.objects.error = "Object inference failed"
        capabilities = detector.status()["capabilities"]
        self.assertFalse(capabilities["bottle"]["ready"])
        self.assertIn("Object inference failed", capabilities["bottle"]["detail"])

    def pose(self):
        points = np.zeros((17, 3))
        for index, xy in {0: (100, 50), 5: (70, 90), 6: (130, 90), 7: (135, 100), 9: (115, 65)}.items():
            points[index] = [*xy, .95]
        return {"box": [50, 20, 160, 220], "points": points}

    def test_drinking_requires_bottle_at_mouth_and_a_visible_raised_hand(self):
        bottle = Detection("bottle", "bottle", .8, (95, 48, 120, 77), "yolo")
        found = LightweightDetector._drinking_candidates([bottle], [self.pose()])
        self.assertEqual([item.incident_type for item in found], ["possible_drinking"])
        self.assertNotIn("alcohol", found[0].label.lower())
        for change in ("lower_bottle", "lower_hand", "hidden_face", "uncertain_hand"):
            pose = self.pose()
            candidate = bottle
            if change == "lower_bottle":
                candidate = Detection("bottle", "bottle", .8, (90, 140, 110, 190), "yolo")
            elif change == "lower_hand":
                pose["points"][9, 1] = 130
            elif change == "hidden_face":
                pose["points"][0, 2] = .1
            else:
                pose["points"][9, 2] = .1
            with self.subTest(change=change):
                self.assertEqual(LightweightDetector._drinking_candidates([candidate], [pose]), [])


@override_settings(DETECTION_CONFIRMATION_FRAMES=2, DETECTION_CONFIRMATION_MAX_GAP_SECONDS=15)
class ConfirmationTests(TestCase):
    def setUp(self):
        self.frame = np.zeros((240, 320, 3), dtype=np.uint8)
        self.smoke = Detection("possible_smoke", "smoke", .8, (20, 20, 100, 120), "trained_smoke_fire")

    def scan(self, items, source="Lobby", scope="live", frame=None):
        return confirm_detections(self.frame if frame is None else frame, items, source, scope=scope)

    def test_repeated_smoke_is_required_and_empty_scans_reset_evidence(self):
        self.assertEqual(self.scan([self.smoke]), [])
        self.assertEqual(self.scan([self.smoke]), [self.smoke])
        self.scan([])
        self.assertEqual(self.scan([self.smoke]), [])

    def test_sources_video_jobs_gaps_and_regions_do_not_mix(self):
        self.scan([self.smoke])
        self.assertEqual(self.scan([self.smoke], source="Corridor"), [])
        self.assertEqual(self.scan([self.smoke], scope="video-1"), [])
        DetectionConfirmation.objects.update(last_seen_at=timezone.now() - timedelta(seconds=16))
        self.assertEqual(self.scan([self.smoke]), [])
        moved = Detection("possible_smoke", "smoke", .8, (200, 130, 310, 230), "trained_smoke_fire")
        self.assertEqual(self.scan([moved]), [])

    def test_resolution_changes_are_normalized_and_bottles_remain_immediate(self):
        self.scan([self.smoke])
        scaled = Detection("possible_smoke", "smoke", .8, (40, 40, 200, 240), "trained_smoke_fire")
        self.assertEqual(self.scan([scaled], frame=np.zeros((480, 640, 3))), [scaled])
        bottle = Detection("bottle", "bottle", .6, (10, 10, 50, 100), "yolo")
        self.assertEqual(self.scan([bottle]), [bottle])

    def test_drinking_gestures_also_require_repeated_scans(self):
        gesture = Detection("possible_drinking", "Possible drinking gesture", .7, (10, 10, 100, 220), "pose_bottle_proximity")
        self.assertEqual(self.scan([gesture]), [])
        self.assertEqual(self.scan([gesture]), [gesture])

    def test_incidents_preserve_bottle_and_gesture_evidence_without_confirming_alcohol(self):
        bottle = Detection("bottle", "bottle", .8, (80, 40, 120, 80), "yolo")
        gesture = Detection("possible_drinking", "Possible drinking gesture", .7, (10, 10, 130, 220), "pose_bottle_proximity")
        with TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            first = create_detection_incidents(self.frame, [bottle, gesture], "Lobby")
            self.assertEqual([item.incident_type for item in first], ["bottle"])
            self.assertIn("of the camera view", first[0].details)
            self.assertIn("1 bottle", first[0].details)
            second = create_detection_incidents(self.frame, [bottle, gesture], "Lobby")
            self.assertEqual([item.incident_type for item in second], ["possible_drinking"])
            self.assertEqual(second[0].status, "new")
            self.assertTrue(second[0].evidence.image)
            self.assertIn("contents cannot be determined", second[0].details)


class ModelInstallationTests(SimpleTestCase):
    def test_verified_download_is_repeatable_and_corrupt_existing_files_are_preserved(self):
        payload = b"test checkpoint"
        assets = ({"name": "test.pt", "url": "https://example.com/test.pt", "sha256": hashlib.sha256(payload).hexdigest()},)
        with TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)):
            with patch("monitoring.management.commands.install_detection_models.MODEL_ASSETS", assets), patch("monitoring.management.commands.install_detection_models.urlopen", return_value=BytesIO(payload)) as download:
                call_command("install_detection_models", stdout=StringIO())
                call_command("install_detection_models", check=True, stdout=StringIO())
                download.assert_called_once()
                target = Path(directory) / "models" / "test.pt"
                target.write_bytes(b"custom checkpoint")
                with self.assertRaises(CommandError):
                    call_command("install_detection_models", stdout=StringIO())
                self.assertEqual(target.read_bytes(), b"custom checkpoint")

    def test_invalid_download_is_not_installed(self):
        assets = ({"name": "test.pt", "url": "https://example.com/test.pt", "sha256": "0" * 64},)
        with TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)):
            with patch("monitoring.management.commands.install_detection_models.MODEL_ASSETS", assets), patch("monitoring.management.commands.install_detection_models.urlopen", return_value=BytesIO(b"bad download")):
                with self.assertRaises(CommandError):
                    call_command("install_detection_models", stdout=StringIO())
            self.assertEqual(list((Path(directory) / "models").iterdir()), [])
