from src.apps.base_app import BaseApp
class BazarrApp(BaseApp):
    key = "bazarr"
    name = "Bazarr"
    port = 6767
    category = "subs"
    description = "Companion to Sonarr and Radarr that automatically manages and downloads subtitles for your media collection."
    stack_group = "media-pvr"
    recommendations = []
    is_configurable = True
    has_widget = True
    config_model = None

    def get_compose_template(self) -> str:
        return """  bazarr:
    image: lscr.io/linuxserver/bazarr:1.5.1
    container_name: bazarr
    <<: *common-keys-apps
    volumes:
      - $DOCKERDIR/appdata/bazarr/config:/config
      - $DATADRIVE/movies:/movies
      - $DATADRIVE/tv:/tv
    ports:
      - ${BAZARR_PORT:-6767}:6767
    environment:
      <<: *default-tz-puid-pgid
"""

    def _ensure_english_defaults(self, api_url: str, headers: dict, rest_invoker) -> list:
        """Creates an "English" language profile and makes it the default for
        new series and movies. Check before create: an existing "English"
        profile is reused, a default the user already chose is left alone,
        and nothing is posted when everything is in place.

        Bazarr API (checked against the Bazarr source, not a published spec):
        GET system/languages, GET system/languages/profiles and GET
        system/settings read the state; POST system/settings takes FORM data
        (request.form), not JSON. `languages-enabled` REPLACES the enabled
        set and `languages-profiles` REPLACES the whole profile list, so both
        are sent with the existing entries included. No subtitle provider is
        touched (they need accounts and are left to the user)."""
        import json
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import record_failure

        try:
            languages = rest_invoker(f"{api_url}/system/languages", method="GET", headers=headers)
            profiles = rest_invoker(f"{api_url}/system/languages/profiles", method="GET", headers=headers)
            current = rest_invoker(f"{api_url}/system/settings", method="GET", headers=headers)
        except Exception as e:
            write_log(f"Bazarr: could not read languages/profiles/settings: {str(e)}", level="WARN")
            record_failure(f"Bazarr: could not read its language settings to set the English default profile ({str(e)})")
            return []
        if not isinstance(languages, list) or not isinstance(profiles, list) or not isinstance(current, dict):
            record_failure("Bazarr: unexpected reply while reading its language settings; English default profile not set")
            return []

        enabled = [l.get("code2") for l in languages if isinstance(l, dict) and l.get("enabled") and l.get("code2")]
        profiles = [p for p in profiles if isinstance(p, dict)]
        english = next((p for p in profiles if str(p.get("name", "")).strip().lower() == "english"), None)
        general = current.get("general") if isinstance(current.get("general"), dict) else {}

        def _chosen(profile_key: str) -> bool:
            # A default profile that is configured counts as the user's choice
            # even when its switch is off: a default the user turned off is
            # not re-enabled. Only an unset profile gets the English default.
            return str(general.get(profile_key, "")).strip() not in ("", "None", "null")

        form = []
        created = english is None
        if created:
            if "en" not in enabled:
                enabled.append("en")
                form.extend(("languages-enabled", code) for code in enabled)
            english = {
                "profileId": max([int(p.get("profileId", 0)) for p in profiles] + [0]) + 1,
                "name": "English",
                "cutoff": None,
                "items": [{"id": 1, "language": "en", "audio_exclude": "False",
                           "audio_only_include": "False", "hi": "False", "forced": "False"}],
                "mustContain": [],
                "mustNotContain": [],
                "originalFormat": False,
                "tag": None,
            }
            form.append(("languages-profiles", json.dumps(profiles + [english])))
        profile_id = str(english["profileId"])

        results = []
        for label, enabled_key, profile_key in (
            ("series", "serie_default_enabled", "serie_default_profile"),
            ("movies", "movie_default_enabled", "movie_default_profile"),
        ):
            if _chosen(profile_key):
                continue
            form.append((f"settings-general-{enabled_key}", "true"))
            form.append((f"settings-general-{profile_key}", profile_id))
            results.append(f"Set the English subtitle profile as the Bazarr default for {label}")

        if not form:
            write_log("Bazarr: English profile and defaults already in place; nothing to do.", level="DEBUG")
            return []
        if created:
            results.insert(0, "Created the English subtitle profile in Bazarr")
        try:
            rest_invoker(f"{api_url}/system/settings", method="POST", headers=headers, form_payload=form)
        except Exception as e:
            write_log(f"Bazarr: failed to save the English default profile: {str(e)}", level="WARN")
            record_failure(f"Bazarr: could not set the English default subtitle profile ({str(e)})")
            return []
        return results

    def _link_arr(self, app_key: str, label: str, arr_key: str, api_url: str, headers: dict, rest_invoker) -> list:
        """Connects Bazarr to Sonarr or Radarr through POST system/settings.

        Bazarr has no per-service endpoint (the old /api/settings/sonarr does
        not exist). Its settings form (checked against the Bazarr source,
        config.py save_settings) uses the keys settings-general-use_<app> and
        settings-<app>-ip / port / apikey / base_url / ssl, with
        true/false for booleans. Check before write: nothing is posted when
        Bazarr already holds these values. A link the user made themselves
        (use_<app> on and pointing at another host) is never overwritten:
        only an unconfigured link, or one that already points at our
        container (to fix the port or key), is written."""
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import record_failure
        from src.apps.internal_ports import internal_port

        write_log(f"Linking {label} to Bazarr...")
        wanted = {"ip": app_key, "port": internal_port(app_key), "apikey": arr_key, "base_url": "/", "ssl": False}
        try:
            current = rest_invoker(f"{api_url}/system/settings", method="GET", headers=headers)
        except Exception as e:
            write_log(f"Bazarr: could not read its settings to link {label}: {str(e)}", level="WARN")
            record_failure(f"Bazarr: could not read its settings to link {label} ({str(e)})")
            return []
        if not isinstance(current, dict):
            record_failure(f"Bazarr: unexpected reply while reading its settings; {label} not linked")
            return []
        general = current.get("general") if isinstance(current.get("general"), dict) else {}
        have = current.get(app_key) if isinstance(current.get(app_key), dict) else {}

        def _same(key: str) -> bool:
            if key == "base_url":  # Bazarr stores "" and "/" alike
                return str(have.get(key, "")).strip("/") == ""
            if key == "ssl":
                return str(have.get(key)).strip().lower() == "false"
            return str(have.get(key)).strip() == str(wanted[key])

        use = general.get(f"use_{app_key}")
        in_use = use is True or str(use).strip().lower() == "true"
        if in_use and str(have.get("ip", "")).strip().lower() != app_key:
            write_log(f"Bazarr: {label} is already set up by you (host {have.get('ip')}); leaving it as it is.", level="INFO")
            return []
        if in_use and all(_same(k) for k in wanted):
            write_log(f"Bazarr: {label} is already linked; nothing to do.", level="DEBUG")
            return []

        form = [(f"settings-general-use_{app_key}", "true")]
        for key, value in wanted.items():
            form.append((f"settings-{app_key}-{key}", str(value).lower() if isinstance(value, bool) else str(value)))
        try:
            rest_invoker(f"{api_url}/system/settings", method="POST", headers=headers, form_payload=form)
        except Exception as e:
            write_log(f"Failed to link {label} to Bazarr: {str(e)}", level="WARN")
            record_failure(f"Bazarr: could not link {label} ({str(e)})")
            return []
        return [f"Connected {label} to Bazarr"]

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        from src.utils.logger import write_log
        import os
        results = []
        if self.key in keys:
            b_key = keys[self.key]
            b_headers = {"X-Api-Key": b_key}
            
            env_port = os.getenv("BAZARR_PORT")
            bazarr_port = int(env_port) if (env_port and env_port.isdigit()) else self.port
            bazarr_api_url = f"http://localhost:{bazarr_port}/api"

            # Before linking Sonarr/Radarr, so the first sync already imports
            # series and movies with the default profile.
            results.extend(self._ensure_english_defaults(bazarr_api_url, b_headers, rest_invoker))

            for app_key, label in (("sonarr", "Sonarr"), ("radarr", "Radarr")):
                if app_key in keys:
                    results.extend(self._link_arr(app_key, label, keys[app_key], bazarr_api_url, b_headers, rest_invoker))

        return results
