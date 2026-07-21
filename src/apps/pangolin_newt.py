from pydantic import BaseModel
from src.apps.base_app import BaseApp

class PangolinNewtConfig(BaseModel):
    pangolin_endpoint: str = "https://your-domain.com"
    newt_id: str = ""
    newt_secret: str = ""

class PangolinNewtApp(BaseApp):
    key = "pangolin-newt"
    name = "Pangolin & Newt"
    port = 443
    category = "tools"
    description = "Identity-based remote access platform (Pangolin server) with local tunnel (Newt) for secure exposure."
    stack_group = "networking"
    recommendations = []
    is_configurable = True
    has_widget = False
    config_model = PangolinNewtConfig

    def get_compose_template(self) -> str:
        return """  pangolin:
    image: fosrl/pangolin:latest
    container_name: pangolin
    <<: *common-keys-apps
    ports:
      - 80:80/tcp
      - ${PANGOLIN_NEWT_PORT:-443}:443/tcp
    volumes:
      - ${DEPLOY_DIR}/appdata/pangolin:/data

  newt:
    image: fosrl/newt:latest
    container_name: newt
    <<: *common-keys-apps
    environment:
      - PANGOLIN_ENDPOINT=${PANGOLIN_ENDPOINT}
      - NEWT_ID=${NEWT_ID}
      - NEWT_SECRET=${NEWT_SECRET}
      - DOCKER_SOCKET=/var/run/docker.sock
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
"""
