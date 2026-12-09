DOMAIN = "lastmanager"
PLATFORMS = ["sensor", "switch", "number", "button"]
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
CONF_NOTIFY = "notify_service"  # alt (einzelner Dienst), wird weiter gelesen
CONF_NOTIFY_SERVICES = "notify_services"
CONF_NOTIFY_LEVEL = "notify_level"
LEVELS = ("error", "warning", "info", "debug")  # von wichtig nach ausführlich

SIGNAL = "lastmanager_update_{}"
EVENT = "lastmanager_action"

# Dashboard
LOG_MAX = 80  # gespeicherte Aktionen
SERIES_S = 10  # Abstand der Verlaufspunkte
SERIES_MAX = 360  # = 1 Stunde
HIST_MAX = 16  # letzte Viertelstunden (Spitzenwerte)
