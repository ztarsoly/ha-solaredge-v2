"""Constants of the SolarEdge V2 integration."""

DOMAIN = "solaredge_v2"

AUTHORIZE_URL = "https://connect.solaredge.com/authorize"
API_BASE = "https://monitoringapi.solaredge.com/v2"
TOKEN_URL = f"{API_BASE}/oauth2/token"
SCOPE = "SITE_DATA DEVICE_DATA"
DEFAULT_REDIRECT_URI = "https://my.home-assistant.io/redirect/oauth"
# Used as the start of the lifetime total if the site has no installation date.
FALLBACK_INSTALLATION_DATE = "2006-01-01T00:00:00+00:00"

CONF_CLIENT_ID = "client_id"
CONF_CLIENT_SECRET = "client_secret"
CONF_REDIRECT_URI = "redirect_uri"
CONF_RESPONSE_URL = "response_url"
CONF_SITE_ID = "site_id"
CONF_INSTALLATION_DATE = "installation_date"
CONF_DEVICES = "devices"
CONF_TOKEN = "token"

# Values are kept and calculated with this many decimals, and shown with fewer.
DECIMALS = 2
DISPLAY_PRECISION = 1
