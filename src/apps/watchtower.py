from src.apps.base_app import BaseApp
class WatchtowerApp(BaseApp):
    key = "watchtower"
    name = "Watchtower"
    port = 0
    category = "none"
    description = "Checks your running containers for new Docker image versions once a day (04:17 in your timezone), updates them automatically and removes the old images. It only touches the containers this setup created, and leaves databases and other containers that need a manual upgrade alone. Set WATCHTOWER_MONITOR_ONLY=true in the .env to only report new versions."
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
      # Auto-update: once a day at 04:17 (TZ), update the containers and remove
      # the old images. Databases and other containers that need a manual
      # upgrade carry the com.centurylinklabs.watchtower.enable=false label.
      # Set WATCHTOWER_MONITOR_ONLY=true in the .env to only report new images.
      # WATCHTOWER_SCHEDULE is a 6-field cron (seconds first), evaluated in TZ;
      # minute 17 avoids the empty registry buckets at the top of the hour.
      WATCHTOWER_MONITOR_ONLY: ${WATCHTOWER_MONITOR_ONLY:-false}
      WATCHTOWER_CLEANUP: "true"
      # Only containers labelled com.centurylinklabs.watchtower.enable=true are
      # updated; dockersetup labels every container it generates, so your other
      # containers on this Docker host are never touched.
      WATCHTOWER_LABEL_ENABLE: "true"
      WATCHTOWER_SCHEDULE: "${WATCHTOWER_SCHEDULE:-0 17 4 * * *}"
      <<: *default-tz-puid-pgid
"""
