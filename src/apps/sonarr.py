from src.apps.base_app import BaseApp
class SonarrApp(BaseApp):
    key = "sonarr"
    name = "Sonarr"
    port = 8989
    category = "tv"
    description = "Smart TV show PVR for Usenet and BitTorrent. Monitors RSS feeds for new episodes and handles grabbing, sorting, and renaming."
    stack_group = "media-pvr"
    recommendations = ['prowlarr', 'bazarr', 'recyclarr', 'qbittorrent', 'sabnzbd']
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  # PORT: 8989
  sonarr:
    image: lscr.io/linuxserver/sonarr:latest
    container_name: sonarr
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/sonarr/config:/config
      - $DATADRIVE/tv:/tv
      - $DATADRIVE/anime:/anime
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${SONARR_PORT:-8989}:8989
    environment:
      <<: *default-tz-puid-pgid
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import (
            stitch_arr_auth, ensure_root_folder, ensure_import_list, resolve_port, get_seed_opt_in,
            resolve_quality_profile_id, ensure_media_server_notification, record_failure,
        )
        import os
        results = []
        if self.key in keys:
            api_key = keys[self.key]
            headers = {"X-Api-Key": api_key}
            port = resolve_port(self.key, self.port)
            base_url = f"http://localhost:{port}/api/v3"

            stitch_arr_auth(self.name, base_url, headers, rest_invoker, results, rename_field="renameEpisodes")
            ensure_root_folder(base_url, headers, rest_invoker, "/tv", results, self.name)

            quality_profile_id = resolve_quality_profile_id(base_url, headers, rest_invoker)

            plex_token = os.getenv("PLEX_TOKEN")
            if plex_token and plex_token.strip():
                try:
                    payload = {
                        "name": "Plex Watchlist",
                        "enableAuto": True,
                        "enabled": True,
                        "shouldMonitor": True,
                        "listType": "plex",
                        "implementation": "PlexWatchlistImport",
                        "configContract": "PlexWatchlistSettings",
                        "qualityProfileId": quality_profile_id,
                        "rootFolderPath": "/tv",
                        "searchOnAdd": get_seed_opt_in(),
                        "fields": [
                            {"name": "plexToken", "value": plex_token.strip()},
                            {"name": "syncInterval", "value": 180}
                        ],
                        "tags": []
                    }
                    ensure_import_list(base_url, headers, rest_invoker, payload, results, self.name,
                                        success_msg=f"Configured Plex Watchlist import list for {self.name}",
                                        record_on_failure=True)
                except Exception as e:
                    write_log(f"Failed to configure Plex Watchlist for {self.name}: {str(e)}", level="WARN")
                    record_failure(f"{self.name}: Plex Watchlist import list could not be configured ({str(e)})")

            if plex_token and plex_token.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "plex", "plex", 32400, plex_token.strip())
            jellyfin_key = os.getenv("JELLYFIN_KEY")
            if jellyfin_key and jellyfin_key.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "jellyfin", "jellyfin", 8096, jellyfin_key.strip())
        return results
