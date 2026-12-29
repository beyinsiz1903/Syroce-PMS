"""Where this backend runs: the central Syroce system or one hotel's own install.

The hotel install (deploy/hotel-onprem) sets ``SYROCE_DEPLOYMENT=onprem``.
There, nothing may point at the central system's addresses: guest links use
the hotel's own public address (``PUBLIC_APP_URL``) or are left out, and the
central web origins are not trusted for browser requests.

Stdlib only, so it can be imported from middleware and tests without pulling
in the database layer.
"""

from __future__ import annotations

import os
from urllib.parse import quote, urlparse

# Address the central system has always used in guest-facing links.
CENTRAL_PUBLIC_URL = "https://syroce.com"

# Browser origins of the central system. Trusted only when not on-prem.
CENTRAL_WEB_ORIGINS: tuple[str, ...] = (
    "https://pms.syroce.com",
    "https://www.pms.syroce.com",
    "https://syroce.com",
    "https://syroce-b2b-api.syroce.com",
)


def is_onprem() -> bool:
    """True on a hotel's own install (``SYROCE_DEPLOYMENT=onprem``)."""
    return os.environ.get("SYROCE_DEPLOYMENT", "").strip().lower() == "onprem"


def _configured_public_url() -> str | None:
    for name in ("PUBLIC_APP_URL", "FRONTEND_URL"):
        value = (os.environ.get(name) or "").strip().rstrip("/")
        if value:
            return value
    return None


def guest_link_base_url() -> str | None:
    """Base address for links sent to guests (online check-in, welcome mail).

    Central keeps its historical ``https://syroce.com`` address. A hotel
    install uses its own public address, and returns ``None`` when it has
    none, so the caller leaves the link out instead of pointing at central.
    """
    if is_onprem():
        return _configured_public_url()
    return CENTRAL_PUBLIC_URL


def _origin_of(url: str) -> str | None:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc}".lower()


def csv_origins(raw: str | None) -> list[str]:
    """Split a comma-separated origin list, dropping blanks."""
    return [o.strip() for o in (raw or "").split(",") if o.strip()]


def central_web_origins() -> tuple[str, ...]:
    """Central origins to always trust; none on a hotel install."""
    return () if is_onprem() else CENTRAL_WEB_ORIGINS


def onprem_own_origins() -> list[str]:
    """The hotel's own browser origins: CORS_ORIGINS plus its public address.

    On a hotel install the PMS page and the API share one origin
    (``https://<LAN_HOSTNAME>``, or the tunnel address), so the CSRF guard
    must accept it. Empty when not on-prem.
    """
    if not is_onprem():
        return []
    origins = [o.lower() for o in csv_origins(os.environ.get("CORS_ORIGINS"))]
    public = _configured_public_url()
    public_origin = _origin_of(public) if public else None
    if public_origin and public_origin not in origins:
        origins.append(public_origin)
    return origins


def online_checkin_url(booking_id: str) -> str | None:
    """Guest's online check-in link, or ``None`` when no address is set."""
    base = guest_link_base_url()
    if not base or not booking_id:
        return None
    return f"{base}/online-checkin/{quote(str(booking_id), safe='')}"


def login_url() -> str | None:
    """Staff login link for welcome mails, or ``None`` when no address is set."""
    base = guest_link_base_url()
    return f"{base}/login" if base else None
