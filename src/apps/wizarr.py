from src.apps.base_app import BaseApp

class WizarrApp(BaseApp):
    key = "wizarr"
    name = "Wizarr"
    port = 5690
    category = "media"
    description = "Automatic user invitation and management system for Plex, Jellyfin, Emby, and other media servers."
    stack_group = "companion"
    recommendations = ['plex', 'jellyfin']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  wizarr:
    image: ghcr.io/wizarrrr/wizarr:latest
    container_name: wizarr
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/data/database
    ports:
      - ${{WIZARR_PORT:-5690}}:5690
"""
