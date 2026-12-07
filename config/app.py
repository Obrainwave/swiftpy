from __future__ import annotations

from swiftpy.helpers.helper import env, env_bool

CONFIG = {
    "name": env("APP_NAME", "SwiftPY"),
    "env": env("APP_ENV", "local"),
    "debug": env_bool("APP_DEBUG", False),
    "enable_benchmarks": env_bool("APP_ENABLE_BENCHMARKS", False),
    "key": env("APP_KEY", ""),
    "url": env("APP_URL", "http://localhost:8000"),
    "asset_url": env("ASSET_URL", ""),
    "timezone": env("APP_TIMEZONE", "UTC"),
    "locale": env("APP_LOCALE", "en"),
    "fallback_locale": env("APP_FALLBACK_LOCALE", "en"),
    "cipher": "AES-256-GCM",
}
