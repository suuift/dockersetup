from pydantic import BaseModel, Field
from src.apps.base_app import BaseApp

class PlexConfig(BaseModel):
    PLEX_CLAIM: str = Field(
        default="", 
        description="Plex Claim Token", 
        json_schema_extra={
            "help_url": "https://www.plex.tv/claim",
            "is_secret": True
        }
    )

class PlexApp(BaseApp):
    key = "plex"
    name = "Plex"
    port = 32400
    category = "plex"
    description = "Premium media server that organizes your collections and streams them to any device, featuring rich metadata and remote access."
    stack_group = "media-server"
    recommendations = ['tautulli', 'seerr', 'watchtower', 'plextraktsync']
    is_configurable = False
    has_widget = True
    config_model = PlexConfig

    def get_compose_template(self) -> str:
        from src.utils.gpu import apply_hw_transcoding
        return apply_hw_transcoding("""  plex:
    image: lscr.io/linuxserver/plex:latest
    container_name: plex
    <<: *common-keys-core
    environment:
      - VERSION=docker
      - PLEX_CLAIM=$PLEX_CLAIM
      - TZ=$TZ
      - PUID=$PUID
      - PGID=$PGID
    ports:
      - ${PLEX_PORT:-32400}:32400
      # Optional GDM/DLNA/companion discovery ports (1900, 3005, 8324,
      # 32410-32414, 32469) are intentionally not published: they conflict
      # with any other Plex/DLNA instance on the host and are not required
      # for normal remote/local streaming via 32400.
    volumes:
      - $DOCKERDIR/appdata/plex/config:/config
      - $DATADRIVE/tv:/tv
      - $DATADRIVE/movies:/movies
      - $DATADRIVE/anime:/anime
      - $DATADRIVE/music:/music
      - $DATADRIVE/audiobooks:/audiobooks
""", "      - PGID=$PGID\n", "      - NVIDIA_VISIBLE_DEVICES=all\n")

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import record_failure
        from src.utils.state import get_metadata
        import os
        results = []
        token = os.getenv("PLEX_TOKEN")
        if not token or not token.strip():
            write_log("Plex: no PLEX_TOKEN available, skipping library auto-creation.", level="DEBUG")
            record_failure(
                "plex: PLEX_TOKEN not set - library auto-creation, the Sonarr/Radarr Plex notification "
                "and watchlist features were skipped. To enable them: open http://localhost:32400/web "
                "and claim/sign in to the server, find your X-Plex-Token (Plex Web > any item > "
                "Get Info > View XML, then copy the X-Plex-Token value from the URL; see "
                "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/), "
                "add PLEX_TOKEN=<token> to your .env and re-run the configuration step."
            )
            return results
        token = token.strip()
        base_url = "http://localhost:32400"
        headers = {"Accept": "application/json"}

        metadata = get_metadata()
        selected = metadata.get("selected_services", [])

        libraries = [
            ("Movies", "movie", "/movies", "tv.plex.agents.movie", "plex.scanner.movies"),
            ("TV Shows", "show", "/tv", "tv.plex.agents.series", "plex.scanner.series"),
        ]
        if "lidarr" in selected or "navidrome" in selected:
            libraries.append(("Music", "artist", "/music", "tv.plex.agents.music", "plex.scanner.music"))

        try:
            existing = rest_invoker(f"{base_url}/library/sections?X-Plex-Token={token}", method="GET", headers=headers)
        except Exception as e:
            write_log(f"Plex: could not list existing library sections: {str(e)}", level="DEBUG")
            existing = None

        existing_locations = set()
        try:
            directories = existing.get("MediaContainer", {}).get("Directory", []) if isinstance(existing, dict) else []
            for d in directories:
                for loc in d.get("Location", []) or []:
                    if isinstance(loc, dict) and loc.get("path"):
                        existing_locations.add(loc["path"])
        except Exception:
            pass

        for name, section_type, path, agent, scanner in libraries:
            if path in existing_locations:
                write_log(f"Plex library '{name}' ({path}) already exists; skipping.", level="DEBUG")
                continue
            params = (
                f"?name={name}&type={section_type}&agent={agent}&scanner={scanner}"
                f"&language=en&location={path}&X-Plex-Token={token}"
            )
            try:
                rest_invoker(f"{base_url}/library/sections{params}", method="POST", headers=headers)
                results.append(f"Created Plex library '{name}' at {path}")
            except Exception as e:
                write_log(f"Plex: failed to create library '{name}': {str(e)}", level="WARN")
                record_failure(f"Plex library '{name}': creation failed ({str(e)})")

        return results
