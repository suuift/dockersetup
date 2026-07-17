from src.apps.base_app import BaseApp

class CleanuparrApp(BaseApp):
    key = "cleanuparr"
    name = "Cleanuparr"
    port = 11011
    category = "downloads"
    description = "Automatically removes stalled, blocked, or malicious downloads and cross-seeds from your download client and *arrs."
    stack_group = "downloaders"
    recommendations = ['sonarr', 'radarr', 'qbittorrent']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  cleanuparr:
    image: ghcr.io/cleanuparr/cleanuparr:latest
    container_name: cleanuparr
    <<: *common-keys-apps
    environment:
      - PORT=11011
      - PUID=$PUID
      - PGID=$PGID
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/config
    ports:
      - ${{CLEANUPARR_PORT:-11011}}:11011
"""
