"""Initialize deployment secrets once, without logging their values."""

import os
import secrets
from pathlib import Path

DIRECTORY = Path("/run/tracking-secrets")
FILES = {"POSTGRES_PASSWORD": "postgres_password", "DJANGO_SECRET_KEY": "django_secret_key",
          "API_TOKEN": "api_token"}


def main():
    for env, name in FILES.items():
        path = DIRECTORY / name
        override = os.environ.get(env, "").strip()
        if path.exists():
            saved = path.read_text(encoding="utf-8").strip()
            if not saved or (override and override != saved):
                raise SystemExit(f"Stored {env} is empty or differs from the override; check the secrets volume")
            continue
        value = override or secrets.token_urlsafe(32)
        if any(c.isspace() for c in value):
            raise SystemExit(f"{env} must not contain whitespace")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(value + "\n", encoding="utf-8")
        temporary.chmod(0o444)
        temporary.replace(path)


if __name__ == "__main__":
    main()
