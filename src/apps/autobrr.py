from src.apps.base_app import BaseApp

class AutobrrApp(BaseApp):
    key = "autobrr"
    name = "Autobrr"
    port = 7474
    category = "downloads"
    description = "Modern download automation tool for torrent trackers, filtering and pushing releases to your download client."
    stack_group = "downloaders"
    recommendations = ['qbittorrent']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  autobrr:
    image: ghcr.io/autobrr/autobrr:latest
    container_name: autobrr
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/config
    ports:
      - ${{AUTOBRR_PORT:-7474}}:7474
"""
