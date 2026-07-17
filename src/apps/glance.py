from src.apps.base_app import BaseApp

class GlanceApp(BaseApp):
    key = "glance"
    name = "Glance"
    port = 8078
    category = "networking"
    description = "Fast, self-hosted dashboard that puts your feeds and widgets in one place."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None
    exclusivity_group = None

    def get_compose_template(self) -> str:
        return f"""  glance:
    image: glanceapp/glance:latest
    container_name: glance
    <<: *common-keys-apps
    environment:
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/app/config
    ports:
      - ${{GLANCE_PORT:-8078}}:8080
"""
