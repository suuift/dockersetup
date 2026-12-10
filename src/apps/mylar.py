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

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        """Writes Mylar's download clients and API key into its config.ini (mylar/config.py of mylar3;
        the container is stopped around the edit because Mylar rewrites the whole file on every
        settings save). Only values still unset are filled, never a client the user picked; a link the
        user removed stays removed (--relink). The API key (needed by Prowlarr's Mylar application)
        is generated here when Prowlarr is selected and none exists, and published in `keys`."""
        import secrets
        from src.apps.internal_ports import internal_port
        from src.apps.stitch_helpers import (
            LEGACY_QBIT_DEFAULT_PASSWORD, _docker_lifecycle, link_left_alone, record_failure, record_link,
            resolve_port, wait_for_service_quietly,
        )
        from src.utils.logger import write_log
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
        try:
            with open(ini, "r", encoding="utf-8", newline="") as f:
                raw = f.read()
        except OSError as e:
            record_failure(f"mylar: could not read its config.ini ({str(e)})")
            return results
        nl = "\r\n" if "\r\n" in raw else "\n"
        lines = raw.split(nl)
        original = list(lines)

        if str(self._get(lines, "General", "encrypt_passwords")).lower() == "true":
            write_log("Mylar encrypts its passwords and keys; leaving config.ini as it is.", level="INFO")
            return results

        pending, notes = [], []  # links and report lines, recorded once the file is written

        api_key = self._get(lines, "API", "api_key")
        if not api_key and want_api:
            api_key = secrets.token_hex(16)
            lines = self._set(lines, "API", "api_key", api_key)
            lines = self._set(lines, "API", "api_enabled", "True")
            notes.append("Generated a Mylar API key (for the Prowlarr application)")

        if qbit:
            link = f"mylar->{qbit[1]}"
            host = f"http://{qbit[0]}:{internal_port('qbittorrent', 8081)}"
            current_host = self._get(lines, "qBittorrent", "qbittorrent_host")
            if current_host and current_host.rstrip("/") == host:
                record_link(link)
            elif current_host or self._get(lines, "Client", "torrent_downloader") not in (None, "0"):
                write_log("Mylar already has its own torrent client set; leaving it.", level="DEBUG")
            elif not link_left_alone(link, results):
                user = os.getenv("HTTP_USERNAME", "admin")
                login = self._qbit_login(qbit[1], [(user, os.getenv("HTTP_PASSWORD", "")),
                                                   ("admin", LEGACY_QBIT_DEFAULT_PASSWORD)])
                if login is None:
                    record_failure("mylar: could not log in to qBittorrent with HTTP_USERNAME / HTTP_PASSWORD, so "
                                   "the torrent client was not set in Mylar (Settings > Download Settings)")
                else:
                    for section, key, value in (("qBittorrent", "qbittorrent_host", host),
                                                ("qBittorrent", "qbittorrent_username", login[0]),
                                                ("qBittorrent", "qbittorrent_password", login[1]),
                                                ("Client", "torrent_downloader", "5"),
                                                ("Torrents", "enable_torrents", "True")):
                        lines = self._set(lines, section, key, value)
                    pending.append(link)
                    notes.append("Set qBittorrent as Mylar's torrent client")

        if sab_key:
            link = "mylar->sabnzbd"
            host = f"http://sabnzbd:{internal_port('sabnzbd', 8080)}"
            current_host = self._get(lines, "SABnzbd", "sab_host")
            if current_host and current_host.rstrip("/") == host:
                record_link(link)
            elif current_host or self._get(lines, "Client", "nzb_downloader") not in (None, "3"):
                write_log("Mylar already has its own usenet client set; leaving it.", level="DEBUG")
            elif not link_left_alone(link, results):
                for section, key, value in (("SABnzbd", "sab_host", host), ("SABnzbd", "sab_apikey", sab_key),
                                            ("Client", "nzb_downloader", "0")):
                    lines = self._set(lines, section, key, value)
                pending.append(link)
                notes.append("Set SABnzbd as Mylar's usenet client")

        if lines != original:
            if not _docker_lifecycle("stop", self.key):
                record_failure("mylar: could not stop its container to update config.ini, so nothing was changed")
                return results
            written = False
            try:
                tmp = ini + ".dockersetup.tmp"
                with open(tmp, "w", encoding="utf-8", newline="") as f:
                    f.write(nl.join(lines))
                os.replace(tmp, ini)
                written = True
            except OSError as e:
                record_failure(f"mylar: could not write its config.ini ({str(e)})")
            finally:
                started = _docker_lifecycle("start", self.key)
            if not started:
                record_failure("mylar: its container did not start again after the config.ini update")
            if not written:
                return results
            results.extend(notes)
            for link in pending:
                record_link(link)
            wait_for_service_quietly(self.key, resolve_port(self.key, self.port))
        if api_key:
            keys[self.key] = api_key
        return results
