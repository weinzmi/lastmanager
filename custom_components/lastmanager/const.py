DOMAIN = "lastmanager"
PLATFORMS = ["sensor", "switch", "number"]
INTERVAL_S = 5
STALE_S = 120  # Netzmessung ohne Lebenszeichen
FAILSAFE_S = 60

CONF_GRID = "grid_sensor"
CONF_INVERT = "invert"
CONF_LIMIT = "limit_kw"
CONF_MARGIN = "margin_kw"

SIGNAL = "lastmanager_update_{}"
EVENT = "lastmanager_action"
