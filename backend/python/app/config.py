import os
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    supabase_secret_key: str
    supabase_publishable_key: str
    openai_api_key: str
    openai_realtime_model: str
    port: int


@lru_cache(maxsize=1)
def settings() -> Settings:
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    secret = os.environ.get("SUPABASE_SECRET_KEY", "")
    publishable = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment or not secret or not publishable
            or any(ord(char) < 33 or ord(char) > 126 for char in secret + publishable)):
        raise RuntimeError("Missing or invalid Supabase configuration")
    return Settings(
        supabase_url=url,
        supabase_secret_key=secret,
        supabase_publishable_key=publishable,
        openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
        openai_realtime_model=os.environ.get("OPENAI_REALTIME_MODEL", ""),
        port=int(os.environ.get("PORT", "18080")),
    )
