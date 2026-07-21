from src.apps.base_app import BaseApp
class MylarApp(BaseApp):
    key = "mylar"
    name = "Mylar"
    port = 8090
    category = "comics"
    description = "Automated comic book downloader that monitors for new issues and handles the download and organization process."
    stack_group = "media-pvr"
    recommendations = ['prowlarr', 'recyclarr', 'qbittorrent', 'sabnzbd']
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  mylar:
    image: lscr.io/linuxserver/mylar3:latest
    container_name: mylar
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/mylar/config:/config
      - $DATADRIVE/comics:/comics
      - $DATADRIVE/downloads:/downloads
    ports:
      - ${MYLAR_PORT:-8090}:8090
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.apps.stitch_helpers import stitch_arr_auth, resolve_port
        results = []
        if self.key in keys:
            api_key = keys[self.key]
            headers = {"X-Api-Key": api_key}
            port = resolve_port(self.key, self.port)
            base_url = f"http://localhost:{port}/api/v1"

            stitch_arr_auth(self.name, base_url, headers, rest_invoker, results)

            # NOTE: Mylar is intentionally excluded from the shared
            # link_download_client_to_pvrs() loop in stitch_helpers.py.
            # Its download-client API does not follow the *arr v3/v1
            # downloadclient shape closely enough to reuse safely; wiring it
            # up would need a Mylar-specific payload/endpoint. Left as a
            # follow-up rather than guessing at an untested payload shape.
        return results
