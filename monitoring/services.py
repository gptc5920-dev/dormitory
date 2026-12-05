from pathlib import Path
from hashlib import sha256
import json

import cv2
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .detector import detector
from .incident_descriptions import detection_description
from .models import DetectionConfirmation, DetectionCooldown, Incident, IncidentEvidence, VideoJob
from accounts.push import enqueue_incident_push


@transaction.atomic
def cooldown_allows(key):
    now = timezone.now()
    cooldown, created = DetectionCooldown.objects.select_for_update().get_or_create(
        key=key, defaults={"last_triggered_at": now}
    )
    if created:
        return True
    elapsed = (now - cooldown.last_triggered_at).total_seconds()
    if elapsed < settings.DETECTION_COOLDOWN_SECONDS:
        return False
    cooldown.last_triggered_at = now
    cooldown.save(update_fields=["last_triggered_at"])
    return True


@transaction.atomic
def confirm_detections(frame, detections, source_name, room=None, source=None, scope="live"):
    """Persist consecutive evidence across workers, isolated by source and video."""
    confirmed = [item for item in detections if item.incident_type not in {"possible_smoke", "possible_drinking"}]
    height, width = frame.shape[:2]
    now = timezone.now()
    for kind in ("possible_smoke", "possible_drinking"):
        identity = [scope, "source" if source else "name", source.pk if source else source_name, room.pk if room else None, kind]
        key = sha256(json.dumps(identity).encode()).hexdigest()
        candidates = [item for item in detections if item.incident_type == kind]
        if not candidates:
            DetectionConfirmation.objects.filter(key=key).delete()
            continue
        normalized = [(item, [item.box[0] / width, item.box[1] / height, item.box[2] / width, item.box[3] / height]) for item in candidates]
        candidate, box = max(normalized, key=lambda pair: pair[0].confidence)
        state, created = DetectionConfirmation.objects.select_for_update().get_or_create(
            key=key, defaults={"last_seen_at": now, "hits": 0, "box": box},
        )
        gap = (now - state.last_seen_at).total_seconds()
        matching = [pair for pair in normalized if detector._intersection_over_union(pair[1], state.box) >= 0.1]
        if not created and 0 <= gap <= settings.DETECTION_CONFIRMATION_MAX_GAP_SECONDS and matching:
            candidate, box = max(matching, key=lambda pair: pair[0].confidence)
            state.hits = min(state.hits + 1, settings.DETECTION_CONFIRMATION_FRAMES)
        else:
            state.hits = 1
        state.last_seen_at, state.box = now, box
        state.save(update_fields=["hits", "last_seen_at", "box"])
        if state.hits >= settings.DETECTION_CONFIRMATION_FRAMES:
            confirmed.append(candidate)
    return confirmed


@transaction.atomic
def create_detection_incidents(frame, detections, source_name, room=None, source=None, cooldown_scope="live"):
    confirmed = confirm_detections(frame, detections, source_name, room, source, cooldown_scope)
    accepted = []
    for detection in confirmed:
        room_key = room.pk if room else "none"
        source_key = source.pk if source else source_name
        key = f"{cooldown_scope}:{source_key}:{room_key}:{detection.incident_type}"
        if cooldown_allows(key):
            accepted.append(detection)
    if not accepted:
        return []

    created = []
    annotated = detector.annotate(frame, detections)
    ok, encoded = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 88])
    for detection in accepted:
        incident = Incident.objects.create(
            incident_type=detection.incident_type,
            confidence=detection.confidence,
            details=detection_description(detection.incident_type, detection, detections, frame.shape),
            detected_labels=[detection.as_dict()],
            source=source,
            source_name=source_name,
            room=room,
        )
        if ok:
            IncidentEvidence.objects.create(incident=incident, image=encoded.tobytes())
            incident.has_database_evidence = True
        created.append(incident)
        if incident.incident_type not in {Incident.Type.PERSON, Incident.Type.MANUAL, Incident.Type.OTHER}:
            enqueue_incident_push(incident.pk)
    return created


def process_video_job(job):
    job.status = VideoJob.Status.PROCESSING
    job.error = ""
    job.save(update_fields=["status", "error"])
    capture = None
    frame_index = 0
    sampled = 0
    incident_count = 0
    try:
        capture = cv2.VideoCapture(str(Path(job.video.path)))
        if not capture.isOpened():
            raise ValueError("OpenCV could not open this video. Use a common MP4, AVI, or MOV codec.")
        while sampled < settings.VIDEO_MAX_SAMPLED_FRAMES:
            success, frame = capture.read()
            if not success:
                break
            frame_index += 1
            # Include the first frame so clips shorter than the interval are analyzed.
            if (frame_index - 1) % settings.VIDEO_SAMPLE_EVERY_FRAMES:
                continue
            sampled += 1
            detections = detector.detect(frame)
            incidents = create_detection_incidents(
                frame, detections, job.source_name, room=job.room, cooldown_scope=f"video-{job.pk}"
            )
            incident_count += len(incidents)
        if sampled == 0:
            raise ValueError("OpenCV could not decode any frames from this video.")
        job.status = VideoJob.Status.COMPLETED
    except Exception as exc:
        job.status = VideoJob.Status.FAILED
        job.error = str(exc)
    finally:
        if capture is not None:
            capture.release()
        job.frames_processed = sampled
        job.incidents_created = incident_count
        job.completed_at = timezone.now()
        job.save(update_fields=["status", "error", "frames_processed", "incidents_created", "completed_at"])
    return job
