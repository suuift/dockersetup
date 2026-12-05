from src.apps.base_app import BaseApp

class GoDoxyApp(BaseApp):
    key = "godoxy"
    name = "GoDoxy Proxy"
    port = 0  # network_mode: host
    category = "tools"
    description = "High-performance reverse proxy and container orchestrator designed for self-hosters."
    stack_group = "networking"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return """  socket-proxy:
    container_name: socket-proxy
    image: ghcr.io/yusing/socket-proxy:latest
    <<: *common-keys-apps
    environment:
      - ALLOW_START=1
      - ALLOW_STOP=1
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    restart: unless-stopped

  godoxy:
    image: ghcr.io/yusing/godoxy:latest
    container_name: godoxy-proxy
    <<: *common-keys-apps
    restart: always
    network_mode: host
    depends_on:
      - socket-proxy
    volumes:
      - ${DEPLOY_DIR}/appdata/godoxy/config:/app/config
    environment:
      - DOCKER_HOST=tcp://127.0.0.1:2375
"""
