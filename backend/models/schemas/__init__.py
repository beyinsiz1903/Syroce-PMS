"""Re-exports from split schemas package (backwards compatible)."""

# ruff: noqa: F401, F403
import core.email_policy  # noqa: F401  (.local e-posta adresleri, önce yüklenmeli)
from models.schemas.audit import *  # noqa: F401, F403
from models.schemas.bookings import *  # noqa: F401, F403
from models.schemas.channels import *  # noqa: F401, F403
from models.schemas.companies import *  # noqa: F401, F403
from models.schemas.contact_center import *  # noqa: F401, F403
from models.schemas.fnb import *  # noqa: F401, F403
from models.schemas.folio import *  # noqa: F401, F403
from models.schemas.frontoffice import *  # noqa: F401, F403
from models.schemas.guests import *  # noqa: F401, F403
from models.schemas.identity import *  # noqa: F401, F403
from models.schemas.identity import _ensure_hotel_context  # noqa: F401
from models.schemas.invoice_sync import *  # noqa: F401, F403
from models.schemas.invoicing import *  # noqa: F401, F403
from models.schemas.loyalty import *  # noqa: F401, F403
from models.schemas.maintenance import *  # noqa: F401, F403
from models.schemas.requests import *  # noqa: F401, F403
from models.schemas.revenue import *  # noqa: F401, F403
from models.schemas.rooms import *  # noqa: F401, F403
from models.schemas.services import *  # noqa: F401, F403
