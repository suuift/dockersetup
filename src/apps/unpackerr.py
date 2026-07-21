from src.apps.base_app import BaseApp

class UnpackerrApp(BaseApp):
    key = "unpackerr"
    name = "Unpackerr"
    port = 0
    category = "downloads"
    description = "Extracts compressed downloads (zip/rar/7z) so Sonarr/Radarr/Lidarr can import them. No web UI."
    stack_group = "downloaders"
    recommendations = ['sonarr', 'radarr']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  unpackerr:
    image: golift/unpackerr:latest
    container_name: unpackerr
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
      - UN_SONARR_0_URL=http://sonarr:8989
      - UN_SONARR_0_API_KEY=${{SONARR_API_KEY}}
      - UN_RADARR_0_URL=http://radarr:7878
      - UN_RADARR_0_API_KEY=${{RADARR_API_KEY}}
      - UN_LIDARR_0_URL=http://lidarr:8686
      - UN_LIDARR_0_API_KEY=${{LIDARR_API_KEY}}
    volumes:
      - {self.get_appdata_dir()}:/config
      - $DATADRIVE/downloads:/downloads
"""
