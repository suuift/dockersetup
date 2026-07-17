from src.apps.base_app import BaseApp

class PocketIdApp(BaseApp):
    key = "pocket-id"
    name = "Pocket ID"
    port = 1411
    category = "security"
    description = "Simple, self-hosted OIDC provider that lets users authenticate with passkeys instead of passwords."
    stack_group = "security"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  pocket-id:
    image: ghcr.io/pocket-id/pocket-id:latest
    container_name: pocket-id
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/app/data
    ports:
      - ${{POCKET_ID_PORT:-1411}}:1411
    healthcheck:
      test: ["CMD", "/app/pocket-id", "healthcheck"]
      interval: 90s
      timeout: 5s
      retries: 2
      start_period: 10s
"""
