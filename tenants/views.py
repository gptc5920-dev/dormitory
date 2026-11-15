import base64
import json

from django.db import transaction
from django.db.models import Count, Q
from rest_framework import decorators, response, status, viewsets
from rest_framework.parsers import FormParser, MultiPartParser

from accounts.permissions import IsDormitoryManager
from .face_recognition import FaceImageError, FaceModelUnavailable, MAX_FACE_PHOTOS, enroll_face
from .models import Room, Tenant, TenantFace
from .serializers import RoomFilterSerializer, RoomSerializer, TenantFilterSerializer, TenantSerializer


class RoomViewSet(viewsets.ModelViewSet):
    serializer_class = RoomSerializer
    permission_classes = [IsDormitoryManager]

    def get_queryset(self):
        filters = RoomFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        queryset = Room.objects.annotate(
            occupancy=Count("tenants", filter=Q(tenants__is_active=True))
        )
        if "active" in filters.validated_data:
            queryset = queryset.filter(is_active=filters.validated_data["active"])
        return queryset.order_by("floor", "number", "pk")


class TenantViewSet(viewsets.ModelViewSet):
    serializer_class = TenantSerializer
    permission_classes = [IsDormitoryManager]

    def get_queryset(self):
        queryset = Tenant.objects.select_related("room").annotate(face_photo_count=Count("faces")).order_by("last_name", "first_name", "pk")
        filters = TenantFilterSerializer(data=self.request.query_params)
        filters.is_valid(raise_exception=True)
        search = filters.validated_data.get("search", "").strip()
        room = filters.validated_data.get("room")
        active = filters.validated_data.get("active")
        if search:
            queryset = queryset.filter(
                Q(reference__icontains=search) | Q(first_name__icontains=search) |
                Q(last_name__icontains=search) | Q(email__icontains=search)
            )
        if room:
            queryset = queryset.filter(room_id=room)
        if active is not None:
            queryset = queryset.filter(is_active=active)
        return queryset

    @decorators.action(detail=False, methods=["post"], url_path="check-face", parser_classes=[MultiPartParser, FormParser])
    def check_face(self, request):
        upload, error = self._face_upload(request)
        if error:
            return error
        try:
            enroll_face(upload.read())
        except FaceImageError as exc:
            return response.Response({"photo": [str(exc)]}, status=400, headers={"Cache-Control": "no-store"})
        except FaceModelUnavailable as exc:
            return response.Response({"detail": str(exc)}, status=503, headers={"Cache-Control": "no-store"})
        return response.Response({"face_detected": True}, headers={"Cache-Control": "no-store"})

    @staticmethod
    def _face_upload(request):
        headers = {"Cache-Control": "no-store"}
        upload = request.FILES.get("photo")
        if upload is None:
            return None, response.Response({"photo": ["Choose or capture a face photo."]}, status=400, headers=headers)
        return upload, TenantViewSet._validate_face_upload(upload)

    @staticmethod
    def _validate_face_upload(upload):
        headers = {"Cache-Control": "no-store"}
        if upload.size > 8 * 1024 * 1024:
            return response.Response({"photo": ["Face photo must be 8 MB or smaller."]}, status=400, headers=headers)
        if upload.content_type not in {"image/jpeg", "image/png", "image/webp"}:
            return response.Response({"photo": ["Use a JPEG, PNG, or WebP image."]}, status=400, headers=headers)
        return None

    @decorators.action(detail=True, methods=["get", "post", "delete"], url_path="face-photo", parser_classes=[MultiPartParser, FormParser])
    def face_photo(self, request, pk=None):
        tenant = self.get_object()
        headers = {"Cache-Control": "no-store"}
        if request.method == "GET":
            photos = list(tenant.faces.only("id", "photo").order_by("pk"))
            if not photos:
                return response.Response({"detail": "No face photo is enrolled."}, status=404, headers=headers)
            images = [{"id": face.pk, "image": "data:image/jpeg;base64," + base64.b64encode(bytes(face.photo)).decode("ascii")} for face in photos]
            return response.Response({"image": images[0]["image"], "images": images, "face_photo_count": len(images)}, headers=headers)
        if request.method == "DELETE":
            with transaction.atomic():
                Tenant.objects.select_for_update().get(pk=tenant.pk)
                tenant.faces.all().delete()
            return response.Response(status=status.HTTP_204_NO_CONTENT, headers=headers)

        uploads = request.FILES.getlist("photo")
        # Omitting keep_ids preserves the original single-photo replacement API.
        try:
            keep_ids = json.loads(request.data.get("keep_ids", "[]"))
            if not isinstance(keep_ids, list) or any(type(value) is not int for value in keep_ids) or len(set(keep_ids)) != len(keep_ids):
                raise ValueError
        except (ValueError, TypeError):
            return response.Response({"photo": ["Invalid saved photo selection. Reload and try again."]}, status=400, headers=headers)
        if not 1 <= len(uploads) + len(keep_ids) <= MAX_FACE_PHOTOS:
            return response.Response({"photo": [f"Choose between 1 and {MAX_FACE_PHOTOS} face photos."]}, status=400, headers=headers)
        for upload in uploads:
            error = self._validate_face_upload(upload)
            if error:
                return error
        processed = []
        try:
            for index, upload in enumerate(uploads, start=1):
                try:
                    processed.append(enroll_face(upload.read()))
                except FaceImageError as exc:
                    raise FaceImageError(f"Photo {index}: {exc}") from exc
        except FaceImageError as exc:
            return response.Response({"photo": [str(exc)]}, status=400, headers=headers)
        except FaceModelUnavailable as exc:
            return response.Response({"detail": str(exc)}, status=503, headers=headers)
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=tenant.pk)
            if tenant.faces.filter(pk__in=keep_ids).count() != len(keep_ids):
                return response.Response({"photo": ["A saved photo is unavailable. Reload and try again."]}, status=400, headers=headers)
            tenant.faces.exclude(pk__in=keep_ids).delete()
            TenantFace.objects.bulk_create([TenantFace(tenant=tenant, photo=photo, embedding=embedding) for photo, embedding in processed])
        return response.Response({"has_face_photo": True, "face_photo_count": len(keep_ids) + len(processed)}, headers=headers)

    @decorators.action(detail=True, methods=["get"])
    def history(self, request, pk=None):
        from violations.serializers import ViolationSerializer, WarningSerializer

        tenant = self.get_object()
        return response.Response({
            "tenant": self.get_serializer(tenant).data,
            "warnings": WarningSerializer(tenant.warnings.select_related("rule", "incident", "issued_by"), many=True, context={"request": request}).data,
            "violations": ViolationSerializer(tenant.violations.select_related("rule", "incident", "recorded_by"), many=True, context={"request": request}).data,
        })
