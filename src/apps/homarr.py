from src.apps.base_app import BaseApp

class HomarrApp(BaseApp):
    key = "homarr"
    name = "Homarr"
    port = 7575
    category = "networking"
    description = "Sleek, modern dashboard for organizing all your self-hosted services with Docker integration."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None
    exclusivity_group = "dashboard"

    def get_compose_template(self) -> str:
        return f"""  homarr:
    image: ghcr.io/homarr-labs/homarr:latest
    container_name: homarr
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
      - SECRET_ENCRYPTION_KEY=${{HOMARR_ENCRYPTION_KEY}}
    volumes:
      - {self.get_appdata_dir()}:/appdata
      - /var/run/docker.sock:/var/run/docker.sock:ro
    ports:
      - ${{HOMARR_PORT:-7575}}:7575
"""
