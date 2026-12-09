DOMAIN = "lastmanager"
PLATFORMS = ["sensor", "switch", "number"]
BATTERY_CMDS = ("bat", "bat_stop", "charge_off", "charge_on")
INTERVAL_S = 5
ENFORCE_S = 60  # so oft wird geprüft, ob die Wechselrichter-Werte noch stimmen
STALE_S = 120  # Netzmessung ohne Lebenszeichen
FAILSAFE_S = 60

CONF_GRID = "grid_sensor"
CONF_INVERT = "invert"
CONF_LIMIT = "limit_kw"
CONF_MARGIN = "margin_kw"
CONF_MODE = "mode_entity"
CONF_NORMAL = "normal_value"
CONF_OUTAGE_DELAY = "outage_delay_s"
CONF_RESTORE_DELAY = "restore_delay_s"
CONF_STAGGER = "stagger_s"
CONF_NOTIFY = "notify_service"

SIGNAL = "lastmanager_update_{}"
EVENT = "lastmanager_action"
