import os
import re
import hashlib
from src.utils.paths import get_project_root, get_deploy_dir, get_resource_path, resolve_path_slash
from src.utils.logger import write_log, console, write_step
from src.utils.state import get_metadata, set_metadata, restrict_file_permissions
from src.utils.yaml_parser import get_yaml_content, get_template_blocks, get_registry_list

def indent_service_block(block: str) -> str:
    """
    Reconstructs 2-space indentation for loaded templates to match services block nesting (Edge Case 12).
    """
    return "\n".join("  " + line if line.strip() else "" for line in block.splitlines())

WATCHTOWER_ENABLE_LABEL = "com.centurylinklabs.watchtower.enable"

def add_watchtower_enable_labels(template: str) -> str:
    """Give every service of a template the Watchtower enable label (`true`), so
    Watchtower, which runs with WATCHTOWER_LABEL_ENABLE=true, only ever updates
    containers dockersetup generated and never the user's other containers. A
    service that already carries the label (the `false` opt-out of databases and
    other containers that need a manual upgrade) is left as it is. Works on the
    un-indented template: services at 2 spaces, their keys at 4."""
    label_item = f'      - "{WATCHTOWER_ENABLE_LABEL}=true"'
    label_pair = f'      {WATCHTOWER_ENABLE_LABEL}: "true"'
    lines = template.split("\n")
    starts = [i for i, line in enumerate(lines) if re.match(r"^  [\w.\-]+:\s*$", line)]
    for index in reversed(range(len(starts))):
        start = starts[index]
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        block = lines[start:end]
        if any(WATCHTOWER_ENABLE_LABEL in line for line in block if not line.lstrip().startswith("#")):
            continue
        labels_at = next((i for i, line in enumerate(block) if re.match(r"^    labels:\s*$", line)), None)
        if labels_at is None:
            lines[start + 1:start + 1] = ["    labels:", label_item]
        elif labels_at + 1 < len(block) and block[labels_at + 1].lstrip().startswith("- "):
            lines.insert(start + labels_at + 1, label_item)
        else:
            lines.insert(start + labels_at + 1, label_pair)
    return "\n".join(lines)

COMPOSE_HEADER = """networks:
  default:
    driver: bridge
  npm_proxy:
    external: true
  media-internal:
    external: true

x-environment: &default-tz-puid-pgid
  TZ: $TZ
  PUID: $PUID
  PGID: $PGID

x-logging: &default-logging
  logging:
    driver: "json-file"
    options:
      max-size: "10m"
      max-file: "3"

x-common-keys-core: &common-keys-core
  <<: *default-logging
  networks:
    - npm_proxy
  security_opt:
    - no-new-privileges:true
  restart: always

x-common-keys-apps: &common-keys-apps
  <<: *default-logging
  networks:
    - npm_proxy
    - media-internal
  security_opt:
    - no-new-privileges:true
  restart: unless-stopped

services:
"""

def write_stack_env(stack_path: str, stack_name: str, compose_content: str, master_env_path: str):
    """Write a stack-local .env containing only the variables that stack's
    compose file references (plus global defaults). Keeps each stack folder
    from receiving every secret in the master .env."""
    master_env_lines = []
    if os.path.exists(master_env_path):
        with open(master_env_path, "r", encoding="utf-8") as f:
            master_env_lines = f.readlines()

    # Global defaults always included
    required_vars = {"PUID", "PGID", "TZ", "DOCKERDIR", "DATADRIVE", "USERDIR"}

    # Scan compose for variables using exact regex mapping (Edge Case 14)
    var_matches = re.findall(r'\$\{?(\w+)(?:[:?#-][^}]*)?\}?', compose_content)
    for var_name in var_matches:
        required_vars.add(var_name)

    # Special case for maintenance stack: Include all API keys and HTTP credentials for Homepage Widgets
    if stack_name == "maintenance":
        required_vars.update({"HTTP_USERNAME", "HTTP_PASSWORD"})
        for line in master_env_lines:
            match = re.match(r"^([A-Z0-9_]+_API_KEY|[A-Z0-9_]+_TOKEN|[A-Z0-9_]+_KEY)=", line)
            if match:
                required_vars.add(match.group(1))

    # Filter and Write Stack-Local .env
    filtered_env = []
    for line in master_env_lines:
        match = re.match(r"^([^=]+)=", line)
        if match:
            key = match.group(1).strip()
            if key in required_vars:
                filtered_env.append(line)
        elif line.startswith("#") or not line.strip():
            filtered_env.append(line)

    stack_env_path = os.path.join(stack_path, ".env")
    with open(stack_env_path, "w", encoding="utf-8") as f:
        f.writelines(filtered_env)
    restrict_file_permissions(stack_env_path)

def build_compose_stacks() -> bool:
    write_step("Generating Docker Compose stack configurations")

    project_root = get_project_root()
    deploy_dir = get_deploy_dir()
    env_path = resolve_path_slash(os.path.join(deploy_dir, ".env"))

    # Load state & apps dynamically
    from src.apps.loader import load_apps
    apps_dict = load_apps()
    metadata = get_metadata()
    # Order-preserving deduped copy; never mutate the metadata list in place.
    selected_services = list(dict.fromkeys(metadata.get("selected_services", [])))

    # Database Manager dependency logic
    db_addons = {
        "mariadb (+adminer)": "adminer",
        "postgresql (+cloudbeaver)": "cloudbeaver",
        "mongodb (+mongo-express)": "mongo-express"
    }
    for db, addon in db_addons.items():
        if db in selected_services and addon not in selected_services:
            selected_services.append(addon)

    # Update Hash in Metadata (fingerprint of all plugin templates, used for upgrade detection)
    from src.apps.loader import get_templates_fingerprint
    metadata["template_hash"] = get_templates_fingerprint()
    set_metadata(metadata)

    stacks_dir = resolve_path_slash(os.path.join(deploy_dir, "stacks"))
    os.makedirs(stacks_dir, exist_ok=True)

    generated_stacks = []
    homepage_services = []

    # Pre-compute dynamic mounts string (Edge Case 16)
    extra_mounts = os.getenv("EXTRA_MOUNTS", "")
    if not extra_mounts and os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r"^EXTRA_MOUNTS=(.*)", line)
                if match:
                    extra_mounts = match.group(1)
                    break

    dynamic_mounts_string = ""
    if extra_mounts:
        mounts = [m.strip() for m in extra_mounts.split(",") if m.strip()]
        for m in mounts:
            clean_m = m.replace('"', '').replace("'", "")
            # Windows drive parsing or Linux paths
            drive_letter = clean_m.replace(":/", "").replace(":\\", "").replace(":", "")
            dynamic_mounts_string += f"      - {clean_m}:/srv/{drive_letter}_Drive\n"

    # Pre-parse Gluetun routed ports
    gluetun_routed_svcs = []
    gluetun_ports_to_inject = []
    if "gluetun" in selected_services:
        saved_routed = metadata.get("env_vars", {}).get("ROUTED_SERVICES", "")
        if saved_routed:
            gluetun_routed_svcs = [s.strip() for s in saved_routed.split(",") if s.strip()]
        
        for r_svc in gluetun_routed_svcs:
            if r_svc in apps_dict:
                tpl = apps_dict[r_svc].get_compose_template()
                match_ports = re.search(r"\n\s+ports:\s*((?:\n\s+-\s+[^\n]+)+)", tpl)
                if match_ports:
                    ports_block = match_ports.group(1)
                    for pline in ports_block.split("\n"):
                        if pline.strip().startswith("-"):
                            clean_port = pline.strip()
                            if clean_port not in gluetun_ports_to_inject:
                                gluetun_ports_to_inject.append(clean_port)

    # Group services by stack_group
    stack_groups_list = ["core", "media-pvr", "media-server", "downloaders", "maintenance", "personal-cloud", "games"]
    services_by_stack = {}
    for svc in selected_services:
        app = apps_dict.get(svc)
        if app:
            sg = app.stack_group or "utilities"
            if sg not in services_by_stack:
                services_by_stack[sg] = []
            services_by_stack[sg].append(svc)

    ordered_stack_names = list(stack_groups_list)
    for sg in services_by_stack:
        if sg not in ordered_stack_names:
            ordered_stack_names.append(sg)

    # --- STACK GENERATION LOOP ---
    for stack_name in ordered_stack_names:
        active_services = services_by_stack.get(stack_name, [])

        if active_services:
            write_log(f"Generating stack: {stack_name} ({len(active_services)} services)")
            stack_path = os.path.join(stacks_dir, stack_name)
            os.makedirs(stack_path, exist_ok=True)

            # Build Compose
            output = COMPOSE_HEADER
            for svc in active_services:
                write_log(f"Adding service to {stack_name}: {svc}", level="DEBUG")
                app = apps_dict.get(svc)
                if app:
                    svc_content = app.get_compose_template()

                    if svc == "gluetun":
                        if gluetun_ports_to_inject:
                            ports_str = "\n".join(f"      {p}" for p in gluetun_ports_to_inject)
                            svc_content = svc_content + ports_str + "\n"

                    if svc in gluetun_routed_svcs:
                        svc_content = re.sub(r"\n\s+ports:\s*(?:\n\s+-\s+[^\n]+)+", "", svc_content)
                        svc_content = re.sub(r"\n\s+networks:\s*(?:\n\s+-\s+[^\n]+)+", "", svc_content)
                        svc_content = svc_content.replace("<<: *common-keys-apps", "<<: *default-logging\n    security_opt:\n      - no-new-privileges:true\n    restart: unless-stopped")
                        svc_content = svc_content.replace("<<: *common-keys-core", "<<: *default-logging\n    security_opt:\n      - no-new-privileges:true\n    restart: always")
                        
                        lines = svc_content.splitlines()
                        for i, line in enumerate(lines):
                            if "container_name:" in line:
                                indent = line[:len(line) - len(line.lstrip())]
                                lines.insert(i + 1, f"{indent}network_mode: container:gluetun")
                                lines.insert(i + 2, f"{indent}depends_on:\n{indent}  - gluetun")
                                break
                        svc_content = "\n".join(lines) + "\n"

                    # Security warning for privileged containers
                    if "privileged: true" in svc_content or "cap_add:" in svc_content and "SYS_ADMIN" in svc_content:
                        write_step(f"Security Warning: Service '{svc}' in stack '{stack_name}' is privileged.", level="WARN")

                    # Audit template version tags for critical services (Verbose only)
                    critical_services = ["mariadb (+adminer)", "postgresql (+cloudbeaver)", "mongodb (+mongo-express)", "authelia"]
                    if svc in critical_services:
                        match_img = re.search(r"image:\s*([^\s]+)", svc_content)
                        if match_img:
                            image = match_img.group(1)
                            if image.endswith(":latest") or ":" not in image:
                                write_log(
                                    f"[AUDIT] Insecure tag found in critical service '{svc}': image is using '{image}'. Consider pinning to a stable version.",
                                    level="DEBUG"
                                )

                    if "{{DYNAMIC_MOUNTS}}" in svc_content:
                        svc_content = svc_content.replace("{{DYNAMIC_MOUNTS}}", dynamic_mounts_string)

                    svc_content = add_watchtower_enable_labels(svc_content)
                    output += "\n" + indent_service_block(svc_content)
                else:
                    write_log(f"Plugin NOT FOUND for service: {svc}", level="WARN")

            # Write Compose File
            compose_file_path = os.path.join(stack_path, "docker-compose.yml")
            with open(compose_file_path, "w", encoding="utf-8") as f:
                f.write(output)

            # --- PHASE 4: SECRET ISOLATION (FILTERED .ENV) ---
            write_log(f"Isolating secrets for stack: {stack_name}", level="DEBUG")
            write_stack_env(stack_path, stack_name, output, env_path)

            generated_stacks.append({
                "Name": stack_name,
                "Apps": ", ".join(active_services)
            })

            # Collect for Homepage (excluding helper DB apps)
            db_helpers = ["adminer", "cloudbeaver", "mongo-express"]
            for svc in active_services:
                if svc not in db_helpers:
                    homepage_services.append({"Name": svc, "Stack": stack_name})

    # --- PHASE 5: NPM + AUTHELIA COMPANION CONFIG ---
    if "authelia" in selected_services and "npm plus (+goaccess)" in selected_services:
        write_log("Configuring NPM & Authelia Companion forward-auth configs...")
        npm_nginx_path = os.path.join(deploy_dir, "appdata", "npm", "config", "nginx")
        os.makedirs(npm_nginx_path, exist_ok=True)
        
        # Write reusable location block for forward auth
        authelia_conf_content = """# Reusable Authelia Forward Auth configuration block
# Include this in your Nginx Proxy Manager Proxy Host -> Custom Configuration box:
# include /config/nginx/authelia-auth.conf;

auth_request /authelia;
error_page 401 = @clean_auth_demanded;

location /authelia {
    internal;
    set $upstream_authelia http://authelia:9091/api/verify;
    proxy_pass $upstream_authelia;
    
    proxy_set_header X-Original-URI $request_uri;
    proxy_set_header X-Original-Method $request_method;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $http_host;
    proxy_set_header X-Forwarded-Uri $request_uri;
    proxy_set_header X-Forwarded-Ssl on;
    proxy_set_header Connection "";
    
    # Do not buffer verification requests
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
}

location @clean_auth_demanded {
    # Replace auth.local.host with your public Authelia domain if routing externally
    return 302 https://$host/authelia/?rd=$scheme://$http_host$request_uri;
}
"""
        try:
            with open(os.path.join(npm_nginx_path, "authelia-auth.conf"), "w", encoding="utf-8") as f:
                f.write(authelia_conf_content)
            write_log("Successfully wrote Authelia NPM helper config to appdata/npm/config/nginx/authelia-auth.conf", level="INFO")
        except Exception as e:
            write_log(f"Warning: Failed to write Authelia auth config to NPM: {str(e)}", level="WARN")

    # --- HOMEPAGE GENERATOR ---
    if "homepage" in selected_services:
        write_log("Generating Homepage services configuration...")
        hp_path = os.path.join(deploy_dir, "appdata", "homepage", "config")
        os.makedirs(hp_path, exist_ok=True)

        hp_output = ""
        hp_env_mappings = []
        hp_links = []
        active_hp_groups = []

        supported_widgets = {
            "sonarr": "sonarr",
            "radarr": "radarr",
            "lidarr": "lidarr",
            "bazarr": "bazarr",
            "prowlarr": "prowlarr",
            "qbittorrent": "qbittorrent",
            "sabnzbd": "sabnzbd",
            "plex": "plex",
            "jellyfin": "jellyfin",
            "tautulli": "tautulli",
            "portainer": "portainer",
            "mylar": "mylar3",
            "audiobookshelf": "audiobookshelf",
            "paperless": "paperless",
            "seerr": "seerr"
        }

        def make_friendly_name(name: str) -> str:
            # Converts 'media-pvr' to 'Media PVR', 'media-server' to 'Media Server'
            parts = name.split('-')
            return " ".join([p.upper() if p.lower() in ["pvr", "vpn"] else p.capitalize() for p in parts])

        for stack_name in ordered_stack_names:
            stack_apps = [a for a in homepage_services if a["Stack"] == stack_name and a["Name"] != "homepage"]

            if stack_apps:
                friendly_group_name = make_friendly_name(stack_name)
                active_hp_groups.append(friendly_group_name)
                hp_output += f"- {friendly_group_name}:\n"
                for app in stack_apps:
                    svc_key = app["Name"]
                    
                    app_instance = apps_dict.get(svc_key)
                    alias = svc_key
                    port = 0
                    if app_instance:
                        alias = app_instance.name
                        port = app_instance.port
                    
                    container_port = str(port)
                    svc_template = app_instance.get_compose_template() if app_instance else ""
                    # Check for explicit PORT override
                    match_port = re.search(r"#\s*PORT:\s*(\d+)", svc_template)
                    if match_port:
                        port = match_port.group(1)
                        container_port = port
                    else:
                        # Find the ports block
                        match_ports = re.search(r"ports:\s*\n((?:\s*-\s*['\"]?\d+:\d+['\"]?\s*\n)+)", svc_template)
                        if match_ports:
                            ports_list = match_ports.group(1)
                            # Parse the first port pair, e.g. 8083:80
                            match_pair = re.search(r"-\s*['\"]?(\d+):(\d+)['\"]?", ports_list)
                            if match_pair:
                                port = match_pair.group(1)
                                container_port = match_pair.group(2)
                        elif port == "0":
                            # Regex fallback check
                            match_regex_port = re.search(r"-\s*(\d+):", svc_template)
                            if match_regex_port:
                                port = match_regex_port.group(1)
                                container_port = port

                    clean_key = svc_key.split(" ")[0]
                    if not port or port == "0" or (app_instance and app_instance.category == "none"):
                        continue

                    hp_output += f"    - {svc_key}:\n"
                    hp_output += f"        icon: {clean_key}.png\n"

                    if port and port != "0":
                        url = f"http://localhost:{port}"
                        base_domain = "local.host"
                        # Fetch base domain from env
                        base_domain_env = os.getenv("BASE_DOMAIN", "")
                        if not base_domain_env and os.path.exists(env_path):
                            with open(env_path, "r", encoding="utf-8") as f:
                                for line in f:
                                    match = re.match(r"^BASE_DOMAIN=(.*)", line)
                                    if match:
                                        base_domain_env = match.group(1)
                                        break
                        if base_domain_env:
                            base_domain = base_domain_env

                        if "npm plus (+goaccess)" in selected_services and base_domain != "local.host":
                            url = f"https://{alias.split(' ')[0]}.{base_domain}"

                        if clean_key == "plex":
                            url += "/web"

                        # Get a clean description from the app instance category
                        description = app_instance.category.capitalize() if app_instance and app_instance.category and app_instance.category != "none" else alias

                        hp_output += f"        href: {url}\n"
                        hp_output += f"        description: {description}\n"
                        hp_output += f"        ping: http://{clean_key}:{container_port}\n"

                        # --- WIDGET LOGIC ---
                        w_key = clean_key.lower()
                        if w_key in ["qbit-vpn", "qbit"]:
                            w_key = "qbittorrent"
                        if w_key == "uptimekuma":
                            w_key = "uptime-kuma"

                        if w_key in supported_widgets and url:
                            w_type = supported_widgets[w_key]
                            hp_links.append(f"homepage->{svc_key}")
                            hp_output += "        widget:\n"
                            hp_output += f"          type: {w_type}\n"
                            hp_output += f"          url: http://{clean_key}:{container_port}\n"

                            env_key_base = svc_key.upper().replace("-", "_").replace(" ", "_")

                            if w_type == "qbittorrent":
                                hp_output += "          username: {{HOMEPAGE_VAR_HTTP_USERNAME}}\n"
                                hp_output += "          password: {{HOMEPAGE_VAR_HTTP_PASSWORD}}\n"
                                hp_env_mappings.append("      - HOMEPAGE_VAR_HTTP_USERNAME=${HTTP_USERNAME}")
                                hp_env_mappings.append("      - HOMEPAGE_VAR_HTTP_PASSWORD=${HTTP_PASSWORD}")
                            else:
                                api_key_var = f"{env_key_base}_API_KEY"
                                # Jellyfin widget uses 'apiKey', all others use 'key'
                                key_field = "key"
                                if w_type == "plex":
                                    api_key_var = "PLEX_TOKEN"
                                elif w_type == "jellyfin":
                                    api_key_var = "JELLYFIN_KEY"
                                    key_field = "apiKey"
                                elif w_type == "portainer":
                                    api_key_var = "PORTAINER_KEY"

                                hp_output += f"          {key_field}: {{{{HOMEPAGE_VAR_{api_key_var}}}}}\n"
                                hp_env_mappings.append(f"      - HOMEPAGE_VAR_{api_key_var}=${api_key_var}")
                    else:
                        hp_output += "        description: Background Service\n"
                hp_output += "\n"

        # Homepage files: created when missing, rewritten only while they are still what we
        # wrote, never over a file the user edited (stitch_helpers.write_tracked_config).
        from src.apps.stitch_helpers import write_tracked_config
        hp_notes = []

        def write_homepage_file(name: str, content: str, links=()):
            outcome = write_tracked_config("homepage", deploy_dir, f"appdata/homepage/config/{name}",
                                           content, hp_notes, name, links)
            if outcome == "left":
                write_log(f"Homepage {name} was changed by hand; keeping your version.", level="INFO")

        # Write Homepage services.yaml (widgets with url + key for the selected apps)
        write_homepage_file("services.yaml", hp_output, hp_links)

        # Write Homepage settings.yaml (Layout configuration) - Safe Merge
        from ruamel.yaml import YAML
        yaml = YAML()
        yaml.preserve_quotes = True
        
        settings_file = os.path.join(hp_path, "settings.yaml")
        settings_data = {}
        
        if os.path.exists(settings_file):
            try:
                with open(settings_file, "r", encoding="utf-8") as f:
                    loaded = yaml.load(f)
                    if loaded:
                        settings_data = loaded
            except Exception as e:
                write_log(f"Failed to load existing settings.yaml: {str(e)}", level="WARN")

        # Set defaults if not present
        if "title" not in settings_data:
            settings_data["title"] = "Home Server Dashboard"
        if "theme" not in settings_data:
            settings_data["theme"] = "dark"
        if "fullWidth" not in settings_data:
            settings_data["fullWidth"] = True
        
        # Determine strict priority order for top rows dynamically from stack groups list
        priority_order = []
        for sg in stack_groups_list:
            priority_order.append(make_friendly_name(sg))

        ordered_groups = []
        
        # 1. Add priority groups if active
        for p_group in priority_order:
            if p_group in active_hp_groups:
                ordered_groups.append(p_group)
                
        # 2. Add any remaining active groups
        for a_group in active_hp_groups:
            if a_group not in ordered_groups:
                ordered_groups.append(a_group)
                
        # Build the layout dictionary
        layout_list = []
        for layout_group in ordered_groups:
            # We construct a dict like: {"Media Server": {"style": "row", "columns": 4}}
            layout_list.append({layout_group: {"style": "row", "columns": 4}})
            
        settings_data["layout"] = layout_list
        
        with open(settings_file, "w", encoding="utf-8") as f:
            yaml.dump(settings_data, f)

        # Write Homepage widgets.yaml
        widgets_file = os.path.join(hp_path, "widgets.yaml")
        if not os.path.exists(widgets_file) or os.getenv("TEST_MODE") != "true":
            # Determine disk path
            drive = os.path.splitdrive(deploy_dir)[0]
            if drive:
                disk_path = "/" + drive.replace(":", "").lower()
            else:
                disk_path = "/"
                
            widgets_content = f"""---
# For configuration options and examples, please see:
# https://gethomepage.dev/en/configs/widgets

- resources:
    cpu: true
    memory: true
    disk: {disk_path}

- search:
    provider: google
    target: _blank
    
- datetime:
    text_size: xl
    format:
      dateStyle: short
      timeStyle: short
      hour12: true
"""
            write_homepage_file("widgets.yaml", widgets_content)

        # Write Homepage bookmarks.yaml
        bookmarks_file = os.path.join(hp_path, "bookmarks.yaml")
        if not os.path.exists(bookmarks_file) or os.getenv("TEST_MODE") != "true":
            bookmarks_content = """- Developer:
    - Github:
        abbr: GH
        href: https://github.com/suuift/dockersetup
- Windows Debloat Scripts:
    - WinUtil:
        abbr: RE
        href: https://github.com/ChrisTitusTech/winutil/
"""
            write_homepage_file("bookmarks.yaml", bookmarks_content)

        # Sanitize existing/new bookmarks.yaml to remove list-wrapped properties
        if os.path.exists(bookmarks_file):
            try:
                from ruamel.yaml import YAML
                yaml = YAML()
                yaml.preserve_quotes = True
                with open(bookmarks_file, "r", encoding="utf-8") as f:
                    data = yaml.load(f)
                
                modified = False
                if isinstance(data, list):
                    for group_dict in data:
                        if isinstance(group_dict, dict):
                            for group_name, items in group_dict.items():
                                if isinstance(items, list):
                                    for i, item_dict in enumerate(items):
                                        if isinstance(item_dict, dict):
                                            for item_name, val in list(item_dict.items()):
                                                if isinstance(val, list) and len(val) > 0 and isinstance(val[0], dict):
                                                    flat_dict = {}
                                                    for sub_dict in val:
                                                        if isinstance(sub_dict, dict):
                                                            flat_dict.update(sub_dict)
                                                    item_dict[item_name] = flat_dict
                                                    modified = True
                if modified:
                    write_log("Sanitized array-wrapped properties in bookmarks.yaml to prevent Homepage crashes.", level="INFO")
                    with open(bookmarks_file, "w", encoding="utf-8") as f:
                        yaml.dump(data, f)
            except Exception as e:
                write_log(f"Warning: Failed to sanitize bookmarks.yaml: {str(e)}", level="WARN")

        # Write Homepage docker.yaml (Local Socket connection)
        docker_file = os.path.join(hp_path, "docker.yaml")
        if not os.path.exists(docker_file) or os.getenv("TEST_MODE") != "true":
            docker_data = {
                "my-docker": {
                    "socket": "/var/run/docker.sock"
                }
            }
            import io
            docker_text = io.StringIO()
            yaml.dump(docker_data, docker_text)
            write_homepage_file("docker.yaml", docker_text.getvalue())        # Update the Homepage Compose with dynamic mappings
        hp_compose_path = os.path.join(stacks_dir, "maintenance", "docker-compose.yml")
        if os.path.exists(hp_compose_path):
            unique_mappings = sorted(list(set(hp_env_mappings)))
            mapping_str = "\n".join(unique_mappings)
            with open(hp_compose_path, "r", encoding="utf-8") as f:
                hp_compose = f.read()
            new_hp_compose = hp_compose.replace("{{HOMEPAGE_MAPPINGS}}", mapping_str)
            with open(hp_compose_path, "w", encoding="utf-8") as f:
                f.write(new_hp_compose)
    # Finalize State. Homepage files record their digests and links in the stored metadata
    # while the stacks are built; carry those over instead of writing them away.
    stored = get_metadata()
    for recorded in ("generated_configs", "links_created"):
        if recorded in stored:
            metadata[recorded] = stored[recorded]
    metadata["generated_stacks"] = generated_stacks
    set_metadata(metadata)

    write_log(f"Multi-stack build complete at {stacks_dir}", level="DEBUG")
    console.print("[✓] Docker Compose stack configurations generated", style="green")
    return True
