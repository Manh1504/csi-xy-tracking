import re
from datetime import datetime, timezone
from functools import wraps
from hmac import compare_digest
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, transaction
from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.utils import timezone as django_timezone
from django.views.decorators.http import require_GET, require_http_methods

from .cameras.models import CameraFeed
from .models import CsiPacket, Position, TrackingControl, WorkerState

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
MAX_ID = 2**63 - 1
UI = Path(__file__).resolve().parent / "dashboard"
UI_ASSETS = {"app.js": "text/javascript; charset=utf-8", "style.css": "text/css; charset=utf-8",
             "lofi.json": "application/json"}


def local_dashboard(request):
    # Compose publishes this backend only on loopback. Do not use this mode behind a proxy.
    return (settings.LOCAL_DASHBOARD and
            urlsplit("//" + request.get_host()).hostname in ("localhost", "127.0.0.1", "::1") and
            not any(h in request.headers for h in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host")))


@require_GET
@never_cache
def dashboard(request):
    html = (UI / "index.html").read_text(encoding="utf-8")
    try:
        video = (CameraFeed.objects.filter(code="cam1", enabled=True)
                 .values_list("player_url", flat=True).first()) or ""
    except DatabaseError:
        video = ""
    values = {"__TRACK_SESSION__": settings.TRACK_SESSION, "__CAMERA_VIDEO__": video,
              "__LOCAL_DASHBOARD__": "1" if local_dashboard(request) else "0"}
    return HttpResponse(re.sub(r"__TRACK_SESSION__|__CAMERA_VIDEO__|__LOCAL_DASHBOARD__",
                               lambda match: escape(values[match[0]], quote=True), html))


@require_GET
def dashboard_asset(request, asset):
    if asset not in UI_ASSETS:
        raise Http404
    return FileResponse((UI / asset).open("rb"), content_type=UI_ASSETS[asset])


class InvalidQuery(ValueError):
    pass


class TrackingJSONEncoder(DjangoJSONEncoder):
    def default(self, value):
        # Preserve event microseconds: they are part of the position's identity.
        if isinstance(value, datetime):
            return value.isoformat()
        return super().default(value)


def response(data, **kwargs):
    return JsonResponse(data, encoder=TrackingJSONEncoder, **kwargs)


def text_param(params, name):
    value = params.get(name, "")
    if not value.strip() or len(value) > 255 or "\x00" in value:
        raise InvalidQuery(f"{name} must contain 1 to 255 characters")
    return value


def int_param(params, name, minimum, maximum, default=None):
    value = params.get(name)
    if value is None:
        return default
    if not re.fullmatch(r"[0-9]{1,19}", value) or not minimum <= int(value) <= maximum:
        raise InvalidQuery(f"{name} must be an integer between {minimum} and {maximum}")
    return int(value)


def time_param(params, name):
    value = params.get(name)
    if value is None:
        return None
    try:
        if len(value) <= 64:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise InvalidQuery(f"{name} must be an ISO 8601 datetime with a timezone")


def data_endpoint(*optional_params, methods=("GET",)):
    allowed = {"session", *optional_params}

    def decorate(view):
        @never_cache
        @require_http_methods(methods)
        @wraps(view)
        def dispatch(request):
            token = settings.API_TOKEN
            auth = request.headers.get("Authorization", "").split()
            local = (local_dashboard(request) and request.headers.get("Sec-Fetch-Site") == "same-origin"
                     and request.headers.get("X-Tracking-Local") == "1"
                     and request.headers.get("Origin", request.build_absolute_uri("/").rstrip("/"))
                     == request.build_absolute_uri("/").rstrip("/"))
            if not local and not (
                token.strip() and len(auth) == 2 and auth[0].lower() == "bearer"
                and compare_digest(auth[1].encode("utf-8"), token.encode("utf-8"))
            ):
                return response(
                    {"error": "unauthorized"}, status=401, headers={"WWW-Authenticate": "Bearer"}
                )

            params = request.GET
            try:
                if params.keys() - allowed:
                    raise InvalidQuery("unknown query parameter")
                if any(len(values) != 1 for _, values in params.lists()):
                    raise InvalidQuery("query parameters must not be repeated")
                session = text_param(params, "session")
                return view(request, params, session) if methods != ("GET",) else view(params, session)
            except InvalidQuery as exc:
                return response({"error": str(exc)}, status=400)

        return dispatch

    return decorate


def page(rows, params):
    after_id = int_param(params, "after_id", 0, MAX_ID, default=0)
    limit = int_param(params, "limit", 1, MAX_LIMIT, default=DEFAULT_LIMIT)
    fetched = list(rows.filter(pk__gt=after_id).order_by("pk")[:limit + 1])
    items = fetched[:limit]
    return {
        "items": items,
        "next_after_id": items[-1]["id"] if items else after_id,
        "has_more": len(fetched) > limit,
    }


@never_cache
@require_GET
def health(request):
    try:
        # Touch every application table so an unmigrated DB isn't marked ready.
        for model in (CsiPacket, Position, TrackingControl, WorkerState):
            model.objects.order_by().exists()
    except DatabaseError:
        return response({"status": "unavailable"}, status=503)
    return response({"status": "ok"})


@data_endpoint()
def status(params, session):
    state = WorkerState.objects.filter(session=session).values(
        "session", "status", "updated_at", "detail"
    ).first()
    if state is None:
        return response({"error": "session not found"}, status=404)
    state["tracking"] = tracking_status(session)
    return response(state)


def tracking_status(session):
    return TrackingControl.objects.filter(session=session).values("active", "started_at", "stopped_at").first() or {
        "active": False, "started_at": None, "stopped_at": None,
    }


@data_endpoint("action", methods=("POST",))
def tracking_control(request, params, session):
    action = params.get("action")
    if action not in ("start", "stop"):
        raise InvalidQuery("action must be start or stop")
    if session != settings.TRACK_SESSION:
        return response({"error": "session is not configured for the worker"}, status=404)
    with transaction.atomic():
        row, _ = TrackingControl.objects.select_for_update().get_or_create(session=session)
        active = action == "start"
        if row.active != active:
            row.active = active
            if active:
                row.started_at, row.stopped_at = django_timezone.now(), None
            else:
                row.stopped_at = django_timezone.now()
            row.save(update_fields=("active", "started_at", "stopped_at"))
        return response({"active": row.active, "started_at": row.started_at, "stopped_at": row.stopped_at})


@data_endpoint("source", "from", "to", "after_id", "limit")
def positions(params, session):
    rows = Position.objects.filter(session=session)
    if "source" in params:
        rows = rows.filter(source=text_param(params, "source"))
    start, end = time_param(params, "from"), time_param(params, "to")
    if start is not None and end is not None and start > end:
        raise InvalidQuery("from must not be after to")
    if start is not None:
        rows = rows.filter(event_at__gte=start)
    if end is not None:
        rows = rows.filter(event_at__lte=end)
    return response(page(rows.values(), params))


@data_endpoint()
def latest_positions(params, session):
    rows = (
        Position.objects.filter(session=session)
        .alias(source_rank=Window(
            expression=RowNumber(), partition_by=F("source"), order_by=F("event_at").desc()
        ))
        .filter(source_rank=1)
        .order_by("source")
        .values()[:MAX_LIMIT + 1]
    )
    items = list(rows)
    if len(items) > MAX_LIMIT:
        return response({"error": "session has too many sources"}, status=422)
    return response({"items": items})


@data_endpoint("board", "after_id", "limit")
def csi(params, session):
    rows = CsiPacket.objects.filter(session=session)
    board = int_param(params, "board", 0, 2**31 - 1)
    if board is not None:
        rows = rows.filter(node_id=board)
    data = page(rows.values(), params)
    for item in data["items"]:
        item["payload_hex"] = item.pop("payload").hex()
    return response(data)
