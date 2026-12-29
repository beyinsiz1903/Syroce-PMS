import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.security import get_current_user
from models.schemas import User
from modules.pms_core.role_permission_service import require_op

logger = logging.getLogger(__name__)

# Under /api like every other screen call: the browser asks for
# /api/whatsapp/... and the hotel proxy forwards only /api/* to the backend,
# so a bare /whatsapp prefix made fast setup (oauth-config, oauth) 404.
#
# Only fast setup lives here. Settings are saved encrypted through
# /api/messaging-center/settings/whatsapp, and inbound messages arrive through
# routers/whatsapp_webhook.py, which verifies Meta's signature. Do not add an
# inbound or settings route here: everything under /api is public.
router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])


@router.get("/oauth-config")
async def whatsapp_oauth_config(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # same as saving the settings
):
    """Whether "Facebook ile Bağlan" can work on this server, and with which app.

    The Facebook app ID is public by design (the browser SDK needs it); the
    secret never leaves the server. Fast setup is offered only when both are
    configured, because the token exchange in /oauth needs the secret.
    """
    import os

    app_id = (os.getenv("FACEBOOK_APP_ID") or "").strip()
    app_secret = (os.getenv("FACEBOOK_APP_SECRET") or "").strip()
    available = bool(app_id and app_secret)
    return {"available": available, "app_id": app_id if available else None}


class WhatsAppOAuthRequest(BaseModel):
    access_token: str
    phone_number_id: str = None


@router.post("/oauth")
async def whatsapp_oauth_exchange(
    payload: WhatsAppOAuthRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_system_diagnostics")),  # same as saving the settings
):
    import os
    import secrets

    import httpx

    app_id = os.getenv("FACEBOOK_APP_ID")
    app_secret = os.getenv("FACEBOOK_APP_SECRET")

    if not app_id or not app_secret:
        # A fabricated OAuth success can make an operator believe that guest
        # messages are being delivered.  Fail closed in every environment.
        raise HTTPException(status_code=503, detail="WhatsApp OAuth is not configured on this server")

    async with httpx.AsyncClient() as client:
        response = await client.get(
            "https://graph.facebook.com/v19.0/oauth/access_token",
            params={"grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": app_secret, "fb_exchange_token": payload.access_token},
        )
        if response.status_code != 200:
            logger.error(f"Failed to exchange FB token: {response.text}")
            raise HTTPException(status_code=400, detail="Failed to authenticate with Facebook")

        data = response.json()
        long_lived_token = data.get("access_token")
        verify_token = "syroce_wh_" + secrets.token_urlsafe(16)

        # Now query for phone numbers:
        phone_numbers = []
        try:
            # 1. Get Businesses
            biz_res = await client.get("https://graph.facebook.com/v19.0/me/businesses", params={"access_token": long_lived_token})
            biz_data = biz_res.json()
            businesses = biz_data.get("data", [])

            for biz in businesses:
                biz_id = biz["id"]
                # 2. Get WABAs for business
                waba_res = await client.get(f"https://graph.facebook.com/v19.0/{biz_id}/owned_whatsapp_business_accounts", params={"access_token": long_lived_token})
                waba_data = waba_res.json()
                wabas = waba_data.get("data", [])

                for waba in wabas:
                    waba_id = waba["id"]
                    # 3. Get Phone Numbers for WABA
                    pn_res = await client.get(f"https://graph.facebook.com/v19.0/{waba_id}/phone_numbers", params={"access_token": long_lived_token})
                    pn_data = pn_res.json()
                    for pn in pn_data.get("data", []):
                        phone_numbers.append(
                            {"id": pn["id"], "display_phone_number": pn.get("display_phone_number"), "verified_name": pn.get("verified_name"), "quality_rating": pn.get("quality_rating")}
                        )
        except Exception as e:
            logger.error(f"Error fetching phone numbers: {e}")

        # Note: We do not save it to DB yet, we let frontend choose the phone number.
        return {"message": "Token exchanged successfully", "access_token": long_lived_token, "verify_token": verify_token, "phone_numbers": phone_numbers}
