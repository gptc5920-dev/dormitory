from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_referencesequence")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="desktop_alerts",
            field=models.BooleanField(default=True),
        ),
    ]
