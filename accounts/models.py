from django.contrib.auth.models import AbstractUser
from django.db import models


class ReferenceSequence(models.Model):
    key = models.CharField(max_length=80, unique=True)
    value = models.PositiveBigIntegerField(default=0)


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", "Administrator"
        MANAGER = "manager", "Manager"

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MANAGER)
    desktop_alerts = models.BooleanField(default=True)

    @property
    def is_dormitory_manager(self):
        return self.is_superuser or self.role in {self.Role.ADMIN, self.Role.MANAGER}


class PushSubscription(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint_hash = models.CharField(max_length=64, unique=True)
    endpoint = models.TextField()
    p256dh = models.CharField(max_length=128)
    auth = models.CharField(max_length=128)
