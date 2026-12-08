from src.apps.base_app import BaseApp
class QbittorrentApp(BaseApp):
    key = "qbittorrent"
    name = "Qbittorrent"
    port = 8081
    category = "torrents"
    description = "Lightweight, open-source BitTorrent client with a stable and feature-rich web interface for managing downloads."
    stack_group = "downloaders"
    recommendations = ['prowlarr', 'sonarr', 'radarr']
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  qbittorrent:
    image: lscr.io/linuxserver/qbittorrent:latest
    container_name: qbit
    <<: *common-keys-apps
    environment:
      - WEBUI_PORT=8081
    volumes:
      - $DOCKERDIR/appdata/qbit/config:/config
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${QBITTORRENT_PORT:-8081}:8081
      - 6881:6881
      - 6881:6881/udp
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.apps.stitch_helpers import stitch_qbittorrent
        results = []
        stitch_qbittorrent(self, keys, rest_invoker, results, qbit_host="qbit", client_name=self.name,
                           deploy_dir=deploy_dir, seed_credentials=True)
        return results
