from django.db import models
from django.utils import timezone


class CsiPacket(models.Model):
    session = models.CharField(max_length=255)
    received_at = models.DateTimeField()
    peer = models.CharField(max_length=255)
    node_id = models.IntegerField(null=True, blank=True)
    payload = models.BinaryField()
    accepted = models.BooleanField()

    class Meta:
        indexes = [
            models.Index(fields=["session", "received_at"], name="csi_session_received_idx"),
            models.Index(fields=["session", "id"], name="csi_session_id_idx"),
            models.Index(fields=["session", "node_id", "id"], name="csi_session_node_id_idx"),
        ]


class Position(models.Model):
    session = models.CharField(max_length=255)
    source = models.CharField(max_length=255)
    event_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    x_m = models.FloatField(null=True, blank=True)
    y_m = models.FloatField(null=True, blank=True)
    valid = models.BooleanField()
    detail = models.CharField(max_length=512, default="", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "source", "event_at"], name="position_session_source_event_uniq"
            )
        ]
        indexes = [
            models.Index(fields=["session", "event_at"], name="position_session_event_idx"),
            models.Index(fields=["session", "id"], name="position_session_id_idx"),
        ]


class WorkerState(models.Model):
    session = models.CharField(max_length=255, unique=True)
    status = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)
    detail = models.JSONField(default=dict)


class TrackingControl(models.Model):
    session = models.CharField(max_length=255, unique=True)
    active = models.BooleanField(default=False)
    started_at = models.DateTimeField(null=True)
    stopped_at = models.DateTimeField(null=True)
