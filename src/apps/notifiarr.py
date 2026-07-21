from pydantic import BaseModel, Field
from src.apps.base_app import BaseApp


class NotifiarrConfig(BaseModel):
    NOTIFIARR_API_KEY: str = Field(
        default="",
        description="Notifiarr.com Account API Key",
        json_schema_extra={
            "help_url": "https://notifiarr.com/panel/account",
            "is_secret": True
        }
    )


class NotifiarrApp(BaseApp):
    key = "notifiarr"
    name = "Notifiarr"
    port = 5454
    category = "management"
    description = "Client for Notifiarr.com, sending Discord notifications and integrating with your *arr stack."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = NotifiarrConfig

    def get_compose_template(self) -> str:
        return f"""  notifiarr:
    image: golift/notifiarr:latest
    container_name: notifiarr
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
      - DN_API_KEY=${{NOTIFIARR_API_KEY}}
    volumes:
      - {self.get_appdata_dir()}:/config
      - /var/run/utmp:/var/run/utmp:ro
      - /etc/machine-id:/etc/machine-id:ro
    ports:
      - ${{NOTIFIARR_PORT:-5454}}:5454
"""
