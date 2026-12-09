from pydantic import BaseModel, Field
from src.apps.base_app import BaseApp

class NpmPlusConfig(BaseModel):
    BASE_DOMAIN: str = Field(default="local.host", description="Base Domain (e.g. example.com)")

class NpmPlusGoaccessApp(BaseApp):
    key = "npm plus (+goaccess)"
    name = "Nginx Proxy Manager Plus"
    port = 81
    category = "proxy"
    description = "Enhanced Nginx Proxy Manager with built-in security features and GoAccess for real-time traffic analysis."
    stack_group = "core"
    recommendations = ['cloudflare-ddns', 'authelia', 'crowdsec']
    is_configurable = False
    has_widget = False
    config_model = NpmPlusConfig
    exclusivity_group = "reverse_proxy"

    def get_compose_template(self) -> str:
        from src.modules.network import network_ip
        return """  npm-plus:
    <<: *common-keys-core
    container_name: npmplus
    image: 'zoeyvid/npmplus:latest'
    networks:
      npm_proxy:
        ipv4_address: __NPM_IP__
    ports:
      - '${NPM_HTTP_PORT:-80}:80'
      - '${NPM_HTTPS_PORT:-443}:443/tcp'
      - '${NPM_HTTPS_PORT:-443}:443/udp'
      - '${NPM_PLUS_PORT:-81}:81'
    volumes:
      - $DOCKERDIR/appdata/npm/data:/data
    environment:
      - TZ=$TZ
      - TRUST_CLOUDFLARE=false
      - CROWDSEC_ENABLED=$CROWDSEC_ENABLED
      - AUTH_REQUEST_CROWDSEC_UPSTREAM=http://crowdsec:8080
      - CROWDSEC_LAPI_KEY=$CROWDSEC_API_KEY
  goaccess:
    <<: *common-keys-apps
    image: xavierh/goaccess-for-nginxproxymanager:latest
    container_name: goaccess
    ports:
      - ${GOACCESS_PORT:-7880}:7880
    environment:
      - PUID=$PUID
      - PGID=$PGID
      - TZ=$TZ
    volumes:
      - $DOCKERDIR/appdata/npm/logs:/opt/log
      - $DOCKERDIR/appdata/goaccess/config:/config
""".replace("__NPM_IP__", network_ip("npm_proxy", 254))

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        import os
        from src.utils.logger import write_log, write_step
        from src.utils.state import set_env_var
        from src.apps.stitch_helpers import resolve_port, record_failure
        from src.apps.infra_helpers import get_home_domain, get_web_service_targets, slugify

        results = []
        env_path = os.path.join(deploy_dir, ".env")

        # npmplus ships with NO default account - the first user is created
        # unauthenticated via POST /api/users (verified in real-world
        # validation). Generate a strong admin password and persist it.
        admin_email = os.getenv("NPM_ADMIN_EMAIL", "").strip() or "admin@example.com"
        admin_password = os.getenv("NPM_ADMIN_PASSWORD", "").strip()
        if not admin_password:
            from src.modules.env_wizard import new_random_password
            admin_password = new_random_password()
        if not os.getenv("NPM_ADMIN_EMAIL"):
            set_env_var("NPM_ADMIN_EMAIL", admin_email, file_path=env_path)
            os.environ["NPM_ADMIN_EMAIL"] = admin_email
        if not os.getenv("NPM_ADMIN_PASSWORD"):
            set_env_var("NPM_ADMIN_PASSWORD", admin_password, file_path=env_path)
            os.environ["NPM_ADMIN_PASSWORD"] = admin_password

        port = resolve_port(self.key, self.port)
        # npmplus serves its admin API over HTTPS on 81 (rest_invoker skips
        # TLS verification for private addresses).
        base_url = f"https://localhost:{port}/api"

        # npmplus delivers the auth token as an httpOnly cookie (the JSON
        # body only contains "expires") - use one persistent session for
        # login and every subsequent API call.
        import requests
        session = requests.Session()

        def _api(path, method="GET", json_payload=None):
            res = session.request(method, f"{base_url}{path}", json=json_payload, timeout=15, verify=False)
            res.raise_for_status()
            try:
                return res.json()
            except Exception:
                return {}

        def _get_token():
            _api("/tokens", method="POST",
                 json_payload={"identity": admin_email, "secret": admin_password})
            return session.cookies.get("token") or "cookie-session"

        # Wait out the backend's startup window (502s while migrating/booting).
        import time as _time
        token = None
        auth_error = None
        deadline = _time.time() + (5 if os.getenv("TEST_MODE") == "true" else 120)
        while _time.time() < deadline:
            try:
                token = _get_token()
                auth_error = None
                break
            except Exception as e:
                auth_error = e
                if "502" not in str(e) and "503" not in str(e):
                    break
                _time.sleep(5)

        if token is None and auth_error is not None:
            # No account yet: create the first admin user (endpoint is open
            # while zero users exist); if a user DOES exist with a different
            # password, fall back to password-reset.js.
            write_log("npm plus: creating initial admin account...", level="INFO")
            try:
                try:
                    _api(
                        "/users",
                        method="POST",
                        json_payload={
                            "name": "Admin", "nickname": "Admin", "email": admin_email,
                            "roles": ["admin"], "is_disabled": False,
                            "auth": {"type": "password", "secret": admin_password},
                        },
                    )
                except Exception:
                    import subprocess
                    from src.utils.paths import get_clean_env
                    subprocess.run(
                        ["docker", "exec", "npmplus", "password-reset.js", admin_email, admin_password],
                        check=True, capture_output=True, timeout=60, env=get_clean_env()
                    )
                token = _get_token()
            except Exception as e:
                write_log(f"Failed to authenticate to npm plus API: {str(e)}", level="WARN")
                record_failure(
                    f"npm plus: could not authenticate to the admin API ({str(e)}); proxy hosts were not "
                    "created. Verify NPM_ADMIN_EMAIL / NPM_ADMIN_PASSWORD in .env match the account you "
                    "used to log in, then re-run auto-configuration."
                )
                return results

        if not token:
            record_failure("npm plus: authentication returned no token; proxy hosts were not created.")
            return results


        targets = get_web_service_targets()
        if not targets:
            return results

        try:
            existing = _api("/nginx/proxy-hosts")
        except Exception as e:
            write_log(f"Could not list existing npm plus proxy hosts: {str(e)}", level="DEBUG")
            existing = []

        existing_domains = set()
        if isinstance(existing, list):
            for item in existing:
                if isinstance(item, dict):
                    for d in item.get("domain_names", []):
                        existing_domains.add(str(d).lower())

        home_domain = get_home_domain()
        write_step("Configuring reverse-proxy hosts in npm plus...")
        for target in targets:
            domain = f"{slugify(target['key'])}.{home_domain}"
            if domain.lower() in existing_domains:
                write_log(f"npm plus already has a proxy host for {domain}; skipping.", level="DEBUG")
                continue

            # npmplus enforces a strict schema ("data must NOT have
            # additional properties") - keep the payload minimal.
            payload = {
                "domain_names": [domain],
                "forward_scheme": "http",
                "forward_host": target["container"],
                "forward_port": target["port"],
                "block_exploits": True,
                "allow_websocket_upgrade": True,
                "enabled": True,
            }
            try:
                _api("/nginx/proxy-hosts", method="POST", json_payload=payload)
                results.append(f"Created npm plus proxy host {domain} -> {target['container']}:{target['port']}")
            except Exception as e:
                write_log(f"Failed to create npm plus proxy host for {domain}: {str(e)}", level="WARN")
                record_failure(f"npm plus: failed to create proxy host {domain} ({str(e)})")

        return results
