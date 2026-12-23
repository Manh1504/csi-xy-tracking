from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.forms import ModelForm
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import CameraFeed


class FeedForm(ModelForm):
    class Meta:
        model = CameraFeed
        fields = ["code", "name", "player_url", "enabled"]
        help_texts = {"code": "cam1 is the video source shown on the Live tracking dashboard.",
                      "player_url": "Use a browser player address, not an RTSP or API address."}


@login_required
@permission_required("cameras.view_camerafeed", raise_exception=True)
@require_GET
@never_cache
def feed_list(request):
    return render(request, "cameras/feeds.html", {"feeds": CameraFeed.objects.all()})


@login_required
@permission_required("cameras.view_camerafeed", raise_exception=True)
@require_http_methods(["GET", "POST"])
@never_cache
@csrf_protect
def feed_edit(request, pk=None):
    permission = "cameras.add_camerafeed" if pk is None else "cameras.change_camerafeed"
    if not request.user.has_perm(permission):
        raise PermissionDenied
    feed = get_object_or_404(CameraFeed, pk=pk) if pk is not None else None
    form = FeedForm(request.POST if request.method == "POST" else None, instance=feed)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("camera_web:list")
    return render(request, "cameras/feeds.html", {"form": form, "editing": feed})


@login_required
@permission_required(("cameras.view_camerafeed", "cameras.delete_camerafeed"), raise_exception=True)
@require_POST
@csrf_protect
def feed_delete(request, pk):
    get_object_or_404(CameraFeed, pk=pk).delete()
    return redirect("camera_web:list")
