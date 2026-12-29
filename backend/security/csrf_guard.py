import logging
import os
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse

from common.deployment import central_web_origins, csv_origins, onprem_own_origins

logger = logging.getLogger("security.csrf_guard")

# Localhost origins are ALWAYS allowed for local development, regardless of
# the ALLOWED_ORIGINS env var (which is set for production deployments and
# would otherwise overwrite the defaults, dropping localhost:5000).
_DEV_ORIGINS = [
    "http://localhost",
    "http://localhost:3000",
    "http://localhost:5000",
    "http://localhost:5173",
    "http://localhost:8000",
    "http://localhost:8001",
]


def build_allowed_origins() -> set[str]:
    """Dev origins + central origins (not on a hotel's own install, where a
    page on central must not write to the hotel's PMS) + the hotel's own
    origins (on-prem only) + ALLOWED_ORIGINS. The env var ADDS to the base
    set (not replaces), so production deployments that set ALLOWED_ORIGINS
    still keep localhost working locally."""
    allowed: set[str] = set()
    allowed.update(o.lower() for o in _DEV_ORIGINS)
    allowed.update(o.lower() for o in central_web_origins())
    # On a hotel install the PMS page is served from the same origin as the
    # API (https://<LAN_HOSTNAME> or its public address). Browsers still send
    # Origin on same-origin POSTs, so that origin must be accepted here or
    # the cookie login is refused.
    allowed.update(onprem_own_origins())
    allowed.update(o.lower() for o in csv_origins(os.environ.get("ALLOWED_ORIGINS", "")))
    return allowed


ALLOWED_ORIGINS: set[str] = build_allowed_origins()

CSRF_PROTECTED_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Native clients do not have a browser Origin/Referer header.  Keep this list
# deliberately limited to the unauthenticated token bootstrap endpoints: every
# cookie-authenticated browser mutation still passes the Origin/Referer check.
_NATIVE_TOKEN_AUTH_PATHS = {
    "/api/auth/login",
    "/api/auth/refresh-token",
}

async def csrf_guard_middleware(request: Request, call_next):
    """
    State-less CSRF protection for cookie-based authentication.
    Validates the Origin or Referer header against ALLOWED_ORIGINS.
    """
    if request.method not in CSRF_PROTECTED_METHODS:
        return await call_next(request)

    # Bypass CSRF check for requests using Authorization header
    # (e.g., Exely/HotelRunner integrations, API clients)
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return await call_next(request)

    # Bypass CSRF check ONLY for Twilio's public voice webhook endpoints.
    # These endpoints use Twilio's X-Twilio-Signature cryptographic validation.
    # Cookie-based authenticated endpoints (like /api/contact-center/voice/token)
    # must remain protected under CSRF.
    TWILIO_PUBLIC_WEBHOOKS = {
        "/api/voice/inbound",
        "/api/voice/outbound",
        "/api/voice/status",
        "/api/voice/recording",
    }
    if request.url.path in TWILIO_PUBLIC_WEBHOOKS:
        return await call_next(request)

    # Bypass CSRF check for IoT endpoints (uses x-device-token)
    if request.url.path.startswith("/api/v1/access-control"):
        return await call_next(request)

    # Bypass CSRF check for HotelRunner public webhooks.
    # These endpoints use HotelRunner's signature or token validation.
    HR_WEBHOOK_PATHS = (
        "/api/channel-manager/hotelrunner/callback",
        "/api/channel-manager/hotelrunner/webhooks/reservations",
        "/api/channel-manager/hotelrunner/webhooks/modifications",
        "/api/channel-manager/hotelrunner/webhooks/cancellations",
    )
    if request.url.path.startswith(HR_WEBHOOK_PATHS):
        return await call_next(request)

    origin = request.headers.get("Origin")
    referer = request.headers.get("Referer")

    if not origin and not referer:
        # React Native declares itself explicitly. A hostile web page cannot
        # add this non-simple header without a CORS preflight, and this narrow
        # bypass is not available to any other authenticated write endpoint.
        native_token_auth = (
            request.url.path in _NATIVE_TOKEN_AUTH_PATHS
            and request.headers.get("X-Syroce-Client", "").strip().lower() == "mobile"
        )
        if native_token_auth:
            return await call_next(request)
        # Bypass origin check if we are in testing mode (pytest with default httpx client)
        if os.environ.get("TESTING") == "1":
            return await call_next(request)
        logger.warning(f"CSRF blocked: Missing Origin and Referer for {request.method} {request.url.path}")
        return JSONResponse(status_code=403, content={"detail": "CSRF verification failed: Missing Origin"})

    source_origin = None
    if origin:
        source_origin = origin.lower()
    elif referer:
        try:
            parsed_referer = urlparse(referer)
            source_origin = f"{parsed_referer.scheme}://{parsed_referer.netloc}".lower()
        except Exception:
            pass

    if source_origin not in ALLOWED_ORIGINS:
        logger.warning(f"CSRF blocked: Invalid origin {source_origin} for {request.method} {request.url.path}")
        return JSONResponse(status_code=403, content={"detail": f"CSRF verification failed: Invalid Origin {source_origin}"})

    return await call_next(request)
