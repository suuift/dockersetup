from src.apps.base_app import BaseApp
class JellyfinApp(BaseApp):
    key = "jellyfin"
    name = "Jellyfin"
    port = 8096
    category = "jellyfin"
    description = "Free, open-source media system that provides total control over managing and streaming your media with no strings attached."
    stack_group = "media-server"
    recommendations = ['seerr', 'watchtower']
    is_configurable = False
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        from src.utils.gpu import apply_hw_transcoding
        return apply_hw_transcoding("""  jellyfin:
    image: lscr.io/linuxserver/jellyfin:latest
    container_name: jellyfin
    <<: *common-keys-core
    environment:
      <<: *default-tz-puid-pgid
    ports:
      - ${JELLYFIN_PORT:-8096}:8096
    volumes:
      - $DOCKERDIR/appdata/jellyfin/config:/config
      - $DATADRIVE/tv:/tv
      - $DATADRIVE/movies:/movies
      - $DATADRIVE/anime:/anime
      - $DATADRIVE/music:/music
      - $DATADRIVE/audiobooks:/audiobooks
      - $DATADRIVE/books:/books
""", "      <<: *default-tz-puid-pgid\n", "      NVIDIA_VISIBLE_DEVICES: all\n")

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import record_failure
        from src.utils.state import get_metadata
        import os
        results = []
        api_key = os.getenv("JELLYFIN_KEY")
        if not api_key or not api_key.strip():
            write_log("Jellyfin: no JELLYFIN_KEY available yet, skipping library auto-creation.", level="DEBUG")
            return results
        api_key = api_key.strip()
        base_url = "http://localhost:8096"
        headers = {"X-Emby-Token": api_key}

        metadata = get_metadata()
        selected = metadata.get("selected_services", [])

        libraries = [
            ("Movies", "movies", "/movies"),
            ("TV", "tvshows", "/tv"),
        ]
        if "lidarr" in selected or "navidrome" in selected:
            libraries.append(("Music", "music", "/music"))
        # directories.py creates the host folders for these two (anime with
        # Sonarr, audiobooks with Audiobookshelf); both are always mounted into
        # the container. Jellyfin has no anime type (tvshows) and files
        # audiobooks under the "books" type.
        if "sonarr" in selected:
            libraries.append(("Anime", "tvshows", "/anime"))
        if "audiobookshelf" in selected:
            libraries.append(("Audiobooks", "books", "/audiobooks"))

        try:
            existing = rest_invoker(f"{base_url}/Library/VirtualFolders", method="GET", headers=headers)
        except Exception as e:
            write_log(f"Jellyfin: could not list existing libraries: {str(e)}", level="DEBUG")
            existing = None

        existing_paths = set()
        existing_names = set()
        if isinstance(existing, list):
            for folder in existing:
                if isinstance(folder, dict):
                    for loc in folder.get("Locations", []) or []:
                        existing_paths.add(loc)
                    if folder.get("Name"):
                        existing_names.add(str(folder["Name"]).lower())

        for name, collection_type, path in libraries:
            if path in existing_paths:
                write_log(f"Jellyfin library '{name}' ({path}) already exists; skipping.", level="DEBUG")
                continue
            if name.lower() in existing_names:
                # Jellyfin refuses a second library with the same name.
                write_log(f"Jellyfin library named '{name}' already exists; skipping.", level="DEBUG")
                continue
            try:
                rest_invoker(
                    f"{base_url}/Library/VirtualFolders?name={name}&collectionType={collection_type}"
                    f"&paths={path}&refreshLibrary=true",
                    method="POST",
                    headers=headers,
                )
                results.append(f"Created Jellyfin library '{name}' at {path}")
            except Exception as e:
                write_log(f"Jellyfin: failed to create library '{name}': {str(e)}", level="WARN")
                record_failure(f"Jellyfin library '{name}': creation failed ({str(e)})")

        return results
