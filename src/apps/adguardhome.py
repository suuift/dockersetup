from src.apps.base_app import BaseApp

class AdguardHomeApp(BaseApp):
    key = "adguardhome"
    name = "AdGuard Home"
    port = 3010
    category = "networking"
    description = "DNS-based network tracker blocker with DNS-over-HTTPS built-in natively."
    stack_group = "maintenance"
    recommendations = []
    is_configurable = False
    has_widget = False
    config_model = None
    exclusivity_group = "dns_resolver"

    def get_compose_template(self) -> str:
        return f"""  adguardhome:
    image: adguard/adguardhome:latest
    container_name: adguardhome
    labels:
      # Watchtower must not update this one blindly (manual major upgrades).
      - com.centurylinklabs.watchtower.enable=false
    <<: *common-keys-apps
    volumes:
      - {self.get_appdata_dir()}/workdir:/opt/adguardhome/work
      - {self.get_appdata_dir()}/confdir:/opt/adguardhome/conf
    ports:
      - ${{ADGUARDHOME_PORT:-3010}}:3000
      - 53:53/tcp
      - 53:53/udp
"""

    def run_stitching(self, keys: dict, deploy_dir: str, rest_invoker) -> list:
        import os
        from src.utils.logger import write_log
        from src.apps.stitch_helpers import record_failure
        from src.apps.infra_helpers import (
            get_home_domain, get_web_service_targets, get_host_lan_ip,
            is_reverse_proxy_selected, slugify,
        )

        results = []
        if not is_reverse_proxy_selected():
            return results

        targets = get_web_service_targets()
        if not targets:
            return results

        config_path = os.path.join(deploy_dir, "appdata", "adguardhome", "confdir", "AdGuardHome.yaml")
        if not os.path.exists(config_path):
            record_failure(
                "adguardhome: AdGuardHome.yaml not found yet (the container's first-boot setup wizard "
                "hasn't run). Complete initial setup at the AdGuard Home web UI, then re-run "
                "auto-configuration to add local DNS rewrites."
            )
            return results

        home_domain = get_home_domain()
        host_ip = get_host_lan_ip()

        try:
            from ruamel.yaml import YAML
            yaml = YAML()
            yaml.preserve_quotes = True
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.load(f)
            if config is None:
                config = {}

            dns_section = config.setdefault("dns", {})
            rewrites = dns_section.setdefault("rewrites", [])
            existing_domains = {
                str(r.get("domain", "")).lower() for r in rewrites if isinstance(r, dict)
            }

            added = 0
            for target in targets:
                domain = f"{slugify(target['key'])}.{home_domain}".lower()
                if domain in existing_domains:
                    continue
                rewrites.append({"domain": domain, "answer": host_ip})
                existing_domains.add(domain)
                added += 1

            if added:
                with open(config_path, "w", encoding="utf-8") as f:
                    yaml.dump(config, f)
                results.append(f"Added {added} local DNS rewrite(s) to AdGuard Home (-> {host_ip})")
        except Exception as e:
            write_log(f"Failed to update AdGuardHome.yaml rewrites: {str(e)}", level="WARN")
            record_failure(f"adguardhome: failed to update AdGuardHome.yaml rewrites ({str(e)})")

        return results
