from src.apps.base_app import BaseApp
class WatchtowerApp(BaseApp):
    key = "watchtower"
    name = "Watchtower"
    port = 0
    category = "none"
    description = "Watches your running containers for new Docker image versions and reports them in its log. Runs in monitor-only mode by default: it never restarts or updates a container unless you set WATCHTOWER_MONITOR_ONLY=false."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return """  watchtower:
    image: nickfedor/watchtower:latest
    container_name: watchtower
    <<: *common-keys-core
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      DOCKER_API_VERSION: 1.44
      # Monitor-only: Watchtower reports new images but never restarts a
      # container. Set WATCHTOWER_MONITOR_ONLY=false in the .env to auto-update.
      WATCHTOWER_MONITOR_ONLY: ${WATCHTOWER_MONITOR_ONLY:-true}
      <<: *default-tz-puid-pgid
"""
