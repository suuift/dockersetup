from src.apps.base_app import BaseApp

class CleanuparrApp(BaseApp):
    key = "cleanuparr"
    name = "Cleanuparr"
    port = 11011
    category = "downloads"
    description = "Automatically removes stalled, blocked, or malicious downloads and cross-seeds from your download client and *arrs."
    stack_group = "downloaders"
    recommendations = ['sonarr', 'radarr', 'qbittorrent']
    is_configurable = False
    has_widget = False
    config_model = None

    def get_compose_template(self) -> str:
        return f"""  cleanuparr:
    image: ghcr.io/cleanuparr/cleanuparr:latest
    container_name: cleanuparr
    <<: *common-keys-apps
    environment:
      - PORT=11011
      - PUID=$PUID
      - PGID=$PGID
      - TZ=$TZ
    volumes:
      - {self.get_appdata_dir()}:/config
    ports:
      - ${{CLEANUPARR_PORT:-11011}}:11011
"""

    # Instance "version" values are the ones Cleanuparr's own UI offers (arr-app-meta.ts, v2.11.3).
    _ARR_VERSIONS = (("sonarr", "Sonarr", 8989, 4), ("radarr", "Radarr", 7878, 6), ("lidarr", "Lidarr", 8686, 3))

    @staticmethod
    def _field(data, *names):
        """Value of the first key of `data` matching a name, ignoring case (the API is camelCase)."""
        if isinstance(data, dict):
            lowered = {str(k).lower(): v for k, v in data.items()}
            for name in names:
                if name.lower() in lowered:
                    return lowered[name.lower()]
        return None

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        """Cleanuparr v2 keeps its settings in a database, not in a config file, so the links are made
        through its REST API (code/backend/Cleanuparr.Api/Features/{Auth,Arr,DownloadClient}, v2.11.3).
        A first start has no account: HTTP_USERNAME / HTTP_PASSWORD create one (2FA is skipped, as the
        setup wizard allows; it can be switched on in the account settings). Entries that exist are left
        alone; a link the user deleted stays deleted (--relink creates it again)."""
        import os
        import requests
        from src.apps.internal_ports import internal_port
        from src.apps.stitch_helpers import (
            link_left_alone, record_failure, record_link, resolve_port, wait_for_service_quietly,
        )
        from src.utils.logger import write_log
        from src.utils.redaction import redact_secrets
        from src.utils.state import get_metadata

        results = []
        selected = get_metadata().get("selected_services", [])
        qbit = next((c for c in (("qbit", "qbittorrent"), ("qbit-vpn", "qbittorrent-vpn")) if c[1] in selected), None)
        arrs = [row for row in self._ARR_VERSIONS if keys.get(row[0])]
        if qbit is None and not arrs:
            return results

        username = os.getenv("HTTP_USERNAME", "admin")
        password = os.getenv("HTTP_PASSWORD", "")
        if len(password) < 8 or not 3 <= len(username) <= 50:
            record_failure("cleanuparr: needs HTTP_USERNAME (3-50 characters) and HTTP_PASSWORD (at least 8) to "
                           "create its account, so it was not linked. Set them in .env and run DockerSetup "
                           "again, or add the download client and *arr apps in Cleanuparr.")
            return results

        port = resolve_port("cleanuparr", self.port)
        base = f"http://localhost:{port}/api"
        wait_for_service_quietly("cleanuparr", port)
        token = None
        try:
            session = requests.Session()
            status = session.get(f"{base}/auth/status", timeout=10).json()
            if not self._field(status, "setupCompleted"):
                res = session.post(f"{base}/auth/setup/account",
                                   json={"username": username, "password": password}, timeout=10)
                if res.status_code == 409:
                    # An account exists but its setup was never completed: it is not ours to finish.
                    record_failure("cleanuparr: its account setup is not finished and an account already exists, so "
                                   "it was not linked. Open Cleanuparr, finish its setup, then add the download "
                                   "client and *arr apps in its settings.")
                    return results
                if res.status_code >= 400:
                    raise RuntimeError(f"setup/account answered {res.status_code}")
                res = session.post(f"{base}/auth/setup/complete", json={}, timeout=10)
                if res.status_code >= 400 and res.status_code != 409:
                    raise RuntimeError(f"setup/complete answered {res.status_code}")
                results.append("Created the Cleanuparr account from HTTP_USERNAME / HTTP_PASSWORD")
            login = session.post(f"{base}/auth/login", json={"username": username, "password": password}, timeout=10)
            if login.status_code < 400:
                body = login.json()
                if self._field(body, "requiresTwoFactor"):
                    record_failure("cleanuparr: its account uses two-factor login, so it was not linked. Add the "
                                   "download client and *arr apps in Cleanuparr yourself.")
                    return results
                token = self._field(self._field(body, "tokens"), "accessToken")
        except Exception as e:
            record_failure(f"cleanuparr: could not reach its API ({redact_secrets(str(e))})")
            return results
        if not token:
            record_failure("cleanuparr: an account with other credentials already exists, so it was not linked. "
                           "Log in to Cleanuparr and add the download client and *arr apps in its settings.")
            return results

        headers = {"Authorization": f"Bearer {token}"}

        def _create(label, link, list_url, finder, create_url, payload, test_url, test_payload):
            try:
                existing = rest_invoker(list_url, method="GET", headers=headers)
            except Exception as e:
                record_failure(f"cleanuparr: could not read its {label} list ({redact_secrets(str(e))})")
                return
            if finder(existing):
                record_link(link)
                return
            if link_left_alone(link, results):
                return
            try:
                rest_invoker(test_url, method="POST", json_payload=test_payload, headers=headers)
            except Exception as e:
                record_failure(f"cleanuparr -> {label}: connectivity test failed, not added ({redact_secrets(str(e))})")
                return
            try:
                rest_invoker(create_url, method="POST", json_payload=payload, headers=headers)
                results.append(f"Connected Cleanuparr to {label}")
                record_link(link)
            except Exception as e:
                write_log(f"Cleanuparr: failed to add {label}: {redact_secrets(str(e))}", level="WARN")
                record_failure(f"cleanuparr -> {label}: link failed ({redact_secrets(str(e))})")

        if qbit is not None:
            host = f"http://{qbit[0]}:{internal_port('qbittorrent', 8081)}"
            client = {"enabled": True, "name": "qBittorrent", "typeName": "qBittorrent", "host": host,
                      "username": username, "password": password}

            def _has_client(listing):
                clients = self._field(listing, "clients") or []
                return any(isinstance(c, dict) and (
                    str(c.get("name", "")).lower() == "qbittorrent"
                    or (str(c.get("typeName", "")).lower() == "qbittorrent" and qbit[0] in str(c.get("host", ""))))
                    for c in clients)

            dc = f"{base}/configuration/download_client"
            _create("qBittorrent", f"cleanuparr->{qbit[1]}", dc, _has_client, dc, client, f"{dc}/test", client)

        for app, name, default_port, version in arrs:
            url = f"http://{app}:{internal_port(app, default_port)}"
            instance = {"enabled": True, "name": name, "url": url, "apiKey": keys[app], "version": version}

            def _has_instance(config, app=app):
                instances = self._field(config, "instances") or []
                return any(isinstance(i, dict) and (str(i.get("name", "")).lower() == app
                                                    or f"//{app}:" in str(i.get("url", ""))) for i in instances)

            _create(name, f"cleanuparr->{app}", f"{base}/configuration/{app}", _has_instance,
                    f"{base}/configuration/{app}/instances", instance, f"{base}/configuration/{app}/instances/test",
                    {"url": url, "apiKey": keys[app], "version": version})
        return results
