from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0004_sharedcameraframe")]
    operations = [migrations.CreateModel(name="IncidentEvidence", fields=[
        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
        ("image", models.BinaryField()),
        ("content_type", models.CharField(default="image/jpeg", max_length=64)),
        ("incident", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="evidence", to="monitoring.incident")),
    ])]
