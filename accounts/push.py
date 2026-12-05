import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import logging
from urllib.parse import urlsplit

from django.conf import settings
from django.db import close_old_connections, transaction
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView
from pywebpush import WebPushException, webpush

from .models import PushSubscription, User
from .permissions import IsDormitoryManager

logger = logging.getLogger(__name__)
executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="web-push")
PUSH_HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "push.services.mozilla.com", "web.push.apple.com"}


def validate_key(value, expected_length):
    try:
        if not isinstance(value, str) or not value or len(value) > 128:
            raise ValueError
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        if len(decoded) != expected_length or (expected_length == 65 and decoded[0] != 4):
            raise ValueError
    except (ValueError, TypeError):
        raise serializers.ValidationError("Invalid subscription key.")
    return value


class SubscriptionSerializer(serializers.Serializer):
    endpoint = serializers.URLField(max_length=2048)
    keys = serializers.DictField()

    def validate_endpoint(self, value):
        url = urlsplit(value)
        host = (url.hostname or "").lower()
        if url.scheme != "https" or url.username or url.password or url.port not in (None, 443) or not (host in PUSH_HOSTS or host.endswith(".push.apple.com")):
            raise serializers.ValidationError("Unsupported push service endpoint.")
        return value

    def validate_keys(self, value):
        return {"p256dh": validate_key(value.get("p256dh"), 65), "auth": validate_key(value.get("auth"), 16)}


class PushConfigView(APIView):
    permission_classes = [IsDormitoryManager]

    def get(self, request):
        enabled = bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY and settings.VAPID_SUBJECT)
        return Response({"enabled": enabled, "public_key": settings.VAPID_PUBLIC_KEY if enabled else ""}, headers={"Cache-Control": "no-store"})


class PushSubscriptionView(APIView):
    permission_classes = [IsDormitoryManager]

    def post(self, request):
        if not (settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY and settings.VAPID_SUBJECT):
            return Response({"detail": "Push notifications are not configured on the server."}, status=503)
        serializer = SubscriptionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        endpoint = serializer.validated_data["endpoint"]
        keys = serializer.validated_data["keys"]
        PushSubscription.objects.update_or_create(endpoint_hash=sha256(endpoint.encode()).hexdigest(), defaults={"user": request.user, "endpoint": endpoint, **keys})
        return Response(status=204)

    def delete(self, request):
        endpoint = request.data.get("endpoint")
        if not isinstance(endpoint, str) or len(endpoint) > 2048:
            return Response({"detail": "Invalid endpoint."}, status=400)
        PushSubscription.objects.filter(user=request.user, endpoint_hash=sha256(endpoint.encode()).hexdigest()).delete()
        return Response(status=204)


def _send_incident(incident_id):
    try:
        close_old_connections()
        payload = json.dumps({"title": "Camera activity needs review", "body": "A new camera incident needs your review.", "url": f"/incidents?incident={incident_id}", "tag": f"incident-{incident_id}"})
        subscriptions = PushSubscription.objects.filter(user__is_active=True, user__desktop_alerts=True).filter(models_manager_filter()).iterator()
        for sub in subscriptions:
            try:
                webpush(subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, data=payload,
                        vapid_private_key=settings.VAPID_PRIVATE_KEY, vapid_claims={"sub": settings.VAPID_SUBJECT}, ttl=300, timeout=5)
            except WebPushException as exc:
                if exc.response is not None and exc.response.status_code in (404, 410):
                    PushSubscription.objects.filter(pk=sub.pk).delete()
                else:
                    logger.warning("Web push delivery failed for subscription %s", sub.pk)
            except Exception:
                logger.warning("Web push delivery failed for subscription %s", sub.pk)
    finally:
        close_old_connections()


def models_manager_filter():
    from django.db.models import Q
    return Q(user__role__in=[User.Role.ADMIN, User.Role.MANAGER]) | Q(user__is_superuser=True)


def enqueue_incident_push(incident_id):
    if settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY and settings.VAPID_SUBJECT:
        transaction.on_commit(lambda: executor.submit(_send_incident, incident_id))
