from src.apps.base_app import BaseApp

class CrossSeedApp(BaseApp):
    key = "cross-seed"
    name = "Cross-Seed"
    port = 6969
    category = "downloads"
    description = "Cross-seeds torrents across trackers automatically by matching against your existing download client library."
    stack_group = "downloaders"
    recommendations = ['qbittorrent']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  cross-seed:
    image: ghcr.io/cross-seed/cross-seed:latest
    container_name: cross-seed
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/config
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${{CROSS_SEED_PORT:-6969}}:6969
"""
