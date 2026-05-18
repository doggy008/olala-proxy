from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app import __version__


GITHUB_VERSION_URL = "https://raw.githubusercontent.com/doggy008/olala-proxy/main/app/__init__.py"
VERSION_PATTERN = re.compile(r"""__version__\s*=\s*["']([^"']+)["']""")


@dataclass(frozen=True)
class VersionCheckResult:
    current_version: str
    remote_version: str | None
    needs_upgrade: bool
    error: str | None = None


def parse_version_from_source(source: str) -> str | None:
    match = VERSION_PATTERN.search(source)
    if match is None:
        return None
    return match.group(1).strip()


def check_github_version(
    *,
    current_version: str = __version__,
    version_url: str = GITHUB_VERSION_URL,
    timeout: float = 3.0,
) -> VersionCheckResult:
    request = Request(
        version_url,
        headers={
            "User-Agent": f"Olala-Proxy/{current_version}",
            "Accept": "text/plain",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            source = response.read().decode("utf-8", errors="replace")
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        return VersionCheckResult(
            current_version=current_version,
            remote_version=None,
            needs_upgrade=False,
            error=str(exc),
        )

    remote_version = parse_version_from_source(source)
    if not remote_version:
        return VersionCheckResult(
            current_version=current_version,
            remote_version=None,
            needs_upgrade=False,
            error="version not found",
        )

    return VersionCheckResult(
        current_version=current_version,
        remote_version=remote_version,
        needs_upgrade=remote_version != current_version,
    )
