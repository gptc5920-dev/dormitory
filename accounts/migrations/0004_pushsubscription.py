from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_user_desktop_alerts"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(name="PushSubscription", fields=[
        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
        ("endpoint_hash", models.CharField(max_length=64, unique=True)),
        ("endpoint", models.TextField()),
        ("p256dh", models.CharField(max_length=128)),
        ("auth", models.CharField(max_length=128)),
        ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="push_subscriptions", to=settings.AUTH_USER_MODEL)),
    ])]
