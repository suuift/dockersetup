from src.apps.base_app import BaseApp

class PiholeApp(BaseApp):
    key = "pihole"
    name = "Pi-hole"
    port = 8081
    category = "networking"
    description = "Network-wide DNS tracker and ad-blocker sinkhole."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None
    exclusivity_group = "dns_resolver"

    def get_compose_template(self) -> str:
        return f"""  pihole:
    image: pihole/pihole:latest
    container_name: pihole
    labels:
      # Watchtower must not update this one blindly (manual major upgrades).
      - com.centurylinklabs.watchtower.enable=false
    <<: *common-keys-apps
    environment:
      - TZ=${{TZ}}
      - WEBPASSWORD=${{HTTP_PASSWORD}}
    volumes:
      - {self.get_appdata_dir()}/etc:/etc/pihole
      - {self.get_appdata_dir()}/dnsmasq:/etc/dnsmasq.d
    ports:
      - ${{PIHOLE_DNS_BIND:-0.0.0.0}}:53:53/tcp
      - ${{PIHOLE_DNS_BIND:-0.0.0.0}}:53:53/udp
      - ${{PIHOLE_PORT:-8081}}:80
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        import os
        from src.apps.stitch_helpers import record_failure
        from src.apps.infra_helpers import (
            get_home_domain, get_web_service_targets, get_host_lan_ip,
            is_reverse_proxy_selected, slugify, DNS_MARKER,
        )

        results = []
        # DNS records only make sense pointed at a reverse proxy that's
        # actually terminating these hostnames.
        if not is_reverse_proxy_selected():
            return results

        targets = get_web_service_targets()
        if not targets:
            return results

        home_domain = get_home_domain()
        host_ip = get_host_lan_ip()

        # custom.list is Pi-hole's plain hosts-style local DNS file (works
        # on both v5 and v6 FTL) - editing it directly avoids guessing which
        # API version/auth scheme the pinned image ships.
        etc_dir = os.path.join(deploy_dir, "appdata", "pihole", "etc")
        custom_list_path = os.path.join(etc_dir, "custom.list")

        existing_lines = []
        if os.path.exists(custom_list_path):
            try:
                with open(custom_list_path, "r", encoding="utf-8") as f:
                    existing_lines = f.readlines()
            except Exception as e:
                record_failure(f"pihole: could not read existing custom.list ({str(e)})")
                return results

        managed = {}
        other_lines = []
        for line in existing_lines:
            stripped = line.strip()
            if not stripped:
                continue
            if DNS_MARKER in stripped:
                parts = stripped.split()
                if len(parts) >= 2:
                    managed[parts[1].lower()] = parts[0]
                continue
            other_lines.append(line.rstrip("\n"))

        added = 0
        for target in targets:
            domain = f"{slugify(target['key'])}.{home_domain}".lower()
            if managed.get(domain) == host_ip:
                continue
            managed[domain] = host_ip
            added += 1

        new_lines = other_lines + [f"{ip} {domain} {DNS_MARKER}" for domain, ip in sorted(managed.items())]
        try:
            os.makedirs(etc_dir, exist_ok=True)
            with open(custom_list_path, "w", encoding="utf-8") as f:
                f.write("\n".join(new_lines) + ("\n" if new_lines else ""))
            if added:
                results.append(f"Added {added} local DNS record(s) to Pi-hole (custom.list, -> {host_ip})")
        except Exception as e:
            record_failure(f"pihole: failed to write custom.list ({str(e)})")

        return results
