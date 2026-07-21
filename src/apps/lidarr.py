from src.apps.base_app import BaseApp
class LidarrApp(BaseApp):
    key = "lidarr"
    name = "Lidarr"
    port = 8686
    category = "music"
    description = "Music collection manager that automatically discovers and downloads music from various providers."
    stack_group = "media-pvr"
    recommendations = ['prowlarr', 'recyclarr', 'qbittorrent', 'sabnzbd']
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  lidarr:
    image: lscr.io/linuxserver/lidarr:nightly
    container_name: lidarr
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/lidarr/config:/config
      - $DATADRIVE/music:/music
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${LIDARR_PORT:-8686}:8686
    environment:
      <<: *default-tz-puid-pgid
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.apps.stitch_helpers import (
            stitch_arr_auth, ensure_root_folder, resolve_port, ensure_media_server_notification,
        )
        import os
        results = []
        if self.key in keys:
            api_key = keys[self.key]
            headers = {"X-Api-Key": api_key}
            port = resolve_port(self.key, self.port)
            base_url = f"http://localhost:{port}/api/v1"

            stitch_arr_auth(self.name, base_url, headers, rest_invoker, results, rename_field="renameTracks")
            ensure_root_folder(base_url, headers, rest_invoker, "/music", results, self.name, name="music")

            plex_token = os.getenv("PLEX_TOKEN")
            if plex_token and plex_token.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "plex", "plex", 32400, plex_token.strip())
            jellyfin_key = os.getenv("JELLYFIN_KEY")
            if jellyfin_key and jellyfin_key.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "jellyfin", "jellyfin", 8096, jellyfin_key.strip())
        return results
