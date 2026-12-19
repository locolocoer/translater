"""Release identity and public download endpoints for JpAi Studio."""
from __future__ import annotations

import os

# Bump this together with the git tag (vX.Y.Z) when cutting a release.
APP_VERSION = "1.1.0"
GITHUB_REPO = "locolocoer/translater"

# Aliyun OSS is the primary update/download mirror. The bucket and endpoint are
# public read; credentials never live in the client.
OSS_BUCKET = os.environ.get("JPAI_OSS_BUCKET", "fryappstore")
OSS_ENDPOINT = os.environ.get("JPAI_OSS_ENDPOINT", "oss-cn-beijing.aliyuncs.com")
OSS_PREFIX = "jpai"
OSS_BASE = f"https://{OSS_BUCKET}.{OSS_ENDPOINT}/{OSS_PREFIX}"
GITHUB_LATEST = f"https://github.com/{GITHUB_REPO}/releases/latest/download"

DEFAULT_UPDATE_URLS = (OSS_BASE + "/latest.json", GITHUB_LATEST + "/latest.json")
DEFAULT_DEPENDENCY_URLS = (OSS_BASE + "/deps/dependencies.json", GITHUB_LATEST + "/dependencies.json")


def _env_urls(name: str) -> list[str]:
    raw = os.environ.get(name, "").strip()
    return [x.strip() for x in raw.replace("\r", "\n").replace(",", "\n").splitlines() if x.strip()]


def update_urls() -> list[str]:
    """Manifest URLs in priority order. JPAI_UPDATE_URLS is for mirrors/tests."""
    return _env_urls("JPAI_UPDATE_URLS") or list(DEFAULT_UPDATE_URLS)


def dependency_urls() -> list[str]:
    return _env_urls("JPAI_DEPENDENCY_URLS") or list(DEFAULT_DEPENDENCY_URLS)
