from app.core.config import settings


def restore_fairlead_settings() -> None:
    settings.fairlead_url = "http://fairlead.test"
    settings.fairlead_server_key = "server-key"
    settings.fairlead_webhook_secret = "whsec_test"
    settings.fairlead_client_key = "client-key"
    settings.fairlead_ws_host = "fairlead.test"
    settings.fairlead_ws_port = 6001
    settings.fairlead_ws_scheme = "https"
