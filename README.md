# <img src="resources/dockersetup.png" alt="DockerSetup Logo" height="38" valign="middle"> DockerSetup

A professional-grade, cross-platform Python automation suite for deploying a complete Media and Home Server stack on Windows and Linux using Docker.

## Quick Start

The fastest way to deploy DockerSetup is using the pre-compiled standalone binaries. 

By default, the application will automatically launch the **Graphical Setup Suite (GUI)** if a display environment is available. To force the command-line wizard (e.g. in SSH or headless mode), append the `--cli` parameter.

### Windows (PowerShell)
Download and run the executable. Note that running this command will trigger a User Account Control (UAC) prompt to grant the installer necessary Administrator permissions. When started from a non-elevated terminal (for example `python dockersetup.py`), the setup asks for that prompt itself (ShellExecuteExW `runas`) and continues in the elevated copy, which runs in its own window (UAC cannot attach it to the current console). The original window waits for it and ends with the same exit code, without a second "Press Enter" prompt, so a script that starts the setup sees the result. If the prompt is declined it stops with the usual "Administrative privileges required" error.
```powershell
Invoke-WebRequest -Uri "https://github.com/suuift/dockersetup/releases/latest/download/dockersetup.exe" -OutFile "dockersetup.exe"; .\dockersetup.exe
```
*(To force CLI mode: `.\dockersetup.exe --cli`)*

*(Optional) Verify the download's integrity before running it:*
```powershell
Invoke-WebRequest -Uri "https://github.com/suuift/dockersetup/releases/latest/download/dockersetup.exe.sha256" -OutFile "dockersetup.exe.sha256"; (Get-FileHash dockersetup.exe -Algorithm SHA256).Hash -eq ((Get-Content dockersetup.exe.sha256).Split(" ")[0]).ToUpper()
```

### Linux (Shell)
Run this command in your terminal. For standard setups where your user is in the `docker` group, running without `sudo` is recommended.
```bash
curl -L -o dockersetup https://github.com/suuift/dockersetup/releases/latest/download/dockersetup && chmod +x dockersetup && ./dockersetup
```
*(To force CLI mode: `./dockersetup --cli`)*

*(Optional) Verify the download's integrity before running it:*
```bash
curl -L -o dockersetup.sha256 https://github.com/suuift/dockersetup/releases/latest/download/dockersetup.sha256 && sha256sum -c dockersetup.sha256
```
*(Note: Use `sudo ./dockersetup` only if your user lacks docker group socket permissions or you are deploying to a system-protected path like `/opt`)*

---

## Alternative: Manual Setup (From Source)

If you prefer to run from source code or modify the codebase, follow these steps:

### 1. Set Up the Environment
Clone the repository and install the dependencies in a virtual environment:
```bash
# Clone the repository
git clone https://github.com/suuift/dockersetup.git
cd dockersetup

# Create virtual environment
python -m venv .venv

# Activate virtual environment
# On Windows:
.venv\Scripts\activate
# On Linux/macOS:
source .venv/bin/activate

# Install dependencies
pip install -r pyproject.toml  # or poetry install
```

### 2. Launch the Installer
Run the setup wizard using Python:
```bash
python dockersetup.py
```
Follow the interactive menus to select your installation tier, configure credentials, and build/deploy your stack.

---

## Key Features

*   **Dual Mode (GUI & CLI):** Launches a modern CustomTkinter-based Graphical Setup Suite in desktop environments for interactive, visual stack configuration and real-time thread-safe deployment progress tracking. Automatically falls back to a robust, interactive CLI wizard in headless/SSH environments (or when launched with the `--cli` flag).
*   **Stateless Builder Architecture:** Keeps the code repository clean. All configurations, state metadata, and Docker Compose directories write directly to your target directory.
*   **Fully Automated Stitching & Stitch-Config:** Automatically links download clients to PVRs, Prowlarr to indexers, Bazarr to subtitles, and connects Radarr/Sonarr import lists (Plex watchlists, StevenLu popular list) and quality renaming configs out of the box.
*   **Interactive Setup Wizards:** Streamlines initial configuration with guided prompts for Plex claim tokens, Usenet server definitions, Prowlarr indexers, and API credential syncing.
*   **Zero-Touch Authentication Integration:** Automatically configures internal service configuration files to use native authentication or secure external reverse proxies (like Authelia/Nginx Proxy Manager).
*   **Self-Healing Binary Updates:** STANDALONE binaries automatically verify, pull, swap, and relaunch dynamically on update checks, keeping deployments seamlessly aligned with repository updates.
*   **Visual Dashboards (Homepage):** Auto-generates a clean Homepage config containing dynamic container API keys, local disk mounts, and targeted bookmarks (like Titus winutil debloat).

---

## System Architecture

```mermaid
graph TD
    User([User Execution]) --> Setup[dockersetup.py]
    Setup -->|GUI Mode| GUI[src/gui - GUI Wizard]
    Setup -->|CLI Mode| CLI[CLI Wizard]
    
    GUI --> WizardSteps[Wizard Step Navigation - Pages 1-5]
    CLI --> CLISteps[CLI Interactive Prompts]
    
    WizardSteps --> DeployThread[Deployment Thread]
    CLISteps --> DeployThread
    
    DeployThread --> Preflight[modules/preflight.py]
    Preflight --> TierSelect[modules/tier_select.py]
    TierSelect --> EnvWizard[modules/env_wizard.py]
    EnvWizard --> Dirs[modules/directories.py]
    Dirs --> Network[modules/network.py]
    Network --> ComposeBuild[modules/compose_build.py]
    ComposeBuild --> Deploy[modules/deploy_start.py]
    Deploy --> AutoConfig[modules/auto_configure.py]
    
    ComposeBuild -.-> Templates[Load src/apps/ plugins]
    ComposeBuild -.-> Stacks[(Write to Deployment Directory)]
    AutoConfig -.-> API[Target Container APIs]
```

---

## Requirements

Before starting, ensure your system meets the following criteria:

*   **Operating System:** Windows 10/11 or modern Linux distribution (Ubuntu, Debian, etc.).
*   **Docker:** Docker Engine & Docker Compose V2 must be installed and running.
*   **Python (for running from source):** Version 3.10 or higher.

---

## Run once, re-run to change

DockerSetup is a tool you run, not an app that keeps running. Anything that has to happen later (image updates, cleanup, backups) runs as a container in the stack (Watchtower, docker-prune, Kopia). Every run ends by saving one setup file, `<deploy dir>/dockersetup.yml`, with your apps and non-secret choices (see "The setup file" below; passwords and keys stay in `.env`). To change something later, change the setup file (or click **Change setup**) and run DockerSetup again. It reads the file, looks at what is there now, shows a **plan** ("add Bazarr, remove Lidarr, change TZ, 1 broken link"), asks you to confirm, and does only that.

*   **GUI, existing deployment:** the "Existing Deployment Found" dialog offers **Change setup** (the Services and Credentials pages filled in from the setup file, then a Review Plan page before Deploy), **Update** (straight to Review Plan for what the setup file says; this is what Fast Upgrade used to do), **Full Reset** and Change Directory.
*   **Command-line menu, option 1 over an existing deployment:** `[1] Change setup` (the service wizard opens on the apps in the setup file, you review the plan and confirm), `[2] Update apps` (the setup file as it is, plan, confirm; Enter picks it), `[3] Full Reset`. The plan is printed before anything is saved or started, and declining changes nothing. A plan that removes apps defaults the confirmation to no.
*   **`--plan`** prints the plan and changes nothing (exit `0` nothing to change, `2` changes pending, `1` error).
*   **`--yes`** lets an unattended run (`--config`, `--defaults`) remove apps; without it such a run refuses and names them. Additions and changes never need it.
*   **`--purge`** is the only thing that deletes an app's data, with its own confirmation (headless: `--purge --yes`). A removal otherwise stops the container and keeps the data folder.
*   **`--relink`** creates again a link you deleted inside an app (a re-run otherwise leaves it deleted).
*   **`--defaults`** over a deployment applies `<deploy dir>/dockersetup.yml` (through the plan and the removal check); over a deployment from before the setup file existed it keeps the saved services until a run writes the file; in a fresh folder it deploys the recommended preset.
*   **`--generate-config [path]`** copies `<deploy dir>/dockersetup.yml` to `path` when the deployment (`DEPLOY_DIR` or `--deploy-dir`) has one, otherwise it writes the commented sample.
*   **One run at a time:** a run takes `<deploy dir>/.dockersetup.lock` (process id and start time) while it applies; a second run, GUI or command line, stops with a message naming the first. A lock whose process is gone (a crash) is taken over automatically.

---

## Unattended Install

DockerSetup can run non-interactively from an "answer file" instead of the wizard - useful for scripted provisioning or repeat deployments.

```bash
# Write a commented template (works with no deployment): every supported key with
# its explanation, the recommended service preset, your detected timezone and PUID/PGID
# and, for the selected services, their optional per-service settings
dockersetup.exe --generate-config my-answers.yml
# Run it with DEPLOY_DIR set to an existing deployment to copy that deployment's dockersetup.yml
# (or, when it has none, to capture its selections)

# Edit my-answers.yml, then run it
dockersetup.exe --config my-answers.yml
```

**Recommended defaults, no answer file:** `dockersetup.exe --defaults` deploys the recommended (minimal) service preset into the default deployment folder (`C:/docker`, `/opt/docker` as root, `~/docker` otherwise) with zero prompts: the timezone, PUID/PGID and free ports are detected, every other value takes its default, and passwords are generated (or kept, on a re-run). Run over an existing deployment it applies that deployment's `dockersetup.yml` (a deployment from before the setup file existed keeps its saved services), after printing the plan and through the same removal check as `--config`. It prints the same `PASS` / `PARTIAL` / `FAIL` summary and exit code as `--config`. In the interactive menu, pressing Enter at the "existing deployment" prompt picks **Update apps**.

**The setup file.** Every run (GUI, wizard, `--config`, `--defaults`) ends by saving `<deploy dir>/dockersetup.yml`: your apps and your non-secret choices (time zone, PUID/PGID, media folder, management user name, host-port overrides, per-service settings that are not secrets, seeding on or off; account names such as `OPENVPN_USER` or `VPN_USER` are left out like secrets), in the same format as the answer file below plus a `version: 1` line. Passwords and keys are not in it: `http_password` is written as `generate` (keep the value in `.env`, or create one) and every other secret stays in `.env`. It is rewritten after the compose step of each run, so it is there even when a later step fails. Reuse it with `dockersetup.exe --config <deploy dir>/dockersetup.yml`; `--backup-config` includes it.

**Show what a run would change, changing nothing:** `dockersetup.exe --plan [--deploy-dir C:/docker]` compares `<deploy dir>/dockersetup.yml` (or the file given with `--config`) with the deployment's files (`.metadata.json`, `.env`, the stack folders, the current templates) and prints what would be added, removed or changed: apps to add or remove, settings that differ from the `.env` (a value you edited by hand in a non-secret `.env` entry shows as "change ... back": the setup file wins), and a template update. Removing an app leaves it out of the generated files and keeps its data folder; its container is removed when its stack is started again; when it was the last app of its stack, the run stops that stack (`docker compose -p <stack> down --remove-orphans`, no `-v`) and moves `stacks/<stack>` to `stacks/.removed`. Paths such as the media folder compare equal whatever the slash style (`D:\Media` and `D:/Media`). Secret values and account names are never shown. It lists a service whose stack is on disk but whose container is not running as "start ..." (from one read-only `docker ps -a`; if docker cannot be reached the containers are unknown and nothing is listed; `--fast` skips the docker call). It also checks the links setup created (see `links_created` below): for each one it reads the app's list and runs the app's own `/test` (reads and `/test` calls only, never a change). A failing test shows as a broken link and a link you deleted in the app as `removed in the app`; these are reports and do not by themselves make the exit code `2`, and an app that does not answer is named under problems (`--fast` skips this check too). It writes nothing, changes no container, and it wins over any other flag given with it (`--generate-config`, `--backup-config`, `--defaults`). Exit code: `0` nothing to change, `2` changes pending, `1` error (no setup file, invalid file, unknown service, or a `.metadata.json` that cannot be read: the plan is not guessed from an unreadable state).

**Answer file schema** (YAML):

```yaml
version: 1                  # optional; absent means version 1
deploy_dir: C:/docker
selected_services:
  - sonarr
  - radarr
  - prowlarr
env:
  tz: UTC
  puid: "1000"
  pgid: "1000"
  datadrive: D:/Media
  http_username: admin
  http_password: generate   # "generate" produces a random password, or set one directly
  # Any other key is written to the .env as-is (UPPER_SNAKE_CASE names only), e.g. per-service fields:
  # SONARR_API_KEY: 0123456789abcdef
  # NOTIFIARR_API_KEY: generate
flags:
  seed_opt_in: true        # false skips seeding the free Prowlarr indexers and auto-download lists; omit it to seed
  skip_sections: []
  auto_install: true        # default when omitted: Docker/WSL2 are installed without prompting; false stops with an error instead
```

Notes:

*   `selected_services` keys are validated against the live plugin registry - an unknown key fails fast with the list of valid keys.
*   Besides `tz`, `puid`, `pgid`, `datadrive`, `http_username` and `http_password`, any `env:` key is passed through to the deployment's `.env` unchanged (and used for the matching per-service settings such as `NOTIFIARR_API_KEY` or `WIREGUARD_PRIVATE_KEY`). Key names must match `^[A-Z][A-Z0-9_]*$`; other names are ignored with a warning. Values must be a single-line string, number or boolean: a list, a mapping, or a value with a newline, carriage return or NUL fails fast. `DOCKERDIR`, `USERDIR`, `MYSQL_USER` and `CROWDSEC_ENABLED` are set by the installer and ignored (with a warning) if given. `MYSQL_PASSWORD` and `DB_PASS` are one shared value: giving either sets both. `generate` works for these too. A value in the answer file replaces the same key already in the `.env`.
*   Re-running over an existing deployment keeps the secrets already in its `.env` (database, MongoDB, Kopia, CrowdSec and management passwords, and per-service API keys/tokens); only missing ones are generated. `http_password: generate` keeps the existing password; a literal value replaces it.
*   Port conflicts are resolved without asking: a service whose port is taken moves to the next free port (recorded in the deployment's metadata and written to the `.env` as `<SERVICE>_PORT`). The run stops with an error if no free port is found.
*   `flags.seed_opt_in` is honoured: `false` skips the recommended-indexer and auto-download-list seeding, `true` or omitted seeds. Files written by older `--generate-config` versions (and copies of this example from before this change) say `false`, which now takes effect.
*   Unknown top-level or `flags` keys are rejected outright, so a typo in a hand-edited file surfaces immediately instead of silently doing nothing.
*   **This file can contain plaintext secrets.** `--generate-config` writes it with restrictive permissions (owner-only), but treat it like any other credentials file: don't commit it to version control.
*   `--config` runs the full pipeline (preflight -> service selection -> environment -> directories -> networks -> compose build -> deploy -> stitching -> verification) with console output but zero prompts, then prints a `PASS` / `PARTIAL` / `FAIL` summary and exits with a matching status code (0 for `PASS`, 1 otherwise). Run over an existing deployment, a config that no longer lists an app that is deployed would remove it (its container is stopped, its data folder is kept); an unattended run refuses that, names the apps and exits 1 unless `--yes` is given (check with `--plan` first). The check also looks at the stack folders on disk: a run that would stop a whole stack (no selected app belongs to it any more) is refused the same way even when `.metadata.json` is missing, corrupt or empty, and so is a run whose check cannot be made. `--defaults` follows the same rule (for example a preset run over stacks whose saved selection was lost). Additions and changes apply without `--yes`. In the interactive menu (option 1, existing deployment) you see the plan and confirm it before anything is applied (a plan with removals defaults to no); declining restores the previous selection. **Links you deleted stay deleted:** the download-client links (qBittorrent, SABnzbd to Sonarr/Radarr/Lidarr) and the Prowlarr application links that setup creates are recorded in `.metadata.json` (`links_created`, e.g. `qBittorrent->sonarr`). If you remove one inside the app, a re-run does not create it again and says `removed in the app, left as is`; run with `--relink` (together with `--config`, `--defaults` or in the menu) to create it again. `--relink` applies to that one command-line run only: a `DS_RELINK` variable inherited from the shell is ignored, and the GUI ignores the flag (it prints a note) so it never carries over to later deployments from the window. A link you made yourself under another name is never touched, and an app that cannot be reached is not treated as a deleted link. **Apps linked through a config file:** Recyclarr (`recyclarr.yml`), Unpackerr (`unpackerr.conf`), Notifiarr (`notifiarr.conf`), Homepage (`services.yaml` widgets, plus `widgets.yaml`, `bookmarks.yaml`, `docker.yaml`) and Cross-Seed (`config.js`: the deployed qBittorrent, Sonarr, Radarr and one Torznab URL per enabled Prowlarr torrent indexer) get their file in `appdata/<app>` after one run, for the selected apps only. A file is created when it is missing and rewritten only while it is still exactly what setup wrote last time (the SHA-256 is kept in `.metadata.json` under `generated_configs`); once you edit it, setup leaves it alone, and a file you delete stays deleted until `--relink`. Their links are recorded in `links_created` (e.g. `recyclarr->sonarr`). A file from before setup tracked it (an older version wrote it) is left as it is, whatever it holds; delete it and run setup again to have it written and tracked (for Homepage this is how the dashboard starts following a changed selection). Notifiarr's local links are written for you, but your notifiarr.com account API key is yours to paste into `NOTIFIARR_API_KEY` in `.env`; the Next Steps tab says so. **Apps linked through their own API or config.ini:** autobrr (`/api/downloaders`: qBittorrent and Sonarr/Radarr/Lidarr) and Cleanuparr v2 (download client and *arr instances; it keeps them in a database, so the old `config.json` is no longer written) have no login on first start, so setup creates their one account from `HTTP_USERNAME` / `HTTP_PASSWORD` (Cleanuparr: no 2FA, switch it on in its account settings; it needs a password of at least 8 characters). If the account already exists with other credentials, nothing is linked and the summary says so under Action Needed. Entries that already exist (same name, or same type and host) are kept, and links you deleted stay deleted until `--relink`. Mylar's `config.ini` (`appdata/mylar/config/mylar/config.ini`) gets qBittorrent and/or SABnzbd and an API key (so Prowlarr can add Mylar as an application) while Mylar's container is stopped for the edit; only unset values are filled, a client you picked yourself is left alone. Homarr cannot be seeded before its admin account exists: the Next Steps tab tells you to add the integrations under Management > Integrations. **Deleting the data of removed apps:** a removal keeps the data folder. `--purge` (with `--config`, `--defaults` or in the menu) also deletes, for each app the run removes, its `appdata` folder (found from the app's compose template, e.g. `appdata/qbit` for qBittorrent; a folder an app that stays also uses is kept) and its named docker volumes (`docker volume rm`, only after the app's container is gone; if it still runs, or docker cannot be asked, the data is kept and the run exits 1). It cannot be undone. In the menu it is a second confirmation after the removal one (default: no); an unattended run refuses it without `--yes`. Never deleted: anything that resolves outside `<deploy dir>/appdata`. `--plan --purge` lists what would be deleted (without the flag a plan never mentions it). The GUI ignores the flag (it prints a note).
*   On Linux, when the setup installs Docker for you and adds your user to the `docker` group, it carries on in the same run: it re-runs the same command under the new group with `sg docker -c ...` and exits with that run's status (128 plus the signal number if it was killed by a signal; the original process shows no second "Press Enter" prompt), so no re-login is needed (the re-run starts again from the first step; a prompt-driven run asks its early questions twice). Without `sg`, or in the GUI, it stops with the log-out/log-in advice, and an unattended run registers the resume entry described below first. Files the re-run creates belong to the `docker` group, not your usual one.
*   If the setup has to stop for a reboot or re-login (WSL2 on Windows, or Docker Desktop that is not yet on `PATH` after its install), an unattended run (`auto_install` true, the default) registers a one-time resume entry that runs the same command with the same `--config` file (made an absolute path) and the same `--defaults` flag, if the run had one, after your next login, and adds `--resumed`. On Windows that is a `RunOnce` value under `HKCU`; on Linux it is a run-once systemd unit, `dockersetup-resume.service` (`Type=exec`, so a long setup run does not hold up boot) (a system unit in `/etc/systemd/system` when run as root, otherwise a user unit in `~/.config/systemd/user`, which only starts with your user session: that resume runs at your next login, not at boot, and the setup does not enable lingering, so if nobody logs in after the reboot, re-run it by hand). The Linux unit runs once and removes itself; the Windows value is deleted by Windows when it runs, and both are also cleared after a successful preflight. A run started by a resume entry never registers another one, so a setup that keeps needing a reboot cannot loop. Interactive runs ask before registering the Windows entry. Windows limits a RunOnce command to 260 characters; if the command (interpreter, script and absolute answer-file path) is longer, no entry is registered and the setup prints the command to re-run by hand after the reboot. On Windows the resumed run starts without Administrator rights and so shows the UAC prompt at login (see above); fully unattended resume needs a session that is already elevated or UAC set to not prompt.

You can also verify an existing deployment at any time from the main menu (`Verify Deployment`), which checks each selected service's container status, HTTP responsiveness, and any auto-stitch results, and prints a color-coded report. Services that are still starting are re-checked for up to a minute before they count as failed, and a failed service includes the last 20 lines of its container log (with passwords, tokens and API keys masked). The extra checks, pauses and log fetches share a 2 minute limit.

---

## Service Catalog

### Minimal Setup (Core Media)
Plex, Jellyfin, Tautulli, Sonarr, Radarr, Lidarr, Bazarr, Prowlarr, FlareSolverr, qBittorrent, SABnzbd, Seerr, Recyclarr, Watchtower, Docker-Prune, Homepage.

Jellyfin libraries are created for you (Movies, TV, Music, plus Anime with Sonarr and Audiobooks with Audiobookshelf) once the Jellyfin API key exists; existing libraries are never duplicated.

Bazarr is set up with an English subtitle profile as the default for series and movies. It does not add subtitle providers (they need accounts): pick yours under Bazarr Settings > Providers.

Bazarr is linked to Sonarr and Radarr automatically, unless you already set one up in Bazarr yourself (switched on and pointing at another host): that one is left untouched.

Watchtower updates the containers this setup created automatically once a day at 04:17 (your timezone) and removes the old images. To change the time, set `WATCHTOWER_SCHEDULE` in your `.env` (a cron expression, default `0 17 4 * * *`); to make it only report new images, set `WATCHTOWER_MONITOR_ONLY=true`. Re-run the setup after changing either so the stack files are regenerated. Containers that must not be updated blindly opt out with the `com.centurylinklabs.watchtower.enable=false` label and are never touched by Watchtower: the database services (PostgreSQL, MariaDB, MongoDB, whose major upgrades need a manual step), Nextcloud (it can only be upgraded one major version at a time, and `latest` can jump several), Immich (its releases can have breaking changes you should read first), Pi-hole (v5 to v6 needs a migration), AdGuard Home, authentik (upgrades must follow the sequence of major releases), Seafile, Paperless-ngx (breaking changes come with a migration guide) and Kasm (recreating the container does not upgrade Kasm; its installer has to run). Docker-Prune is excluded too, so Watchtower never recreates it while it is pruning. Update those yourself with `docker compose pull` and `docker compose up -d`. Watchtower runs with `WATCHTOWER_LABEL_ENABLE=true` and every service this setup generates carries `com.centurylinklabs.watchtower.enable=true`, so the other containers on your Docker host are never updated by it; to include one of your own, add that label (set to `true`) to it.

### Advanced Add-ons
*   **Security:** CrowdSec (LAPI + NPM Integration), Vaultwarden (Bitwarden), Authelia, Authentik, Pocket ID.
*   **Networking:** Nginx Proxy Manager Plus (NPMplus), Caddy, Tailscale VPN, Cloudflare DDNS, Cloudflare Tunnel, Home Assistant, Dashy, Glance, Homarr.
*   **Media & Music:** Navidrome (Music Server), Audiobookshelf (Books/Podcasts), Calibre-Web, Komga, FileFlows, Jellystat, Wizarr.
*   **Management:** Portainer, Dockge, Uptime Kuma, Beszel, Netdata, Scrutiny (HDD Health), Notifiarr.
*   **Downloads:** Unpackerr, Cleanuparr, Autobrr, Cross-Seed.
*   **Productivity:** Immich (Photos), Paperless-ngx, Syncthing, CloudCmd, FileBrowser, Stirling PDF, Mealie, IT-Tools, Code-Server, Dokploy, Docmost, SFTPGo, Firefly III, Changedetection.io, TriliumNext Notes, SearXNG, Karakeep.
*   **Games:** Valheim, Satisfactory, Enshrouded, Modded Terraria, Hkserver (Hollow Knight Multiplayer).

---

## Backup and Restore of the Configuration

```bash
# Back up .env, .metadata.json, dockersetup.yml and the stack compose files (not appdata)
dockersetup.exe --backup-config [--deploy-dir C:/docker]

# Restore them from a backup (asks first; add --yes when there is no terminal)
dockersetup.exe --restore-config C:/docker/backups/dockersetup-config-20261208-130405.zip [--yes]
```

*   The zip goes to `<deploy dir>/backups/` and **contains secrets** (the `.env` passwords and API keys): keep it private and do not commit it. The zip and the `backups/` folder are restricted to the owner.
*   A restore first saves the current files as `dockersetup-pre-restore-*.zip` in the same folder, then overwrites `.env`, `.metadata.json` and the stack files (`.env` and `.metadata.json` are written owner-only, the compose files keep the permissions of the file they replace, or 0644 for a new one; and none is replaced unless every file could be written first). If a file cannot be replaced (for example it is locked by another program), the files already replaced are put back from that pre-restore zip, leftover temporary files and folders the restore created are removed, and the command exits with a message naming the zip. Re-run the setup afterwards to apply them.
*   Your apps' own data (`appdata`) is not part of this backup; Kopia (if selected) covers that.

---

## How to Add a New Service

To add a new application to the DockerSetup stack, you only need to create a single Python file under [src/apps/](./src/apps/). The application loader dynamically registers any class inheriting from `BaseApp`.

### Steps:
1. Create a new python file in `src/apps/<service_key>.py`.
2. Define a class inheriting from `BaseApp`.
3. Set properties: `key`, `name`, `port`, `category`, `description`, and `stack_group`.
4. (Optional) Set `exclusivity_group` if the service conflicts with others (e.g. `"reverse_proxy"`).
5. (Optional) Set `required_database_type` (e.g. `"postgres"`) to trigger automatic database companion selection.
6. Implement `get_compose_template(self)` to return the Docker Compose YAML segment. Use `{self.get_appdata_dir()}` to reference volume storage.

### Code Template:
```python
from src.apps.base_app import BaseApp

class MyNewServiceApp(BaseApp):
    key = "mynewservice"
    name = "My New Service"
    port = 8080
    
    # Category: e.g. "media", "tools", "networking", "security", "games"
    category = "tools"
    description = "A short description of what my new service does."
    
    # Stack Group: e.g. "core", "companion", "security", "networking", "media", "management", "productivity", "games"
    stack_group = "maintenance"
    
    # Optional settings
    # exclusivity_group: e.g. "reverse_proxy" if only one from this group can be selected
    exclusivity_group = None
    
    # required_database_type: e.g. "postgres" to auto-select and link a database companion
    required_database_type = None

    def get_compose_template(self) -> str:
        return f"""  mynewservice:
    image: mynewservice/image:latest
    container_name: mynewservice
    <<: *common-keys-apps
    volumes:
      - {self.get_appdata_dir()}:/config
    ports:
      - 8080:8080
"""
```

---

## Maintenance & Compilation

### Self-Updates
The installer checks for updates on launch. If a new version is available, it pulls changes and swaps binaries cleanly if running from a compiled executable.

### Update apps
Run `python dockersetup.py` or the compiled binary and choose **Update apps** over an existing deployment (the GUI's **Update** button): it plans, asks, then applies the setup file and updates from `templates.yml` to your existing configuration files without data loss.

### Force Update Containers
Run the main setup script and select Force Update to trigger a fresh image pull and restart of all configured services.

### Build Executables
To build standalone binary executables (a `.exe` for Windows or an ELF binary for Linux):
```bash
python build_bin.py
```
This automates PyInstaller configuration. On a Windows host, if Docker is running, it will also spin up a container to build the Linux executable for cross-compilation.

### Running Tests
To run the automated pytest suite:
```bash
pytest tests/test_runtime.py
```

---

## Notes for Plex Users
*   **Plex Claim:** Get your token from [plex.tv/claim](https://www.plex.tv/claim) to automatically sign in your server.
*   **Transcoding:** The Plex template is pre-configured with `NVIDIA_VISIBLE_DEVICES=all` for hardware acceleration support.
