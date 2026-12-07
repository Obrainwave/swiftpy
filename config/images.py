from __future__ import annotations

from swiftpy.helpers.helper import env, env_bool

CONFIG: dict[str, object] = {
    "driver": env("IMAGE_DRIVER", "pillow"),
    "max_pixels": env("IMAGE_MAX_PIXELS", "25000000"),
    "max_dimension": env("IMAGE_MAX_DIMENSION", "16384"),
    "max_input_bytes": env("IMAGE_MAX_INPUT_BYTES", str(25 * 1024 * 1024)),
    "default_quality": env("IMAGE_DEFAULT_QUALITY", "85"),
    "url_timeout": env("IMAGE_URL_TIMEOUT", "15.0"),
    "allow_private_urls": env_bool("IMAGE_ALLOW_PRIVATE_URLS", False),
    "max_url_redirects": env("IMAGE_MAX_URL_REDIRECTS", "5"),
}
