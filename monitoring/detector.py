from dataclasses import dataclass
from pathlib import Path
from threading import RLock

import cv2
import numpy as np
from django.conf import settings


@dataclass
class Detection:
    incident_type: str
    label: str
    confidence: float
    box: tuple[int, int, int, int]
    method: str

    def as_dict(self):
        return {
            "incident_type": self.incident_type,
            "label": self.label,
            "confidence": round(float(self.confidence), 3),
            "box": list(self.box),
            "method": self.method,
        }


class ModelBackend:
    """Load locally installed models, retrying when a checkpoint changes."""

    def __init__(self, path, task="detect"):
        self.path = Path(path) if path else None
        self.task, self.model, self.error, self.signature = task, None, "", None

    def load(self):
        try:
            stat = self.path.stat() if self.path else None
            signature = (stat.st_mtime_ns, stat.st_size) if stat else (None, None)
        except OSError:
            signature = (None, None)
        if signature == self.signature:
            return
        self.signature, self.model, self.error = signature, None, ""
        if signature == (None, None):
            self.error = "Model file is not installed."
            return
        try:
            from ultralytics import YOLO
            self.model = YOLO(str(self.path), task=self.task)
        except Exception as exc:
            self.error = f"Unable to load model: {exc}"

    @property
    def labels(self):
        if self.model is None:
            return set()
        names = self.model.names
        return {str(name).strip().lower() for name in (names.values() if isinstance(names, dict) else names)}

    def predict(self, frame, **options):
        self.load()
        if self.model is None:
            return []
        try:
            results = self.model.predict(frame, verbose=False, **options)
            self.error = ""
            return results
        except Exception as exc:
            self.error = f"Model inference failed: {exc}"
            return []


class LightweightDetector:
    """Independent object, smoke/fire, and pose models; no gray-color smoke guess."""

    LABEL_TYPES = {
        "person": "person",
        "bottle": "bottle",
        "smoke": "possible_smoke",
        "fire": "possible_fire",
        "flame": "possible_fire",
    }

    def __init__(self):
        self.objects = ModelBackend(settings.YOLO_MODEL_PATH)
        self.hazards = ModelBackend(settings.SMOKE_MODEL_PATH)
        self.pose = ModelBackend(settings.YOLO_POSE_MODEL_PATH, task="pose")
        # Ultralytics predictors reuse mutable buffers between calls.
        self.lock = RLock()

    def status(self):
        with self.lock:
            for backend in (self.objects, self.hazards, self.pose):
                backend.load()
            bottle_ready = "bottle" in self.objects.labels and not self.objects.error
            smoke_ready = any("smoke" in backend.labels and not backend.error for backend in (self.objects, self.hazards))
            drinking_ready = bottle_ready and self.pose.model is not None and not self.pose.error
            active = any(backend.model is not None and not backend.error for backend in (self.objects, self.hazards))
            return {
                "weights_available": self.objects.model is not None,
                "model_loaded": self.objects.model is not None,
                "load_error": self.objects.error,
                "mode": "Trained object and smoke/fire detection" if smoke_ready else "Object detection and manual incidents" if active else "Manual incidents only",
                "notice": "Smoke alerts use a trained model and repeated scans. Bottle and drinking-gesture detections do not establish alcohol use; manager verification is required.",
                "stock_model_support": sorted(self.objects.labels & {"person", "bottle"}),
                "custom_weight_support": sorted((self.objects.labels | self.hazards.labels) & {"smoke", "fire", "flame"}),
                "capabilities": {
                    "bottle": {"ready": bottle_ready, "detail": "Detects visible bottles; contents are unknown." if bottle_ready else self.objects.error or "The object model has no bottle class."},
                    "smoke": {"ready": smoke_ready, "detail": f"Trained smoke model; requires {settings.DETECTION_CONFIRMATION_FRAMES} consecutive matching scans." if smoke_ready else self.hazards.error or "No trained smoke class is available."},
                    "possible_drinking": {"ready": drinking_ready, "detail": "Bottle near the mouth with a raised hand; repeated scans required. Alcohol must be confirmed by staff." if drinking_ready else self.pose.error or "Bottle detection is required."},
                },
                "model_errors": {name: backend.error for name, backend in (("objects", self.objects), ("smoke_fire", self.hazards), ("pose", self.pose)) if backend.error},
            }

    def detect(self, frame):
        with self.lock:
            thresholds = {"bottle": settings.YOLO_BOTTLE_CONFIDENCE, "person": settings.YOLO_CONFIDENCE,
                          "possible_smoke": settings.SMOKE_CONFIDENCE, "possible_fire": settings.FIRE_CONFIDENCE}
            detections = self._boxes(self.objects.predict(frame, conf=min(thresholds.values()), imgsz=settings.YOLO_IMAGE_SIZE), thresholds, "yolo")
            detections.extend(self._boxes(self.hazards.predict(frame, conf=min(settings.SMOKE_CONFIDENCE, settings.FIRE_CONFIDENCE), imgsz=640),
                                         {"possible_smoke": settings.SMOKE_CONFIDENCE, "possible_fire": settings.FIRE_CONFIDENCE}, "trained_smoke_fire"))
            bottles = [item for item in detections if item.incident_type == "bottle"]
            if bottles:
                poses = []
                for result in self.pose.predict(frame, conf=settings.YOLO_CONFIDENCE, imgsz=640):
                    if result.keypoints is not None:
                        poses.extend({"box": box, "points": points} for box, points in zip(result.boxes.xyxy.tolist(), result.keypoints.data.tolist()))
                detections.extend(self._drinking_candidates(bottles, poses))
            if settings.ENABLE_FIRE_VISUAL_CUES:
                detections.extend(self._detect_visual_cues(frame))
            return self._deduplicate(detections)

    @classmethod
    def _boxes(cls, results, thresholds, method):
        found = []
        for result in results:
            names = result.names
            for box in result.boxes:
                class_id = int(box.cls[0])
                label = str(names[class_id]).lower().strip()
                incident_type = cls.LABEL_TYPES.get(label)
                confidence = float(box.conf[0])
                if incident_type not in thresholds or confidence < thresholds[incident_type]:
                    continue
                x1, y1, x2, y2 = [int(value) for value in box.xyxy[0].tolist()]
                found.append(Detection(incident_type, label, confidence, (x1, y1, x2, y2), method))
        return found

    @staticmethod
    def _point_box_distance(point, box):
        return float(np.hypot(max(box[0] - point[0], 0, point[0] - box[2]), max(box[1] - point[1], 0, point[1] - box[3])))

    @classmethod
    def _drinking_candidates(cls, bottles, poses):
        found = []
        for pose in poses:
            points = np.asarray(pose["points"], dtype=float)
            if points.shape != (17, 3) or not np.isfinite(points).all() or np.any(points[[0, 5, 6], 2] < 0.5):
                continue
            span = float(np.linalg.norm(points[5, :2] - points[6, :2]))
            if span < 12:
                continue
            mouth = points[0, :2] + np.array([0, span * 0.15])
            for bottle in bottles:
                if cls._point_box_distance(mouth, bottle.box) > span * 0.25:
                    continue
                for elbow, wrist in ((7, 9), (8, 10)):
                    if min(points[elbow, 2], points[wrist, 2]) < 0.5:
                        continue
                    hand = points[wrist, :2]
                    if (hand[1] > points[elbow, 1] - span * 0.1 or np.linalg.norm(hand - mouth) > span * 0.65
                            or cls._point_box_distance(hand, bottle.box) > span * 0.35):
                        continue
                    confidence = min(bottle.confidence, points[0, 2], points[wrist, 2], points[elbow, 2])
                    found.append(Detection("possible_drinking", "Possible drinking gesture", float(confidence), tuple(int(value) for value in pose["box"]), "pose_bottle_proximity"))
                    break
        return found

    def _detect_visual_cues(self, frame):
        height, width = frame.shape[:2]
        frame_area = max(1, height * width)
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        cues = []

        fire_mask = cv2.inRange(hsv, np.array([0, 150, 190]), np.array([35, 255, 255]))
        fire_mask = cv2.morphologyEx(fire_mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        cues.extend(self._contour_cues(fire_mask, frame_area, "possible_fire", "possible fire visual cue", 0.012, 0.30))

        # Legacy fire cues are opt-in. Gray regions are never treated as smoke.
        return cues

    @staticmethod
    def _contour_cues(mask, frame_area, incident_type, label, min_ratio, base_confidence, max_ratio=0.5):
        found = []
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            area_ratio = cv2.contourArea(contour) / frame_area
            if not min_ratio <= area_ratio <= max_ratio:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            confidence = min(0.7, base_confidence + area_ratio * 2)
            found.append(Detection(incident_type, label, confidence, (x, y, x + w, y + h), "untrained_visual_cue"))
        return found

    @staticmethod
    def _intersection_over_union(first, second):
        x1 = max(first[0], second[0])
        y1 = max(first[1], second[1])
        x2 = min(first[2], second[2])
        y2 = min(first[3], second[3])
        intersection = max(0, x2 - x1) * max(0, y2 - y1)
        if not intersection:
            return 0.0
        first_area = max(0, first[2] - first[0]) * max(0, first[3] - first[1])
        second_area = max(0, second[2] - second[0]) * max(0, second[3] - second[1])
        return intersection / max(1e-12, first_area + second_area - intersection)

    @classmethod
    def _deduplicate(cls, detections, overlap_threshold=0.55):
        """Remove overlapping duplicate cues without hiding separate objects."""
        kept = []
        for detection in sorted(detections, key=lambda item: item.confidence, reverse=True):
            overlaps_existing = any(
                detection.incident_type == existing.incident_type
                and cls._intersection_over_union(detection.box, existing.box) >= overlap_threshold
                for existing in kept
            )
            if not overlaps_existing:
                kept.append(detection)
        return kept

    @staticmethod
    def annotate(frame, detections):
        annotated = frame.copy()
        colors = {"person": (61, 145, 64), "bottle": (214, 142, 34), "possible_drinking": (180, 80, 170), "possible_smoke": (120, 120, 120), "possible_fire": (35, 80, 220)}
        for detection in detections:
            x1, y1, x2, y2 = detection.box
            color = colors.get(detection.incident_type, (180, 100, 60))
            cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
            text = f"{detection.label} {detection.confidence:.2f}"
            cv2.putText(annotated, text, (x1, max(18, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
        return annotated


detector = LightweightDetector()
