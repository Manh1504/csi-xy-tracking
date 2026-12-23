import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

def secret(name):
    file_path = os.environ.get(f"{name}_FILE")
    return Path(file_path).read_text(encoding="utf-8").strip() if file_path else os.environ.get(name, "")


SECRET_KEY = secret("DJANGO_SECRET_KEY")
API_TOKEN = secret("API_TOKEN")
TRACK_SESSION = os.environ.get("TRACK_SESSION", "room-demo")
LOCAL_DASHBOARD = os.environ.get("LOCAL_DASHBOARD") == "1"
DEBUG = False
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.auth", "django.contrib.contenttypes", "django.contrib.sessions",
    "tracking", "tracking.cameras",
]
MIDDLEWARE = [
    "django.middleware.common.CommonMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
    ]},
}]
LOGIN_URL = "camera_web:login"
LOGIN_REDIRECT_URL = "camera_web:list"
ROOT_URLCONF = "tracking.urls"
WSGI_APPLICATION = "tracking.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

if os.environ.get("DB_HOST") and os.environ.get("DJANGO_USE_SQLITE") != "1":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "HOST": os.environ["DB_HOST"],
            "NAME": os.environ.get("DB_NAME", ""),
            "USER": os.environ.get("DB_USER", ""),
            "PASSWORD": secret("DB_PASSWORD"),
            "PORT": os.environ.get("DB_PORT", "5432"),
            "OPTIONS": {"connect_timeout": 3},
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("DJANGO_SQLITE_PATH", BASE_DIR / "db.sqlite3"),
        }
    }
