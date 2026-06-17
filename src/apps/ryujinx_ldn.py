from src.apps.base_app import BaseApp

class RyujinxLdnApp(BaseApp):
    key = "ryujinx-ldn"
    name = "Ryujinx LDN Server"
    port = 30456
    category = "tools"
    description = "Headless matchmaking and relay server for Ryujinx emulator multiplayer (Super Smash Bros. Ultimate)."
    stack_group = "companion"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return """  ryujinx-ldn:
    image: ryubing/ldnserver:latest
    container_name: ryujinx-ldn
    <<: *common-keys-apps
    environment:
      - PUID=$PUID
      - PGID=$PGID
      - TZ=$TZ
    ports:
      - 30456:30456/tcp
      - 30456:30456/udp
"""
