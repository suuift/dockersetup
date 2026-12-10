import os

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

    @staticmethod
    def _ini_path(deploy_dir: str) -> str:
        # linuxserver/mylar3 runs Mylar with --datadir /config/mylar (its s6 svc-mylar3 run script)
        return os.path.join(deploy_dir, "appdata", "mylar", "config", "mylar", "config.ini")

    @staticmethod
    def _get(lines: list, section: str, key: str):
        """Value of `key` in `[section]` of a Mylar config.ini, None when absent or unset. Mylar
        writes an unset value as the text "None"."""
        current = None
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                current = stripped[1:-1].lower()
            elif current == section.lower() and "=" in stripped and not stripped.startswith(("#", ";")):
                name, _, value = stripped.partition("=")
                if name.strip().lower() == key.lower():
                    value = value.strip()
                    return None if value in ("", "None") else value
        return None

    @staticmethod
    def _set(lines: list, section: str, key: str, value: str) -> list:
        """`lines` with `key = value` in `[section]` (replaced, or added; the section is added at the
        end when missing). Every other line is kept as it is."""
        out, current, done = [], None, False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if current == section.lower() and not done:
                    out.append(f"{key} = {value}")
                    done = True
                current = stripped[1:-1].lower()
            elif (current == section.lower() and not done and "=" in stripped
                  and not stripped.startswith(("#", ";")) and stripped.partition("=")[0].strip().lower() == key.lower()):
                out.append(f"{key} = {value}")
                done = True
                continue
            out.append(line)
        if not done:
            if current == section.lower():
                out.append(f"{key} = {value}")
            else:
                out += [f"[{section}]", f"{key} = {value}"]
        return out

    @classmethod
    def _torrent_client_chosen(cls, lines: list) -> bool:
        """True when the user picked a torrent client in Mylar. mylar3 (mylar/config.py) defaults
        torrent_downloader to 0 (watch folder) and writes it into config.ini on the first start, so 0
        alone is the default and may be replaced; 0 together with a local_watchdir is a watch folder
        the user set up. Absent or unset: nothing chosen. Any other number is another client."""
        value = cls._get(lines, "Client", "torrent_downloader")
        if value is None:
            return False
        if value == "0":
            return cls._get(lines, "Watchdir", "local_watchdir") is not None
        return True

    @staticmethod
    def _qbit_login(client_key: str, candidates: list):
        """The (user, password) qBittorrent accepts, or None."""
        import requests
        from src.apps.stitch_helpers import resolve_port
        port = resolve_port(client_key, 8081)
        for user, password in candidates:
            try:
                res = requests.Session().post(f"http://localhost:{port}/api/v2/auth/login",
                                              data={"username": user, "password": password}, timeout=5, verify=False)
                if res.text.strip() == "Ok.":
                    return user, password
            except Exception:
                continue
        return None

    def _plan(self, raw: str, qbit, sab_key, want_api: bool) -> dict:
        """What config.ini (its text `raw`) should become, decided without touching anything: the
        new lines, and the links, report lines and failures to record once the file is written.
        Only values still unset are filled, never a client the user picked; a link the user
        removed stays removed (--relink). Called twice when the file has to change: once while
        Mylar runs (is there anything to do?) and once after it was stopped (what to write)."""
        import secrets
        from src.apps.internal_ports import internal_port
        from src.apps.stitch_helpers import LEGACY_QBIT_DEFAULT_PASSWORD, link_left_alone
        from src.utils.logger import write_log

        nl = "\r\n" if "\r\n" in raw else "\n"
        lines = raw.split(nl)
        plan = {"nl": nl, "lines": lines, "original": list(lines), "encrypted": False, "api_key": None,
                "pending": [], "notes": [], "results": [], "failures": [], "linked": []}

        if str(self._get(lines, "General", "encrypt_passwords")).lower() == "true":
            write_log("Mylar encrypts its passwords and keys; leaving config.ini as it is.", level="INFO")
            plan["encrypted"] = True
            return plan

        api_key = self._get(lines, "API", "api_key")
        if not api_key and want_api:
            api_key = secrets.token_hex(16)
            lines = self._set(lines, "API", "api_key", api_key)
            lines = self._set(lines, "API", "api_enabled", "True")
            plan["notes"].append("Generated a Mylar API key (for the Prowlarr application)")
        plan["api_key"] = api_key

        if qbit:
            link = f"mylar->{qbit[1]}"
            host = f"http://{qbit[0]}:{internal_port('qbittorrent', 8081)}"
            current_host = self._get(lines, "qBittorrent", "qbittorrent_host")
            if current_host and current_host.rstrip("/") == host:
                plan["linked"].append(link)
            elif current_host or self._torrent_client_chosen(lines):
                write_log("Mylar already has its own torrent client set; leaving it.", level="DEBUG")
            elif not link_left_alone(link, plan["results"]):
                user = os.getenv("HTTP_USERNAME", "admin")
                login = self._qbit_login(qbit[1], [(user, os.getenv("HTTP_PASSWORD", "")),
                                                   ("admin", LEGACY_QBIT_DEFAULT_PASSWORD)])
                if login is None:
                    plan["failures"].append(
                        "mylar: could not log in to qBittorrent with HTTP_USERNAME / HTTP_PASSWORD, so "
                        "the torrent client was not set in Mylar (Settings > Download Settings)")
                else:
                    for section, key, value in (("qBittorrent", "qbittorrent_host", host),
                                                ("qBittorrent", "qbittorrent_username", login[0]),
                                                ("qBittorrent", "qbittorrent_password", login[1]),
                                                ("Client", "torrent_downloader", "5"),
                                                ("Torrents", "enable_torrents", "True")):
                        lines = self._set(lines, section, key, value)
                    plan["pending"].append(link)
                    plan["notes"].append("Set qBittorrent as Mylar's torrent client")

        if sab_key:
            link = "mylar->sabnzbd"
            host = f"http://sabnzbd:{internal_port('sabnzbd', 8080)}"
            current_host = self._get(lines, "SABnzbd", "sab_host")
            if current_host and current_host.rstrip("/") == host:
                plan["linked"].append(link)
            elif current_host or self._get(lines, "Client", "nzb_downloader") not in (None, "3"):
                write_log("Mylar already has its own usenet client set; leaving it.", level="DEBUG")
            elif not link_left_alone(link, plan["results"]):
                for section, key, value in (("SABnzbd", "sab_host", host), ("SABnzbd", "sab_apikey", sab_key),
                                            ("Client", "nzb_downloader", "0")):
                    lines = self._set(lines, section, key, value)
                plan["pending"].append(link)
                plan["notes"].append("Set SABnzbd as Mylar's usenet client")

        plan["lines"] = lines
        return plan

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        """Writes Mylar's download clients and API key into its config.ini (mylar/config.py of mylar3).
        Mylar rewrites the whole file on every settings save, so a file read while it runs can be out of
        date by the time it is written: when something has to change, the container is stopped first and
        the file is read again, edited and written, then the container is started. A run with nothing to
        change leaves Mylar running. The API key (needed by Prowlarr's Mylar application) is generated
        here when Prowlarr is selected and none exists, and published in `keys`."""
        from src.apps.stitch_helpers import (
            _docker_lifecycle, record_failure, record_link, resolve_port, wait_for_service_quietly,
        )
        from src.utils.state import get_metadata

        results = []
        selected = get_metadata().get("selected_services", [])
        qbit = next((c for c in (("qbit", "qbittorrent"), ("qbit-vpn", "qbittorrent-vpn")) if c[1] in selected), None)
        sab_key = keys.get("sabnzbd") if "sabnzbd" in selected else None
        want_api = "prowlarr" in selected

        ini = self._ini_path(deploy_dir)
        wait_for_service_quietly(self.key, resolve_port(self.key, self.port))
        if not os.path.exists(ini):
            if qbit or sab_key or want_api:
                record_failure("mylar: its config.ini is not written yet, so its download clients and API key "
                               "were not set up")
            return results

        def read_ini() -> str:
            with open(ini, "r", encoding="utf-8", newline="") as f:
                return f.read()

        try:
            plan = self._plan(read_ini(), qbit, sab_key, want_api)
        except OSError as e:
            record_failure(f"mylar: could not read its config.ini ({str(e)})")
            return results
        if plan["encrypted"]:
            return results

        written = False
        if plan["lines"] != plan["original"]:
            if not _docker_lifecycle("stop", self.key):
                record_failure("mylar: could not stop its container to update config.ini, so nothing was changed")
                return results
            failed = False
            try:
                plan = self._plan(read_ini(), qbit, sab_key, want_api)  # what Mylar saved up to its stop
                if plan["lines"] != plan["original"] and not plan["encrypted"]:
                    tmp = ini + ".dockersetup.tmp"
                    with open(tmp, "w", encoding="utf-8", newline="") as f:
                        f.write(plan["nl"].join(plan["lines"]))
                    os.replace(tmp, ini)
                    written = True
            except OSError as e:
                failed = True
                record_failure(f"mylar: could not update its config.ini ({str(e)})")
            finally:
                started = _docker_lifecycle("start", self.key)
            if not started:
                record_failure("mylar: its container did not start again after the config.ini update")
            if failed or plan["encrypted"]:
                return results
            wait_for_service_quietly(self.key, resolve_port(self.key, self.port))

        for failure in plan["failures"]:
            record_failure(failure)
        results.extend(plan["results"])
        for link in plan["linked"]:
            record_link(link)
        if written:
            results.extend(plan["notes"])
            for link in plan["pending"]:
                record_link(link)
        if plan["api_key"]:
            keys[self.key] = plan["api_key"]
        return results
