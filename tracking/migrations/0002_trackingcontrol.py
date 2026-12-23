from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tracking", "0001_initial")]
    operations = [migrations.CreateModel(
        name="TrackingControl",
        fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("session", models.CharField(max_length=255, unique=True)),
            ("active", models.BooleanField(default=False)),
            ("started_at", models.DateTimeField(null=True)),
            ("stopped_at", models.DateTimeField(null=True)),
        ],
    )]
