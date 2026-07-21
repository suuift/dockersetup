from src.apps.base_app import BaseApp

class TriliumApp(BaseApp):
    key = "trilium"
    name = "TriliumNext Notes"
    port = 8091
    category = "tools"
    description = "Hierarchical note-taking application designed for constructing large personal knowledge bases (TriliumNext, the maintained fork of Trilium Notes)."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  trilium:
    image: triliumnext/trilium:latest
    container_name: trilium
    <<: *common-keys-apps
    volumes:
      - {self.get_appdata_dir()}:/home/node/trilium-data
    ports:
      - ${{TRILIUM_PORT:-8091}}:8080
"""
