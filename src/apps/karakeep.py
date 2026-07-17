from src.apps.base_app import BaseApp

class KarakeepApp(BaseApp):
    key = "karakeep"
    name = "Karakeep"
    port = 3011
    category = "productivity"
    description = "Self-hostable bookmark-everything app with full-text search and AI-based auto-tagging (includes Meilisearch and headless Chrome companions)."
    stack_group = "productivity"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  karakeep:
    image: ghcr.io/karakeep-app/karakeep:latest
    container_name: karakeep
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
      - NEXTAUTH_SECRET=${{KARAKEEP_NEXTAUTH_SECRET}}
      - NEXTAUTH_URL=http://localhost:${{KARAKEEP_PORT:-3011}}
      - MEILI_ADDR=http://karakeep-meilisearch:7700
      - MEILI_MASTER_KEY=${{KARAKEEP_MEILI_KEY}}
      - BROWSER_WEB_URL=http://karakeep-chrome:9222
      - DATA_DIR=/data
    volumes:
      - {self.get_appdata_dir()}:/data
    ports:
      - ${{KARAKEEP_PORT:-3011}}:3000
    depends_on:
      - karakeep-chrome
      - karakeep-meilisearch
  karakeep-chrome:
    image: gcr.io/zenika-hub/alpine-chrome:latest
    container_name: karakeep-chrome
    <<: *common-keys-apps
    command:
      - --no-sandbox
      - --disable-gpu
      - --disable-dev-shm-usage
      - --remote-debugging-address=0.0.0.0
      - --remote-debugging-port=9222
      - --hide-scrollbars
  karakeep-meilisearch:
    image: getmeili/meilisearch:v1.41.0
    container_name: karakeep-meilisearch
    <<: *common-keys-apps
    environment:
      - MEILI_NO_ANALYTICS=true
      - MEILI_MASTER_KEY=${{KARAKEEP_MEILI_KEY}}
    volumes:
      - {self.get_appdata_dir()}-meilisearch:/meili_data
"""
