from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, MaxValueValidator, URLValidator
from django.db import models


def validate_player_url(value):
    URLValidator(schemes=["http", "https"])(value)
    parsed = urlsplit(value)
    if parsed.username is not None or parsed.query or parsed.fragment or "\\" in value:
        raise ValidationError("Use a player URL without credentials, query parameters or a fragment.")


class CameraFeed(models.Model):
    code = models.SlugField(unique=True, max_length=50)
    name = models.CharField(max_length=150)
    player_url = models.URLField(max_length=500, validators=[validate_player_url])
    enabled = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]


class Camera(models.Model):
    # Retained for existing databases; the management UI uses CameraFeed.
    name = models.CharField(max_length=150)

    ip_address = models.GenericIPAddressField()

    rtsp_port = models.PositiveIntegerField(
        default=554,
        validators=[
            MinValueValidator(1),
            MaxValueValidator(65535),
        ],
    )

    stream_path = models.CharField(
        max_length=500,
        default="/cam/realmonitor?channel=1&subtype=0",
    )

    username = models.CharField(
        max_length=100,
        blank=True,
    )

    password_encrypted = models.TextField(
        blank=True,
        default="",
        editable=False,
    )

    location = models.CharField(
        max_length=255,
        blank=True,
    )

    description = models.TextField(blank=True)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name
