from src.apps.base_app import BaseApp
class RadarrApp(BaseApp):
    key = "radarr"
    name = "Radarr"
    port = 7878
    category = "movies"
    description = "Movie PVR for Usenet and BitTorrent. Automatically monitors for new movies and interfaces with download clients to organize your library."
    stack_group = "media-pvr"
    recommendations = ['prowlarr', 'bazarr', 'recyclarr', 'qbittorrent', 'sabnzbd']
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  radarr:
    image: lscr.io/linuxserver/radarr:latest
    container_name: radarr
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/radarr/config:/config
      - $DATADRIVE/movies:/movies
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${RADARR_PORT:-7878}:7878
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
            ensure_root_folder(base_url, headers, rest_invoker, "/movies", results, self.name)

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
                        "rootFolderPath": "/movies",
                        "searchOnAdd": get_seed_opt_in(),
                        "minimumAvailability": "announced",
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

            if get_seed_opt_in():
                try:
                    stevenlu_payload = {
                        "name": "StevenLu List",
                        "enableAuto": True,
                        "enabled": True,
                        "shouldMonitor": "all",
                        "implementation": "StevenLu",
                        "configContract": "StevenLuSettings",
                        "qualityProfileId": quality_profile_id,
                        "rootFolderPath": "/movies",
                        "searchOnAdd": False,
                        "minimumAvailability": "announced",
                        "fields": [],
                        "tags": []
                    }
                    added = ensure_import_list(base_url, headers, rest_invoker, stevenlu_payload, results, self.name,
                                                success_msg="Configured StevenLu Movie List for Radarr")
                    if not added:
                        # Fallback to older StevenLuImport name if newer endpoint fails
                        stevenlu_payload["implementation"] = "StevenLuImport"
                        stevenlu_payload["shouldMonitor"] = True
                        stevenlu_payload["fields"] = [{"name": "baseUrl", "value": "https://api.radarr.video/v1/ma/movie/popular"}]
                        ensure_import_list(base_url, headers, rest_invoker, stevenlu_payload, results, self.name,
                                            success_msg="Configured StevenLu Movie List for Radarr")
                except Exception as e:
                    write_log(f"Failed to configure StevenLu list for Radarr: {str(e)}", level="WARN")
            else:
                write_log("Skipping StevenLu list seeding (opt-in declined).", level="DEBUG")

            if plex_token and plex_token.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "plex", "plex", 32400, plex_token.strip())
            jellyfin_key = os.getenv("JELLYFIN_KEY")
            if jellyfin_key and jellyfin_key.strip():
                ensure_media_server_notification(base_url, headers, rest_invoker, results, self.name,
                                                  "jellyfin", "jellyfin", 8096, jellyfin_key.strip())

        return results
