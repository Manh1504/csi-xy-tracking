from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import CameraFeed


class FeedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("admin")
        cls.viewer = get_user_model().objects.create_user("viewer")

    def test_permissions(self):
        url = reverse("camera_web:list")
        self.assertRedirects(self.client.get(url), f"/cameras/login/?next={url}")
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_feed_lifecycle_requires_csrf_and_updates_live(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        add = reverse("camera_web:add")
        index = reverse("camera_web:list")
        client.get(add)
        csrf = {"HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}
        form = {"code": "cam1", "name": "Tracking", "player_url": "https://camera.example/usb01/", "enabled": "on"}
        self.assertEqual(client.post(add, form).status_code, 403)
        for url in ("rtsp://camera.example/usb01/", "http://user:password@camera.example/", "https://camera.example/?token=test"):
            self.assertEqual(client.post(add, {**form, "player_url": url}, **csrf).status_code, 200)
            self.assertFalse(CameraFeed.objects.exists())
        self.assertRedirects(client.post(add, form, **csrf), index)
        self.assertContains(client.get(index), "https://camera.example/usb01/")
        self.assertContains(client.get("/?mode=live"), 'data-player-url="https://camera.example/usb01/"')
        pk = CameraFeed.objects.get().pk
        edit = reverse("camera_web:edit", args=[pk])
        self.assertRedirects(client.post(edit, {**form, "enabled": ""}, **csrf), index)
        self.assertContains(client.get("/?mode=live"), 'data-player-url=""')
        delete = reverse("camera_web:delete", args=[pk])
        self.assertEqual(client.get(delete).status_code, 405)
        self.assertRedirects(client.post(delete, **csrf), index)
        self.assertFalse(CameraFeed.objects.exists())
