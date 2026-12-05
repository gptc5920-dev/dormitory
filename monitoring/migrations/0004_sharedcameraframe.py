from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0003_trained_detection_confirmation")]
    operations = [
        migrations.CreateModel(
            name="SharedCameraFrame",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("image", models.BinaryField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("source", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="shared_frame", to="monitoring.camerasource")),
            ],
        ),
    ]
