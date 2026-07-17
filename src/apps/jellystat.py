from src.apps.base_app import BaseApp

class JellystatApp(BaseApp):
    key = "jellystat"
    name = "Jellystat"
    port = 3831
    category = "media"
    description = "Free, open-source statistics and analytics application for Jellyfin."
    stack_group = "companion"
    recommendations = ['jellyfin']
    is_configurable = False
    has_widget = False
    config_model = None
    required_database_type = "postgres"

    def get_compose_template(self) -> str:
        return f"""  jellystat:
    image: cyfershepard/jellystat:latest
    container_name: jellystat
    <<: *common-keys-apps
    networks:
      - media-internal
    environment:
      - TZ=$TZ
      - POSTGRES_USER=postgres
      - POSTGRES_PASSWORD=$DB_PASS
      - POSTGRES_IP=postgresql
      - POSTGRES_PORT=5432
      - POSTGRES_DB=jellystat
      - JWT_SECRET=${{JELLYSTAT_JWT_SECRET}}
    volumes:
      - {self.get_appdata_dir()}:/app/backend/backup-data
    ports:
      - ${{JELLYSTAT_PORT:-3831}}:3000
"""
