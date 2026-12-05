from datetime import datetime, time, timedelta
import base64
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from rest_framework import decorators, status, viewsets
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsDormitoryManager
from tenants.models import Room, Tenant
from tenants.face_recognition import FaceModelUnavailable, identify_faces
from violations.models import DormitoryRule, Violation, Warning
from .detector import detector
from .ip_camera import CameraFrameUnavailable, camera_frames
from .models import CameraSource, Incident, IncidentEvidence, SharedCameraFrame, VideoJob
from .serializers import (
    AssignIncidentSerializer,
    CameraSourceSerializer,
    DetectFrameSerializer,
    IncidentFilterSerializer,
    IncidentSerializer,
    ReportFilterSerializer,
    ReviewIncidentSerializer,
    VideoJobSerializer,
)
from .services import create_detection_incidents, process_video_job


def date_range_bounds(date_from, date_to):
    current_timezone = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(date_from, time.min), current_timezone)
    end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), current_timezone)
    return start, end


class CameraSourceViewSet(viewsets.ModelViewSet):
    queryset = CameraSource.objects.select_related("room").all()
    serializer_class = CameraSourceSerializer
    permission_classes = [IsDormitoryManager]

    def perform_update(self, serializer):
        source = serializer.instance
        old_url = source.stream_url
        old_enabled = source.is_enabled
        serializer.save()
        if source.stream_url != old_url or source.is_enabled != old_enabled:
            camera_frames.remove(source.pk)

    def perform_destroy(self, instance):
        camera_frames.remove(instance.pk)
        super().perform_destroy(instance)

    @decorators.action(detail=True, methods=["get", "post"], url_path="shared-frame", parser_classes=[MultiPartParser, FormParser, JSONParser])
    def shared_frame(self, request, pk=None):
        source = self.get_object()
        if not source.is_enabled or source.source_type != CameraSource.SourceType.WEBCAM:
            return Response({"detail": "This source is not an enabled browser camera."}, status=400)
        headers = {"Cache-Control": "no-store"}
        if request.method == "GET":
            cutoff = timezone.now() - timedelta(seconds=12)
            frame = SharedCameraFrame.objects.filter(source=source).first()
            if frame is not None and frame.updated_at < cutoff:
                SharedCameraFrame.objects.filter(pk=frame.pk, updated_at__lt=cutoff).delete()
                frame = None
            if frame is None:
                return Response({"image": None}, headers=headers)
            return Response({"image": "data:image/jpeg;base64," + base64.b64encode(bytes(frame.image)).decode("ascii")}, headers=headers)
        upload = request.FILES.get("frame")
        if not upload or upload.size > 512 * 1024:
            return Response({"detail": "A JPEG frame of at most 512 KB is required."}, status=400)
        raw = upload.read()
        if not raw.startswith(b"\xff\xd8\xff"):
            return Response({"detail": "A JPEG frame is required."}, status=400)
        try:
            with Image.open(BytesIO(raw)) as image:
                if image.format != "JPEG" or image.width > 1920 or image.height > 1080:
                    raise ValueError
                image.verify()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return Response({"detail": "Invalid or oversized frame."}, status=400)
        SharedCameraFrame.objects.update_or_create(source=source, defaults={"image": raw})
        return Response(status=status.HTTP_204_NO_CONTENT, headers=headers)

    @decorators.action(detail=True, methods=["post"])
    def snapshot(self, request, pk=None):
        source = self.get_object()
        if not source.is_enabled or source.source_type != "ip_camera" or not source.stream_url:
            return Response({"detail": "Configure and enable this IP camera first."}, status=400)
        try:
            preview_width = int(request.data.get("preview_width", 1280))
        except (TypeError, ValueError):
            preview_width = 0
        if not 320 <= preview_width <= 1280 or isinstance(request.data.get("preview_width"), bool):
            return Response({"preview_width": ["Choose a width from 320 to 1280 pixels."]}, status=400)
        # Validate legacy records too; never pass file paths or arbitrary protocols to OpenCV.
        self.get_serializer().validate_stream_url(source.stream_url)
        try:
            frame = camera_frames.get_frame(source)
        except (CameraFrameUnavailable, cv2.error):
            return Response({"detail": "Cannot reach the CCTV stream. Check its RTSP URL, camera credentials, and the server's network connection."}, status=502)
        # Bound preview size and transfer cost.
        height, width = frame.shape[:2]
        if width > preview_width:
            frame = cv2.resize(frame, (preview_width, max(1, round(height * preview_width / width))))
        detect_requested = request.data.get("detect") is True
        detections = detector.detect(frame) if detect_requested else []
        faces = []
        face_error = None
        if detect_requested:
            try:
                faces = identify_faces(frame)
            except (FaceModelUnavailable, cv2.error) as exc:
                face_error = str(exc)
        incidents = create_detection_incidents(frame, detections, source.name, room=source.room, source=source) if detect_requested else []
        preview = detector.annotate(frame, detections) if detections else frame
        ok, encoded = cv2.imencode(".jpg", preview, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if not ok:
            return Response({"detail": "Unable to encode the camera frame."}, status=502)
        return Response({
            "image": "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii"),
            "detections": [item.as_dict() for item in detections],
            "faces": faces,
            "face_recognition_error": face_error,
            "incidents_created": IncidentSerializer(incidents, many=True, context={"request": request}).data,
            "model": detector.status() if detect_requested else None,
        }, headers={"Cache-Control": "no-store"})


class IncidentViewSet(viewsets.ModelViewSet):
    serializer_class = IncidentSerializer
    permission_classes = [IsDormitoryManager]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @decorators.action(detail=True, methods=["get"], url_path="evidence")
    def evidence(self, request, pk=None):
        incident = self.get_object()
        saved = IncidentEvidence.objects.filter(incident=incident).first()
        if saved is not None:
            response = HttpResponse(bytes(saved.image), content_type=saved.content_type)
        elif incident.snapshot:
            try:
                response = FileResponse(incident.snapshot.open("rb"))
            except (FileNotFoundError, OSError):
                return Response({"detail": "The original evidence file is missing from server storage."}, status=404)
        else:
            return Response({"detail": "No evidence image is stored for this incident."}, status=404)
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @decorators.action(detail=False, methods=["get"], url_path="alerts")
    def alerts(self, request):
        # A cursor avoids relying on device clocks and lets clients catch up in batches.
        cursor = request.query_params.get("after")
        anomalies = Incident.objects.exclude(incident_type__in=[Incident.Type.MANUAL, Incident.Type.OTHER, Incident.Type.PERSON])
        if cursor is None:
            latest = anomalies.order_by("-pk").values_list("pk", flat=True).first() or 0
            return Response({"cursor": latest, "results": []}, headers={"Cache-Control": "no-store"})
        if not cursor.isascii() or not cursor.isdigit() or len(cursor) > 18:
            return Response({"detail": "Invalid alert cursor."}, status=400)
        incidents = list(anomalies.filter(pk__gt=int(cursor)).select_related("source", "room", "assigned_tenant", "verified_by").annotate(
            has_database_evidence=Exists(IncidentEvidence.objects.filter(incident_id=OuterRef("pk")))
        ).order_by("pk")[:100])
        return Response({"cursor": incidents[-1].pk if incidents else int(cursor),
                         "results": IncidentSerializer(incidents, many=True, context={"request": request}).data},
                        headers={"Cache-Control": "no-store"})

    def get_queryset(self):
        queryset = Incident.objects.select_related("source", "room", "verified_by", "assigned_tenant").annotate(
            has_database_evidence=Exists(IncidentEvidence.objects.filter(incident_id=OuterRef("pk")))
        )
        filters = IncidentFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        values = filters.validated_data
        status_value = values.get("status")
        incident_type = values.get("type")
        room = values.get("room")
        date_from = values.get("date_from")
        date_to = values.get("date_to")
        if status_value:
            queryset = queryset.filter(status=status_value)
        if incident_type:
            queryset = queryset.filter(incident_type=incident_type)
        if room:
            queryset = queryset.filter(room_id=room)
        if date_from:
            start, _ = date_range_bounds(date_from, date_from)
            queryset = queryset.filter(occurred_at__gte=start)
        if date_to:
            _, end = date_range_bounds(date_to, date_to)
            queryset = queryset.filter(occurred_at__lt=end)
        return queryset

    @decorators.action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        incident = self.get_object()
        serializer = ReviewIncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if incident.status not in {Incident.Status.NEW, Incident.Status.REVIEWED}:
            return Response({"detail": "Only new or reviewed incidents can be marked reviewed."}, status=status.HTTP_409_CONFLICT)
        incident.status = Incident.Status.REVIEWED
        incident.review_notes = serializer.validated_data.get("notes", incident.review_notes)
        incident.save(update_fields=["status", "review_notes"])
        return Response(self.get_serializer(incident).data)

    @decorators.action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        incident = self.get_object()
        serializer = ReviewIncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if incident.status not in {Incident.Status.NEW, Incident.Status.REVIEWED}:
            return Response({"detail": "Only new or reviewed incidents can be verified."}, status=status.HTTP_409_CONFLICT)
        incident.status = Incident.Status.VERIFIED
        incident.verified_by = request.user
        incident.verified_at = timezone.now()
        incident.review_notes = serializer.validated_data.get("notes", incident.review_notes)
        incident.save(update_fields=["status", "verified_by", "verified_at", "review_notes"])
        return Response(self.get_serializer(incident).data)

    @decorators.action(detail=True, methods=["post"])
    def dismiss(self, request, pk=None):
        incident = self.get_object()
        serializer = ReviewIncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if incident.status == Incident.Status.ASSIGNED:
            return Response({"detail": "An assigned incident cannot be dismissed."}, status=status.HTTP_409_CONFLICT)
        incident.status = Incident.Status.DISMISSED
        incident.review_notes = serializer.validated_data.get("notes", incident.review_notes)
        incident.save(update_fields=["status", "review_notes"])
        return Response(self.get_serializer(incident).data)

    @decorators.action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        incident = self.get_object()
        serializer = AssignIncidentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if incident.status != Incident.Status.VERIFIED:
            return Response({"detail": "A manager must verify the incident before tenant assignment."}, status=status.HTTP_409_CONFLICT)
        tenant = serializer.validated_data["tenant"]
        incident.assigned_tenant = tenant
        incident.status = Incident.Status.ASSIGNED
        incident.review_notes = serializer.validated_data.get("notes", incident.review_notes)
        incident.save(update_fields=["assigned_tenant", "status", "review_notes"])
        return Response(self.get_serializer(incident).data)


class DetectorStatusView(APIView):
    permission_classes = [IsDormitoryManager]

    def get(self, request):
        return Response(detector.status())


class DetectFrameView(APIView):
    permission_classes = [IsDormitoryManager]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        serializer = DetectFrameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        upload = serializer.validated_data["frame"]
        data = np.frombuffer(upload.read(), dtype=np.uint8)
        frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if frame is None:
            return Response({"frame": ["The uploaded frame is not a readable image."]}, status=status.HTTP_400_BAD_REQUEST)

        source = serializer.validated_data.get("source")
        room = serializer.validated_data.get("room") or (source.room if source else None)
        source_name = source.name if source else serializer.validated_data["source_name"]
        detections = detector.detect(frame)
        try:
            faces = identify_faces(frame)
            face_error = None
        except (FaceModelUnavailable, cv2.error) as exc:
            faces = []
            face_error = str(exc)
        incidents = create_detection_incidents(frame, detections, source_name, room=room, source=source)
        return Response({
            "frame": {"width": int(frame.shape[1]), "height": int(frame.shape[0])},
            "detections": [item.as_dict() for item in detections],
            "faces": faces,
            "face_recognition_error": face_error,
            "incidents_created": IncidentSerializer(incidents, many=True, context={"request": request}).data,
            "cooldown_seconds": settings.DETECTION_COOLDOWN_SECONDS,
            "model": detector.status(),
        }, headers={"Cache-Control": "no-store"})


class VideoJobViewSet(viewsets.ModelViewSet):
    queryset = VideoJob.objects.select_related("room", "created_by")
    serializer_class = VideoJobSerializer
    permission_classes = [IsDormitoryManager]
    parser_classes = [MultiPartParser, FormParser]
    http_method_names = ["get", "post", "delete", "head", "options"]

    def perform_create(self, serializer):
        job = serializer.save(created_by=self.request.user)
        process_video_job(job)


class DashboardSummaryView(APIView):
    permission_classes = [IsDormitoryManager]

    def get(self, request):
        today = timezone.localdate()
        active_tenants = Tenant.objects.filter(is_active=True).count()
        active_rooms = Room.objects.filter(is_active=True)
        room_totals = active_rooms.aggregate(active_rooms=Count("id"), total_beds=Sum("capacity"))
        occupied_beds = Tenant.objects.filter(is_active=True, room__is_active=True).count()
        today_start, today_end = date_range_bounds(today, today)
        incident_counts = Incident.objects.aggregate(
            pending=Count("id", filter=Q(status__in=[Incident.Status.NEW, Incident.Status.REVIEWED])),
            verified=Count("id", filter=Q(status=Incident.Status.VERIFIED)),
            today=Count("id", filter=Q(occurred_at__gte=today_start, occurred_at__lt=today_end)),
        )
        recent = Incident.objects.select_related("room", "assigned_tenant", "verified_by", "source").annotate(
            has_database_evidence=Exists(IncidentEvidence.objects.filter(incident_id=OuterRef("pk")))
        )[:8]
        total_beds = room_totals["total_beds"] or 0
        return Response({
            "active_tenants": active_tenants,
            "active_rooms": room_totals["active_rooms"],
            "total_beds": total_beds,
            "available_beds": max(0, total_beds - occupied_beds),
            "pending_incidents": incident_counts["pending"],
            "verified_incidents": incident_counts["verified"],
            "incidents_today": incident_counts["today"],
            "warnings_total": Warning.objects.count(),
            "violations_total": Violation.objects.count(),
            "recent_incidents": IncidentSerializer(recent, many=True, context={"request": request}).data,
        })


class ReportSummaryView(APIView):
    permission_classes = [IsDormitoryManager]

    def get(self, request):
        serializer = ReportFilterSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        date_to = serializer.validated_data["date_to"]
        date_from = serializer.validated_data["date_from"]
        start, end = date_range_bounds(date_from, date_to)

        incidents = Incident.objects.filter(occurred_at__gte=start, occurred_at__lt=end)
        warnings = Warning.objects.filter(issued_at__gte=start, issued_at__lt=end)
        violations = Violation.objects.filter(recorded_at__gte=start, recorded_at__lt=end)
        group = lambda queryset, field: list(queryset.values(field).annotate(count=Count("id")).order_by(field))
        return Response({
            "date_from": date_from,
            "date_to": date_to,
            "totals": {"incidents": incidents.count(), "warnings": warnings.count(), "violations": violations.count()},
            "incidents_by_type": group(incidents, "incident_type"),
            "incidents_by_status": group(incidents, "status"),
            "warnings_by_rule": list(warnings.values("rule__code", "rule__title").annotate(count=Count("id")).order_by("rule__code")),
            "violations_by_rule": list(violations.values("rule__code", "rule__title").annotate(count=Count("id")).order_by("rule__code")),
        })
