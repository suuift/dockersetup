from src.apps.base_app import BaseApp
class SeerrApp(BaseApp):
    key = "seerr"
    name = "Seerr"
    port = 5055
    category = "requests"
    description = "Unified request management and media discovery dashboard for your Plex or Jellyfin ecosystem."
    stack_group = "media-server"
    recommendations = []
    is_configurable = False
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  seerr:
    image: ghcr.io/seerr-team/seerr:latest
    container_name: seerr
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/seerr/config:/config
    ports:
      - ${SEERR_PORT:-5055}:5055
    environment:
      <<: *default-tz-puid-pgid
"""

    @staticmethod
    def _first_signin_steps(selected: list) -> str:
        """Action Needed text (kept recognisable by verify_deploy's
        "requires first sign-in" marker) with the exact steps for the media
        server(s) that are selected."""
        steps = []
        if "plex" in selected:
            steps.append("Plex: put your Plex token in .env as PLEX_TOKEN and re-run DockerSetup, or open "
                         "http://localhost:5055, choose 'Sign in with Plex' and sign in")
        if "jellyfin" in selected:
            steps.append("Jellyfin: open http://localhost:5055, choose 'Use your Jellyfin account', enter "
                         "server 'jellyfin' port 8096 and sign in as the Jellyfin admin "
                         "(HTTP_USERNAME / HTTP_PASSWORD from .env)")
        if not steps:
            steps.append("open http://localhost:5055 and sign in with your Plex or Jellyfin account")
        return ("Seerr: requires first sign-in before Sonarr/Radarr can be auto-linked. "
                + " | ".join(steps) + ". Then re-run DockerSetup to link Sonarr/Radarr.")

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import resolve_quality_profile_id, resolve_port, record_failure
        from src.apps.internal_ports import internal_port
        from src.utils.state import get_metadata
        import os

        results = []
        base_url = "http://localhost:5055/api/v1"
        metadata = get_metadata()
        selected = metadata.get("selected_services", [])

        # --- 1. Complete first-run initialization if needed ---
        try:
            status = rest_invoker(f"{base_url}/status", method="GET")
            initialized = bool(isinstance(status, dict) and status.get("version"))
        except Exception:
            initialized = False

        # POST /settings/initialize (ends the browser setup wizard) needs an
        # admin session or API key, so it is called after the sign-in below.

        # --- 2. Media server backend: Plex takes precedence, else Jellyfin.
        # Seerr's /settings/* endpoints require an authenticated session, and
        # the shared rest_invoker creates a fresh session per call (cookies
        # are dropped). Authenticate once on a persistent session here, pull
        # Seerr's own API key from /settings/main, and use X-Api-Key for all
        # subsequent calls.
        import requests
        media_linked = False
        seerr_headers = None
        session = requests.Session()

        def _authenticated_api_key() -> str:
            res = session.get(f"{base_url}/settings/main", timeout=10, verify=False)
            res.raise_for_status()
            return res.json().get("apiKey")

        def _hostname_already_configured(res) -> bool:
            try:
                return "hostname already configured" in str(res.json().get("error", "")).lower()
            except Exception:
                return False

        if "plex" in selected:
            plex_token = os.getenv("PLEX_TOKEN")
            if plex_token and plex_token.strip():
                try:
                    res = session.post(f"{base_url}/auth/plex", json={"authToken": plex_token.strip()}, timeout=15, verify=False)
                    res.raise_for_status()
                    seerr_headers = {"X-Api-Key": _authenticated_api_key()}
                    rest_invoker(f"{base_url}/settings/plex", method="POST",
                                 json_payload={"ip": "plex", "port": 32400, "useSsl": False},
                                 headers=seerr_headers)
                    results.append("Linked Seerr to Plex media server")
                    media_linked = True
                except Exception as e:
                    write_log(f"Seerr: failed to link Plex: {str(e)}", level="WARN")
                    record_failure(f"Seerr -> Plex: link failed ({str(e)})")
            else:
                write_log("Seerr: Plex selected but no PLEX_TOKEN available yet.", level="DEBUG")

        if not media_linked and "jellyfin" in selected:
            jf_user = os.getenv("JELLYFIN_USERNAME") or os.getenv("HTTP_USERNAME") or "admin"
            jf_pass = os.getenv("JELLYFIN_PASSWORD") or os.getenv("HTTP_PASSWORD") or ""
            if jf_pass:
                try:
                    # Jellyfin login is disabled until Jellyfin is declared as
                    # the media server (500: "Jellyfin login is disabled").
                    try:
                        session.post(f"{base_url}/settings/jellyfin", json={
                            "hostname": "jellyfin",
                            "port": 8096,
                            "useSsl": False,
                        }, timeout=15, verify=False)
                    except Exception:
                        pass
                    login = {
                        "username": jf_user,
                        "password": jf_pass,
                        "hostname": "jellyfin",
                        "port": 8096,
                        "useSsl": False,
                        "email": f"{jf_user}@local.host",
                        "serverType": 2,
                    }
                    res = session.post(f"{base_url}/auth/jellyfin", json=login, timeout=15, verify=False)
                    if res.status_code >= 400 and _hostname_already_configured(res):
                        # Re-run: Seerr already stores the Jellyfin host and
                        # rejects a login that sends it again.
                        for field in ("hostname", "port", "useSsl"):
                            login.pop(field)
                        res = session.post(f"{base_url}/auth/jellyfin", json=login, timeout=15, verify=False)
                    res.raise_for_status()
                    seerr_headers = {"X-Api-Key": _authenticated_api_key()}
                    results.append("Linked Seerr to Jellyfin media server")
                    media_linked = True
                except Exception as e:
                    write_log(f"Seerr: failed to link Jellyfin: {str(e)}", level="WARN")
                    # A 500/"login is disabled" means Seerr is locked to a
                    # different media-server mode until first sign-in - the
                    # action-needed fallback below covers it; only record
                    # other errors as real failures.
                    if "500" not in str(e) and "login is disabled" not in str(e).lower():
                        record_failure(f"Seerr -> Jellyfin: link failed ({str(e)})")
            else:
                write_log("Seerr: Jellyfin selected but no credentials available yet.", level="DEBUG")

        if not seerr_headers:
            # Without a media-server sign-in Seerr's settings API is
            # unreachable - a documented first-run step, not a failure.
            record_failure(self._first_signin_steps(selected))
            return results

        # Mark Seerr as set up so the browser opens the dashboard, not the
        # setup wizard. Needs the admin session/API key from the sign-in above.
        try:
            rest_invoker(f"{base_url}/settings/initialize", method="POST", headers=seerr_headers)
        except Exception as e:
            write_log(f"Seerr: initialize call failed: {str(e)}", level="WARN")

        # --- 3. Link Sonarr/Radarr with resolved quality profiles ---
        for app in ["sonarr", "radarr"]:
            if app not in keys:
                continue
            # resolve_port() is only correct for the localhost API calls Seerr's
            # own stitching makes from the host; the payload below is consumed
            # by Seerr over the Docker network and must use the fixed internal port.
            arr_port = resolve_port(app, 7878 if app == "radarr" else 8989)
            arr_base_url = f"http://localhost:{arr_port}/api/v3"
            arr_internal_port = internal_port(app, 7878 if app == "radarr" else 8989)
            arr_headers = {"X-Api-Key": keys[app]}
            quality_profile_id = resolve_quality_profile_id(arr_base_url, arr_headers, rest_invoker)

            endpoint = "settings/radarr" if app == "radarr" else "settings/sonarr"
            settings_name = f"{app.upper()} (Auto)"

            try:
                existing = rest_invoker(f"{base_url}/{endpoint}", method="GET", headers=seerr_headers)
                if isinstance(existing, list) and any(
                    isinstance(item, dict) and item.get("name", "").lower() == settings_name.lower() for item in existing
                ):
                    write_log(f"Seerr already linked to {app}; skipping.", level="DEBUG")
                    continue
            except Exception as e:
                write_log(f"Seerr: could not list existing {app} servers: {str(e)}", level="DEBUG")

            active_dir = "/movies" if app == "radarr" else "/tv"
            payload = {
                "name": settings_name,
                "hostname": app,
                "port": arr_internal_port,
                "apiKey": keys[app],
                "useSsl": False,
                "isDefault": True,
                "activeProfileId": quality_profile_id,
                "activeDirectory": active_dir,
            }
            if app == "sonarr":
                payload["activeLanguageProfileId"] = 1

            try:
                rest_invoker(f"{base_url}/{endpoint}", method="POST", json_payload=payload, headers=seerr_headers)
                results.append(f"Linked {app} to Seerr")
            except Exception as e:
                write_log(f"Failed to link {app} to Seerr: {str(e)}", level="WARN")
                record_failure(f"Seerr -> {app}: link failed ({str(e)})")

        return results
