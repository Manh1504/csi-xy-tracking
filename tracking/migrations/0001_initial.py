import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []

    operations = [
        migrations.CreateModel(
            name="CsiPacket",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("session", models.CharField(max_length=255)),
                ("received_at", models.DateTimeField()),
                ("peer", models.CharField(max_length=255)),
                ("node_id", models.IntegerField(blank=True, null=True)),
                ("payload", models.BinaryField()),
                ("accepted", models.BooleanField()),
            ],
            options={
                "indexes": [
                    models.Index(fields=["session", "received_at"], name="csi_session_received_idx"),
                    models.Index(fields=["session", "id"], name="csi_session_id_idx"),
                    models.Index(fields=["session", "node_id", "id"], name="csi_session_node_id_idx"),
                ],
            },
        ),
        migrations.CreateModel(
            name="Position",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("session", models.CharField(max_length=255)),
                ("source", models.CharField(max_length=255)),
                ("event_at", models.DateTimeField()),
                ("received_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("x_m", models.FloatField(blank=True, null=True)),
                ("y_m", models.FloatField(blank=True, null=True)),
                ("valid", models.BooleanField()),
                ("detail", models.CharField(blank=True, default="", max_length=512)),
            ],
            options={
                "indexes": [
                    models.Index(fields=["session", "event_at"], name="position_session_event_idx"),
                    models.Index(fields=["session", "id"], name="position_session_id_idx"),
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("session", "source", "event_at"), name="position_session_source_event_uniq"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="WorkerState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("session", models.CharField(max_length=255, unique=True)),
                ("status", models.CharField(max_length=64)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("detail", models.JSONField(default=dict)),
            ],
        ),
    ]
