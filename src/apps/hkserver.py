from src.apps.base_app import BaseApp
class HkserverApp(BaseApp):
    key = "hkserver"
    name = "Hkserver"
    port = 2222
    category = "none"
    description = "Dedicated server for Hollow Knight Multiplayer, allowing for cooperative play in a shared world."
    stack_group = "games"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  hkserver:
    image: maximalmax90/hkmpserver:latest
    container_name: hkserver
    <<: *common-keys-apps
    environment:
      - PORT=2222
    volumes:
      - {self.get_appdata_dir()}:/HKMP
    ports:
      - ${{HKSERVER_PORT:-2222}}:2222/udp
"""
