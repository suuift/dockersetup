# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]
### Added
- **[Linking]** autobrr, Cleanuparr and Mylar are linked after one run. autobrr and Cleanuparr v2 get their one account created from `HTTP_USERNAME` / `HTTP_PASSWORD` when none exists, then qBittorrent (`qbit` or `qbit-vpn`) and Sonarr/Radarr/Lidarr are added through their REST APIs (existing entries kept, deleted links stay deleted until `--relink`, an account with other credentials becomes an Action Needed line). Cleanuparr's `config.json` was ignored by v2 and is no longer written. Mylar's `config.ini` gets qBittorrent and/or SABnzbd plus an API key (container stopped around the edit, only unset values filled), which also makes the existing Prowlarr application link for Mylar work; Mylar's non-existent `/api/v1` login call was removed. Homarr has no way to be seeded before its admin account exists, so it gets a Next Steps item.
- **[Linking]** Recyclarr, Unpackerr, Notifiarr, Homepage and Cross-Seed are linked to the selected apps after one run, through a config file in `appdata/<app>` that is created when missing and never overwritten once you edited it (what setup wrote is tracked by SHA-256 in `.metadata.json` `generated_configs`; a deleted file stays deleted until `--relink`). Their links are recorded in `links_created` and ignored by the `--plan` link probe. Unpackerr now reads `unpackerr.conf` (only the selected Sonarr/Radarr/Lidarr) instead of compose environment keys that were empty on the first run, and is restarted when the file is written. Notifiarr gets `notifiarr.conf` with the local Sonarr/Radarr/Lidarr/Prowlarr; a missing notifiarr.com account key is an Action Needed entry and a Next Steps item. Homepage no longer rewrites `services.yaml`, `widgets.yaml`, `bookmarks.yaml` or `docker.yaml` you changed. Cross-Seed's `config.js` now lists the deployed qBittorrent (URL-encoded login), Sonarr, Radarr and one real Torznab URL per enabled Prowlarr torrent indexer (the old `{indexer_id}` placeholder was never valid), and no longer lists a qBittorrent that is not deployed. Recyclarr, Unpackerr, Notifiarr, Homepage and Cross-Seed files from before this change are left as they are (Homepage's too: its files do not follow a changed selection until you delete them and run setup again; the Next Steps tab says so).
- **[Linking]** The Cross-Seed `config.js` setup writes is checked against the v6 option names (`torrentClients`, `linkDirs`, `action`; none of the removed or renamed `dataCategory`, `apiAuth`, `includeEpisodes`), both the file written before start and the one rewritten after it.
- **[Linking]** Cross-Seed (`config.js`), Unpackerr (`unpackerr.conf`) and Notifiarr (`notifiarr.conf`) no longer lose their link to a default file the image generates on first start: when the file is missing, setup now writes it before any container starts (placeholder `PENDING_<APP>_API_KEY` keys; the stitching after start rewrites it with the real keys, as long as nobody edited it). A file nobody tracked that appeared at or after the start of this run is taken to be image-generated and is replaced; an older untracked file, and any file whose content differs from what setup recorded, stays yours.
- **[Linux]** After the setup installs Docker and runs `usermod -aG docker`, it now continues in the same run by re-running itself under the new group (`sg docker -c ...`) instead of asking you to log out and back in, and exits with that run's status (128 plus the signal number if it was killed) without a second "Press Enter" prompt. A failed `usermod` is reported with its exit code. Without `sg` (or in the GUI) the log-out advice remains, with a resume entry registered first for unattended runs.
- **[Windows]** Started without Administrator rights, the setup now asks for them through the UAC prompt (it re-launches itself with the same arguments plus `--elevated`, using `ShellExecuteExW` `runas`) as the README promised, instead of stopping with an error. The original process waits for the elevated copy and exits with its exit code, without a "Press Enter" prompt of its own. Declining the prompt gives the existing "Administrative privileges required" error. The elevated copy never asks again, so a policy that blocks elevation cannot loop. `--generate-config` and test mode do not prompt.
- **[Unattended]** A setup that has to stop for a reboot or re-login now resumes by itself on both platforms: Windows keeps its `RunOnce` entry and Linux gets a run-once systemd unit (`dockersetup-resume.service`, `Type=exec` so it does not hold up boot; system unit as root, user unit otherwise; a user unit resumes at your next login, not at boot, and the setup says so when it registers it) that re-runs the same command and `--config` file once and removes itself. The command now uses an absolute answer-file path and a `--resumed` marker, and a resumed run never registers another entry (no reboot loop). Docker Desktop that is installed but not yet on `PATH` also registers a resume entry in an unattended run. A Windows `RunOnce` command over its 260-character limit is not registered; the setup warns and prints the command to run by hand.
- **[Unattended]** In answer-file mode `flags.auto_install` now defaults to `true`, so a clean machine gets Docker (and WSL2 on Windows) installed without extra setup; an explicit `auto_install: false` still stops with the install instructions. Interactive and GUI runs are unchanged, and `--generate-config` writes `auto_install: true`.
- **[Unattended]** Any `env:` key in an answer file (UPPER_SNAKE_CASE) is now written to the `.env`, and feeds the matching per-service setting, instead of being accepted and dropped. Previously only `tz`, `puid`, `pgid`, `datadrive`, `http_username` and `http_password` had an effect. Invalid key names are rejected when the file is loaded.
- **[Plex]** Without a `PLEX_TOKEN` the Plex step now records an Action Needed entry that explains how to get the token (library creation, the Sonarr/Radarr notification and the watchlist are skipped until it is set). Verification shows it as INFO, not a failure.
- **[qBittorrent]** The web UI no longer starts with a random password you have to read from `docker logs`. When neither `HTTP_PASSWORD` nor the legacy login works on a first boot, dockersetup stops the `qbit` container, writes `WebUI\Username` and `WebUI\Password_PBKDF2` (PBKDF2-HMAC-SHA512, as qBittorrent stores it) into `appdata/qbit/config/qBittorrent/qBittorrent.conf`, and starts it again. It does this at most once (marker file `.dockersetup-qbit-seeded`) and never touches a conf that already has a password (the current `Password_PBKDF2` or a legacy `Password_ha1` line). Applies to the linuxserver `qbittorrent` app only, not `qbittorrent-vpn`.
- **[qBittorrent]** The qBittorrent stitching step (login securing and the Sonarr/Radarr/Lidarr download-client link) was never running: it required an API key that qBittorrent does not have. It now runs for any selected qBittorrent app. The login check and first-boot seeding also run with the minimal tier and with SSO (only the management-credential change is skipped there), and the link uses the login that was verified to work. If no login works (a password you set yourself, or the VPN variant), the link is skipped and an Action Needed entry says how to add the client by hand; the link is never created with the unverified legacy `admin/adminadmin` login.
- **[Kopia]** The backup repository is now created automatically: after start, `kopia-setup.sh` runs through `docker exec` (non-interactive, password passed by name so it never appears on a command line), and the Kopia server is restarted so it opens the new repository. It skips when `kopia repository status` already succeeds. The first snapshot of appdata and `.env` is a separate script (`kopia-snapshot.sh`) that is started detached after the server restart, so a large appdata cannot time out the setup; only the repository create/connect has to succeed. The Action Needed entry now appears only if that fails. The Kopia container also receives `KOPIA_PASSWORD` (the image does not persist it), every `kopia` command (the status check and `kopia-setup.sh`) names the server's config file `/app/config/repository.config` explicitly instead of relying on the image's default, and `kopia-setup.sh` is written with LF line endings (Windows hosts used to produce CRLF, which `sh` rejects).
- **[Kopia]** `kopia-setup.sh` now applies the daily snapshot interval (`--snapshot-interval=24h`, from the 86400 s in `snapshot-policy.json`) in its `policy set --global` call; before, only retention was set and the server had no schedule, although the script's closing message said it would keep taking scheduled snapshots.
- **[Kopia]** The detached first snapshot no longer loses its output: `kopia-snapshot.sh` is started through `sh -c` with stdout/stderr appended to `appdata/kopia/logs/dockersetup-first-snapshot.log` (the `/app/logs` volume), and both the results line and the manual Action Needed text name that file.
- **[qBittorrent]** If the login cannot be verified again after the management credentials were changed, the download-client link is skipped (with the usual `docker logs` Action Needed entry) instead of being created with the pre-change credential, which is no longer valid.
- **[Kopia]** When the repository already exists, dockersetup now still applies the global policy (retention plus `--snapshot-interval=24h`) through `docker exec`, so installs created before the daily schedule existed get it on the next run. A failure is only logged, not recorded as a setup failure.
- **[Kopia]** The manual Action Needed text for the first snapshot now says dockersetup did not start it, that its output appears in the terminal where you run `kopia-snapshot.sh`, and that `dockersetup-first-snapshot.log` is only written when dockersetup starts the snapshot itself.
- **[qBittorrent]** When the login fails after the management credentials were sent, the Action Needed text now says the change may have applied and to log in with `HTTP_PASSWORD` from `.env` (the `docker logs` hint stays as the fallback), and the results no longer claim "Secured qBittorrent".
- **[Verify]** Deployment verification now attributes a stitching failure to exactly the app named before the first `:`; a prefix match used to count `qBittorrent-VPN: ...` failures against `qbittorrent`.
- **[Seerr]** First sign-in is now completed automatically for Jellyfin (and Plex with a `PLEX_TOKEN`): after the sign-in dockersetup calls Seerr's `/settings/initialize` with the admin API key, so the browser opens the dashboard instead of the setup wizard (the call was made before sign-in, where Seerr always rejects it). A re-run against a Seerr that already stores the Jellyfin host no longer fails with "hostname already configured". When no sign-in is possible there is one Action Needed entry with the exact steps for the selected media server.
- **[CLI]** `--backup-config` writes a timestamped zip (`<deploy dir>/backups/dockersetup-config-YYYYMMDD-HHMMSS.zip`) of the `.env`, `.metadata.json` and every stack's `docker-compose.yml` and `.env` (not appdata), restricted to the owner, and warns that it contains secrets. `--restore-config <zip>` restores those files after a confirmation (headless runs, with no terminal or `DS_HEADLESS=true`, need `--yes`), after saving the current files as `dockersetup-pre-restore-*.zip`; a zip with any other entry is rejected before anything is written. The folder comes from `--deploy-dir`, then `DEPLOY_DIR`, then the default deployment folder.
- **[CLI]** `--restore-config` no longer leaves a half-restored deployment when a file cannot be replaced (for example a locked file): the files already replaced are put back from the pre-restore zip, temporary files and the stack folders the restore created are removed, and the command exits with code 1 and a message that names the pre-restore zip, instead of a traceback. On a folder with no `.env` (no pre-restore zip is made) the files the restore created are deleted and the message says there is no pre-restore backup.
- **[CLI]** `--restore-config` only makes `.env` and `.metadata.json` owner-only; restored compose files keep the permissions of the file they replace (0644 when it is a new file; on Windows they inherit the folder's access rules) instead of becoming unreadable to other users and to anything running as a different account.
- **[Setup file]** Every run (GUI, wizard, `--config`, `--defaults`) now ends by saving `<deploy dir>/dockersetup.yml`: the apps and the non-secret choices (time zone, PUID/PGID, media folder, user name, port overrides, non-secret per-service settings, seeding on or off) in the answer-file format, with a new optional `version: 1` line. Secrets are never written to it; `http_password` is `generate`. It is written after the compose step, so a failed later step still leaves it. Re-run with `--config <deploy dir>/dockersetup.yml`.
- **[CLI]** `--backup-config` now also includes the setup file `dockersetup.yml`, and `--restore-config` restores it.
- **[CLI]** New `--plan`: compares the setup file (`<deploy dir>/dockersetup.yml`, or `--config <file>`) with the deployment's files and prints what a run would add, remove or change, without writing anything or calling docker. Exit code 0 = nothing to change, 2 = changes pending, 1 = error (also when `.metadata.json` cannot be read). It wins over `--generate-config` and the other flags; media-folder paths compare equal whatever the slash style; a removal says what a run really does with the container; account names (`*_USER`, `*_USERNAME`) are not written to the setup file or shown.
- **[CLI]** `--plan` also asks docker (one read-only `docker ps -a`) which compose containers exist and lists a service of a stack on disk whose container is not running as "start ..." (exit code 2). Docker that cannot be reached means unknown, not stopped, so nothing is listed; `--plan --fast` does not call docker. `--plan` still changes no container and writes no file.
- **[CLI]** `--plan` no longer says a run leaves the container of a stack's last removed app running: a run stops and retires that stack (data kept), and the plan and README now say so.
- **[CLI]** A link setup created (download client to Sonarr/Radarr/Lidarr, Prowlarr to its apps) is recorded in `.metadata.json` as `links_created`. If you delete it inside the app, a re-run now leaves it deleted and reports `removed in the app, left as is` instead of creating it again; the new `--relink` flag creates it again. A link found already in place is recorded too; an app whose list cannot be read is not treated as a deleted link; links of an app that is no longer selected are forgotten.
- **[CLI]** `--relink` is limited to the command-line run that was given the flag: a `DS_RELINK` inherited from the shell is cleared, and the GUI ignores the flag (with a note) so it cannot stay switched on for later deployments from the window.
- **[CLI]** `--config` over an existing deployment no longer removes apps silently: when the file leaves out an app that is deployed, the run lists the apps and exits 1 without changing anything unless `--yes` is given (additions and setting changes still apply without a prompt; removals keep the data folder). In the interactive menu (option 1 over an existing deployment) the apps dropped from the selection are listed and need a confirmation; declining restores the previous selection and applies nothing.
- **[CLI]** The `--config` removal check no longer depends on `.metadata.json`: it also refuses (without `--yes`) when the run would stop and retire a stack folder that no selected app belongs to, with a missing, corrupt or empty `.metadata.json`, and when the check itself fails. `--defaults` is held to the same rule. The interactive menu's removal confirmation now compares against the selection from before the wizard rewrote it (it never fired before), and a Full Reset is not treated as a removal.
- **[CLI]** `--plan` now also looks at the links setup created (the `links_created` in `.metadata.json`) inside their apps: it reads the app's list and runs the app's own `/test` for each link, and nothing else (no PUT, no DELETE, no POST except to `/test`). A link whose test fails is listed as `broken`, a link that is gone from the app as `removed in the app` (with the `--relink` hint); both are reports only, so they do not by themselves make the exit code 2. An app that is down, slow, has no API key on disk or answers with an error is named in the problems and never stops the plan; error text is redacted so no API key is printed. `--plan --fast` skips the probe (and the docker call).
- **[CLI]** New `--purge`: a removal still keeps the app's data, and `--purge` also deletes it for the apps the run removes: their `appdata` folder(s), found from the app's compose template (qBittorrent keeps its data in `appdata/qbit`; a folder an app that stays also uses is kept), and their named docker volumes (`docker volume rm`, never `compose down -v`). It runs after the stacks are applied and only when the app's container is gone (still running, or docker not reachable: the data is kept and the run exits 1). Nothing outside `<deploy dir>/appdata` is ever deleted: a folder that resolves elsewhere (a link, `..`) is refused. In the interactive menu it is its own confirmation after the removal one (default: no); `--config` / `--defaults` refuse it without `--yes`; the GUI ignores the flag. `--plan --purge` lists the data that would be deleted; without the flag a plan never mentions it.
- **[GUI]** The "Existing Deployment Found" dialog now offers **Change setup** and **Update** besides Full Reset. Change setup opens the Services and Credentials pages filled in from `<deploy dir>/dockersetup.yml` (the saved metadata when there is no file) and its Credentials page leads to a new **Review Plan** page instead of straight to Deploy; Update goes straight to Review Plan for what the setup file says. Review Plan shows the same plan as `--plan` (apps to add, apps to remove with their data kept, containers to start, links to look at, settings changed back) and is worked out in a background thread, so the window stays usable while it asks docker and the apps. Nothing is saved before you apply: Change setup reads the form without writing the metadata, so the plan compares against the deployment as it is. A plan that removes apps needs an explicit confirm box before Apply and Deploy is enabled (the controller refuses without it too). Apply saves the reviewed selection and settings (Update: the setup file's) and runs the usual pipeline. `--purge` still applies to command-line runs only.
- **[Setup]** Run once, re-run to change, finished: the old entry points now end in the plan. **GUI:** the "Existing Deployment Found" dialog is Change setup, Update, Full Reset and Change Directory; Fast Upgrade is now Update and Modify Selections is now Change setup, and the two classic buttons are gone (an Update of a deployment with nothing selected shows its error on Review Plan and cannot be applied, as Fast Upgrade used to refuse with a message). **Menu (option 1 over an existing deployment):** `[1] Change setup` opens the service wizard on the apps in `<deploy dir>/dockersetup.yml` (the checklists show them and an unchecked app is really taken out; add-ons offered before are not offered again), `[2] Update apps` takes the file as it is; both print the plan, ask one confirmation (default no when apps are removed; `--purge` then asks for the data separately) and only then save the selection and the settings the plan showed (a setting changed in the file is written to `.env`). Declining changes nothing; an unknown answer cancels instead of running. **`--defaults`** over a deployment applies its `dockersetup.yml` (replacing "keep the saved services"; a deployment without the file keeps its saved services until a run writes it; a fresh folder gets the preset), prints the plan, and still goes through the removal and purge checks; it applies to the folder it was started for even if the file was written for another path. **`--generate-config [path]`** copies `<deploy dir>/dockersetup.yml` (from `DEPLOY_DIR` or `--deploy-dir`) when there is one, else writes the sample as before.
- **[Setup]** One run at a time: a run (GUI deploy, `--config`, `--defaults`, the menu) takes `<deploy dir>/.dockersetup.lock` (process id and start time) before it changes anything and removes it at the end. A second run stops with a message naming the first; a lock whose process is gone is taken over. `--plan` only reads and never takes it.
- **[Setup]** The run lock now also covers Full Reset (menu and GUI) and `--restore-config` (not `--backup-config`, which only reads): they refuse with the same message when another run holds the lock, and free it when they end. A stale lock is taken over under a `<lock>.takeover` guard after it is checked again, so two runs that see the same stale lock cannot delete each other's fresh lock, and a lock is no longer left behind when the setup between taking it and the guarded block raises (log file setup in the menu, seed opt-in or widget setup in the GUI).
- **[CLI]** `--purge` only deletes folders the app owns: a read-only mount (crowdsec reads `appdata/npm/logs:ro`) and a folder another catalog app keeps its data in are never targeted, whether or not that other app is selected. Purging crowdsec used to target `appdata/npm` when npm was not selected.
### Changed
- **[Bazarr]** Bazarr now starts with an `English` language profile (English enabled, existing profiles and enabled languages kept) that is the default profile for new series and movies, set through Bazarr's settings API. It is checked before it is created: an existing profile named English is reused, a default profile you already configured is never replaced, and one you switched off stays off (the default is only set while no default profile is configured), and a re-run posts nothing. No subtitle provider is configured (they need accounts): add one under Bazarr Settings > Providers or no subtitles will be downloaded. The profile applies to series and movies Bazarr imports from now on; ones it already has keep their profile.
- **[Jellyfin]** Jellyfin now also gets an `Anime` library (type TV Shows, `/anime`) when Sonarr is selected and an `Audiobooks` library (type Books, `/audiobooks`) when Audiobookshelf is selected, next to the existing Movies/TV/Music ones; those are the services whose setup creates the folders. Libraries are checked before they are created, by path and now also by name, so a re-run or a library you already made under the same name is left alone.
- **[Watchtower]** Watchtower now only updates the containers this setup generated: it runs with `WATCHTOWER_LABEL_ENABLE=true` (only containers whose `com.centurylinklabs.watchtower.enable` label is `true` are monitored) and every generated service carries that label as `true`, except the opted-out ones, which keep `false`. Your other containers on the same Docker host are never updated by it; add the label (`true`) to one of them to include it. **An existing deployment gets the labels the next time its compose files are regenerated; until then its Watchtower still updates every container on the host, so regenerate before relying on this.**
- **[Watchtower]** The services that must not be updated blindly now carry the `com.centurylinklabs.watchtower.enable=false` label (the opt-out the Watchtower docs describe), so the automatic updates skip them: PostgreSQL, MariaDB and MongoDB (major upgrades need a manual step; the `mongo` and `mariadb` images are on `latest`), Nextcloud (the image only supports upgrading one major version at a time), Immich (read the release notes for breaking changes first), Pi-hole, AdGuard Home, authentik (its docs say not to skip major releases), Seafile, Paperless-ngx and Kasm (its docs say recreating the container does not upgrade it). Docker-Prune is also opted out, so Watchtower never recreates it in the middle of a prune. Update these by hand with `docker compose pull` and `docker compose up -d`. **An existing deployment gets the label the next time its compose file is regenerated; until then Watchtower can still update them.** Meilisearch (Karakeep) is not opted out: it is pinned to an exact version tag, so Watchtower cannot move it to a new version.
- **[Watchtower]** Watchtower now updates your containers automatically (this replaces the monitor-only default of the previous change). `WATCHTOWER_MONITOR_ONLY` defaults to `false` in its compose file, old images are removed after an update (`WATCHTOWER_CLEANUP`), and it checks once a day at 04:17 in your timezone (`WATCHTOWER_SCHEDULE`, a cron expression, default `0 17 4 * * *`; minute 17 because the Watchtower docs say shared registry buckets such as GHCR, used for `lscr.io` images, are empty at the start of every hour) instead of the Watchtower default of one check every 24 hours counted from when the container started (that is what the setup used before: it set no schedule or interval, and the Watchtower docs give `WATCHTOWER_POLL_INTERVAL` a default of 86400 seconds). An explicit `WATCHTOWER_MONITOR_ONLY=true` in the `.env` still wins and keeps it report-only; set `WATCHTOWER_SCHEDULE` in the `.env` to change the time. It is still part of the default (Minimal) selection. **An existing Watchtower deployment starts updating containers the next time its compose file is regenerated; set `WATCHTOWER_MONITOR_ONLY=true` first if you do not want that.** The app description in the selection list says the same. The stack has no notification settings, so add `WATCHTOWER_NOTIFICATION_URL` to the Watchtower service yourself if you want alerts.
- **[Verify]** The post-deploy check re-probes services that are not running or whose port is closed with a bounded backoff (2, 4, 8, 16, 30 s, shared by all services) before reporting WARN/FAIL, and FAIL rows now carry the last 20 lines of `docker logs` (shown under the table and stored in `last_verification`).
- **[Auto-configure]** Apps whose stitching reported a failure are re-run once after a 30 s delay; failures that succeed on the second pass are cleared and persistent ones are reported once. Expected one-time manual steps (Kopia init, Seerr sign-in, missing Plex token) do not trigger a retry.
- **[Setup]** Fewer questions: PUID/PGID default to the invoking user's uid/gid (the `SUDO_UID` user and that user's passwd primary group first, `1000` on Windows) in the CLI wizard and the GUI form alike (the GUI used to always show 1000), and the GUI pre-fills a generated management password (and its confirmation) when none is saved. The timezone was already accepted without a confirm in headless and answer-file mode; a test now pins that.
- **[Setup]** `--defaults` flag: deploys the recommended (minimal) preset into the default deployment folder with every detectable or default value accepted and zero prompts (same exit code as `--config`); over an existing deployment it keeps the selected services and upgrades. Pressing Enter at the interactive existing-deployment menu now picks the upgrade ([2]) instead of cancelling; Q or 4 cancel. The Windows resume-after-reboot entry keeps `--defaults`. (No GUI button: the GUI already has Fast Upgrade for existing deployments.)
- **[Unattended]** `--generate-config` now writes a fully commented template: every supported answer-file key with a one-line explanation, the list of valid service keys, the recommended (minimal) service preset instead of three arbitrary services, the timezone and PUID/PGID detected on this machine instead of fixed `UTC`/`1000`, and the optional per-service settings of the selected services as commented lines (secrets stay blank, never generated or copied). It works with no deployment. The same template backs the GUI's Export Config. Existing-deployment exports read the `.env` with the shared reader, so a quoted value no longer keeps its quotes.
- **[Preflight]** The low-disk warning now scales with the selected services (a documented per-service estimate in `SERVICE_DISK_GB`, 2 GB base, 0.5 GB for unlisted apps; 10 GB when nothing is selected) instead of a flat 10 GB. It is still a warning. **[GPU]** The GPU is detected (`nvidia-smi` on PATH, `/dev/dri` present) and recorded in the metadata. Plex and Jellyfin only get hardware-transcoding settings when one is found: an Intel/AMD `/dev/dri` device is mapped (asked in the interactive CLI, enabled without asking in unattended runs); NVIDIA (`runtime: nvidia`) is only offered interactively, default no, because it needs the NVIDIA Container Toolkit. Plex no longer carries a hard-coded `NVIDIA_VISIBLE_DEVICES=all`. **[Network]** In unattended runs a clash on the `npm_proxy` (192.168.89.0/24) or `media-internal` (192.168.90.0/24) subnet moves that network to the next free /24 (also when docker only reports the overlap on create) instead of failing; the chosen subnets are recorded and the NPM plus static address follows. Interactive runs still stop with the docker error.
- **[Setup]** The PGID default is now the user's primary group from the passwd database (under `sudo`, the `SUDO_UID` user's), in the CLI wizard and the GUI form. It used `os.getgid()`, which is the docker group when the setup is re-run under `sg docker` or `newgrp docker`, so files ended up group-owned by `docker`.
### Fixed
- **[Setup]** The run lock is safer when several runs share a folder. On Windows, creating the lock or its `.takeover` guard just after another run removed it raised `PermissionError` instead of refusing the second run; it is now retried like an existing file (40 attempts, 0.05 s apart), and a folder that stays unwritable ends with a clear "access was denied" message in the CLI, the GUI ("Run Lock Unavailable") and `--restore-config`, not "another run". Deleting the lock, on release and when taking over a stale one, is retried while another run has the file open to read it, so a lock is no longer left behind holding a live pid (which refused every later run, including your own); if it still cannot be deleted it is marked released (pid 0) and a warning is logged. A taker that finds the stale lock already gone no longer removes the fresh lock a run created meanwhile, and a guard left by an interrupted takeover is named in the message (retry in about 30 s) instead of "keeps being recreated".
- **[Logging]** The GUI keeps the previous run's log again: on Windows the start-up rotation of `setup.log` to `setup.old.log` ran after the log file was already open, so the rename failed silently and the next step emptied `setup.log`, losing the old log. It now rotates before opening the log, closes a handler already on that file first, and a failed rotation leaves the old lines in place. Log handlers that are replaced are also closed, so they no longer keep `setup.log` locked.
- **[Logging]** `setup.log` is written for the whole run again. Starting an install or unattended run clears the log, which dropped the file handler and never rebuilt it (the always-attached GUI log handler hid that no handlers were left), so every line after "Initializing install..." was missing from `setup.log`.
- **[Mylar]** Setup no longer replaces a watch folder you set up in Mylar with qBittorrent: `torrent_downloader = 0` is mylar3's default as well as the watch-folder choice, so it is only replaced while no `local_watchdir` is set (verified against mylar3's `config.py`: defaults `nzb_downloader` 3 = none, `torrent_downloader` 0 = watch folder). An absent or empty value is filled; any other client you picked stays.
- **[Cleanuparr]** When Cleanuparr already has an account whose setup was never completed (`setup/account` answers 409), setup no longer completes that setup for you or reports an account as created: it records an Action Needed item (finish Cleanuparr's setup, then add the clients) and links nothing.
- **[Linking]** Cross-Seed, Recyclarr, Unpackerr and Notifiarr no longer drop an entry an earlier run wrote when its key is missing this run (an *arr that did not answer yet, or Prowlarr not listing its indexers): the file, and Cross-Seed's `torznab` list, is kept as it is and the container is not restarted; the next run with the key refreshes it.
- **[Mylar]** Setup no longer loses a setting you saved in Mylar while it ran: when `config.ini` has to change, Mylar is stopped first, then the file is read, edited and written, then Mylar is started (before, the file was read while Mylar ran and written after the stop). A run with nothing to change still leaves Mylar running.
- **[Setup]** A second deploy in one GUI session no longer overwrites a config file you edited between the two deploys: "written during this run" is now judged against the start of each deploy (CLI, unattended and GUI stamp it before the first step), not against when the window was opened.
- **[GUI]** Widening the window without changing its height no longer makes it taller (1000x650 widened to 1300 became 1300x780): the automatic rescale now picks a scale at which the minimum window size still fits inside the size you chose.
- **[GUI]** On a scaled display (for example 150% Windows scaling) the window no longer grows by itself after start-up. The automatic UI rescale took the scale from the window's physical width, which already includes the display scaling, and resized the window with every rescale, so each rescale triggered the next (1500 -> 2250 -> 2700 px wide at 150%, stopped only by the 1.8 cap). The scale now comes from the logical width and the window keeps the size you gave it.
- **[GUI]** Settings you added to the `.env` by hand are written back as you wrote them when a GUI deploy rewrites the file: a value such as `X=${BASE}/a` still expands in compose (it used to be turned into a literal string), and only a trailing ` # comment` is dropped.
- **[GUI]** Lines in the `.env` that are not a plain `NAME=value` (for example `export FOO=1` or `MY KEY=1`) are now skipped with a warning when a GUI deploy rewrites the file, instead of failing the deploy at the directories step.
- **[Images]** Lidarr now uses the stable `lscr.io/linuxserver/lidarr:latest` image instead of `:nightly`, and Gluetun is pinned to `qmcgaw/gluetun:v3` (the latest stable v3 release) instead of the untagged image, which is `:latest`, the edge of Gluetun's development. With Watchtower updating automatically, neither should follow a development build. **An existing deployment moves to these tags the next time its compose file is regenerated.** If Lidarr's database was already upgraded by a nightly build the stable build may refuse it (unverified), so back up Lidarr's appdata first.
- **[GUI]** A normal GUI deploy no longer drops settings you added to the `.env` by hand (for example `WATCHTOWER_MONITOR_ONLY` or `WATCHTOWER_SCHEDULE`): it rewrote the file keeping only secret-named keys. Every key already in the file that the form does not set is now kept; a value in the form still wins, and a secret field you blank stays blank.
- **[Docs]** The README paragraph about the resume entry now says that `--defaults` is kept too: the resumed run gets the same `--config` and `--defaults` as the run that stopped for the reboot (the code already did this).
- **[GUI]** `.metadata.json` no longer stores passwords. The GUI used to save the whole form (`HTTP_PASSWORD`, the database passwords, API keys) into `env_vars`, a second plaintext copy of every secret. Now `env_vars` holds only non-secret values; the secrets stay in `.env`, which the deploy step writes from what the wizard session holds in memory. A deployment made by an earlier version has its secrets removed from the metadata the next time the wizard or Fast Upgrade saves it, without losing them (they are read from `.env`, or from the old metadata if `.env` is gone, and written to `.env`). Precedence is unchanged: a value typed in the form beats `.env`, which beats stale metadata. The in-memory secrets belong to the deploy folder they were entered for; picking another folder never carries them over.
- **[Deploy]** Removing the last selected app of a stack now stops that stack. Before, its containers kept running and its compose file stayed, so the removed apps came back with the next `docker compose up`. On deploy, a generated stack folder that no longer has any selected service gets `docker compose -p <stack> down --remove-orphans` (no `-v`: appdata and volumes are kept), then moves to `stacks/.removed/<stack>-<timestamp>/` and the run prints what was stopped. If the stop fails the folder stays and the next deploy retries. Folders without dockersetup's compose header, metadata without a recorded stack list, and an empty service selection never stop or retire anything (use Full Reset to remove everything). The Full Reset teardown skips `stacks/.removed`.
- **[Sonarr/Radarr/Lidarr/Mylar]** A re-run no longer resets the login mode to External or switches renaming back on. Setup sets them once, on first setup (login mode only while it is still the app default "none"), and records that in `.metadata.json` (`applied_settings`). A login mode you chose (Forms, Basic) and renaming you turned off are left alone. An app that an earlier version had already set up (named in the previous run's report, or with a `config.xml` in its appdata that predates the run) gets its current login mode and renaming state recorded on the next run, without changing anything, even if it is unreachable that run; an app added later is set up as new. Removing an app forgets its records, so adding it again sets it up fresh. Radarr's renaming is now the `renameMovies` setting (it was sent as `renameEpisodes`, which Radarr ignores).
- **[GUI]** The metadata cache is now keyed by deploy directory: choosing another directory on the welcome page and running Fast Upgrade no longer uses the previously opened directory's service selection.
- **[Auto-configure]** The second stitching pass no longer crashes with a KeyError when the Jellyfin wizard failed and Jellyfin or Seerr is selected but has no plugin loaded.
- **[Jellyfin]** The wait for Jellyfin to become ready is now bounded by a wall-clock deadline of 120 s that includes the request time (hanging requests used to stretch it to about 240 s), and the GUI Cancel button interrupts it within a second instead of after the wait.
- **[Seerr]** The library enable step now runs only on a Seerr that is not initialized yet (`GET /settings/public` -> `initialized`). On a set-up Seerr, re-running DockerSetup no longer re-enables libraries the user disabled, and no longer reports the first-run "finish the setup wizard" entry when the library sync answers 404 there.
- **[Auto-configure]** The second stitching pass now runs the Jellyfin wizard first, then Jellyfin, then the other apps, and Seerr last (it ran Seerr before Jellyfin when the wizard had failed in the first pass, so Seerr could not sign in or find libraries).
- **[GUI]** Fast Upgrade on a deployment with no saved service selection now stops with a message pointing to 'Modify Selections (Re-run Wizard)' instead of running a deployment of nothing.
- **[Jellyfin]** `JELLYFIN_KEY` in the running process now always mirrors the current deployment's `.env`: a key already stored there is exported for the Jellyfin/Seerr/Sonarr/Radarr steps (the wizard step used to return early without exporting it, so a re-run lost the key for the library step), and a key left over from another deploy directory in the same process is removed.
- **[Jellyfin]** The wizard step no longer proceeds when Jellyfin is not actually ready: it waits for `/System/Info/Public` to answer 200 with JSON (any HTTP reply, even a 503 during startup, used to count), records a failure when that times out, retries the wizard up to 3 times, and is included in the second stitching pass (together with the Jellyfin and Seerr steps that depend on its API key).
- **[Seerr]** Seerr's setup wizard is now only marked finished (`/settings/initialize`) after the media server's libraries were synced and enabled through Seerr's API (`POST /settings/{jellyfin,plex}/library/sync`, then `PUT .../library/<id>`). Before, the wizard was skipped with no library enabled, leaving Seerr empty. If no library can be enabled (for example Jellyfin has none yet), `initialize` is skipped and one Action Needed entry explains the step. Seerr is also stitched after the media servers so their libraries exist first.
- **[GUI]** Fast Upgrade now keeps the deployment as it is. It used to save an empty service selection and replace the `.env` with only the secrets (the Services and Env pages were never opened), so the upgrade rebuilt with no services and without `TZ`, `PUID`, `PGID`, `DATADRIVE`, ports and every other non-secret setting. It now reuses the saved selection, the current `.env` (generating only secrets that are missing) and the saved seed opt-in.
- **[Jellyfin]** Jellyfin's first-run wizard (admin user and API key) now runs before the per-app stitching instead of after it. Seerr's Jellyfin sign-in and Jellyfin's library creation used to run first, find no admin user or key, and only worked on a second run; the key is also exported for the library step.
- **[CLI]** `--backup-config` / `--restore-config` hardening: backup entry names are matched whole (a trailing newline was accepted before), a stack named `.` or `..` (or ending in a dot or space) is rejected, the `backups/` folder is restricted to the owner (not only the zip), and a restore writes every file to an owner-only temp file first and only then replaces the targets, so a failure while writing leaves the deployment unchanged. Restored compose files are now owner-only too.
- **[Bazarr]** The Sonarr and Radarr links never took effect: they were posted as JSON to `/api/settings/sonarr` and `/api/settings/radarr`, which do not exist in Bazarr, and a failure was only logged. They are now saved through Bazarr's settings form (`system/settings`, keys `settings-general-use_sonarr`, `settings-sonarr-ip/port/apikey/base_url/ssl` and the Radarr equivalents), checked before written (nothing is posted when Bazarr already holds the values) and a failure is recorded in the run summary. Verified against the Bazarr source, not against a running Bazarr.
- **[Bazarr]** Linking no longer overwrites a Sonarr or Radarr you set up in Bazarr yourself: when Bazarr already has that app switched on and pointing at a host other than dockersetup's container (`sonarr` / `radarr`), it is left as it is and an INFO line says so. The link is written only when it is not switched on, or when it already points at our container (to correct the port or key).
- **[GPU]** The GUI deploy now runs GPU detection (it never ran the CLI deploy preflight, so hardware transcoding was never recorded or applied in GUI deploys): without a prompt, `/dev/dri` is enabled when present and NVIDIA stays off, before the compose files are built.
- **[GPU]** An existing Plex/Jellyfin deployment that already runs with NVIDIA (`runtime: nvidia` on plex/jellyfin in a stack compose file, or `hw_transcode` recorded as `nvidia`; `NVIDIA_VISIBLE_DEVICES` alone is no proof, earlier versions wrote it into every Plex deployment) keeps NVIDIA hardware transcoding in unattended and GUI runs while `nvidia-smi` is present, instead of silently dropping to no GPU; interactively it becomes the prompt default. A fresh deployment is unchanged (NVIDIA stays opt-in).
- **[Setup]** `SUDO_UID=0` (`sudo` run from a root shell) is now treated like root without sudo for the PUID/PGID defaults (existing `.env` values, else the deploy folder's owner, else 1000:1000 with a warning) instead of producing PUID 0 and the root group.
- **[Setup]** In unattended runs a `PUID`/`PGID` already in the `.env` must be numeric (the interactive prompt checked its input, the headless path returned the default unchecked); a non-numeric value now falls back to the detected id with a warning instead of being written back.
- **[Network]** Free-subnet selection no longer treats broad host routes (a VPN's `0.0.0.0/1` + `128.0.0.0/1`, a `192.168.0.0/16` route) as occupying every /24, which made unattended deploys fail with "No free /24": only docker networks, interface subnets and routes of /24 or more specific count. If nothing is free anyway, the configured subnet is tried and docker's own overlap error decides, as before free-subnet selection existed.
- **[Network]** The NPM plus static address (`ipv4_address`) now follows the subnet an already-existing `npm_proxy` network really has (read with `docker network inspect` and recorded), instead of assuming `192.168.89.0/24`, so the container no longer fails to start when the network was created on another subnet.
- **[Network]** The subnet check for the headless free-/24 pick now also reads the host's own routes and interface subnets (Linux `ip -j route` / `ip -j addr`; Windows `Get-NetRoute`, falling back to `route print`), not only docker networks, so a LAN or VPN on `192.168.89.0/24` or `192.168.90.0/24` is avoided. If the host routes cannot be read, only docker networks are checked.
- **[Setup]** `--defaults` over an existing deployment keeps the saved seed opt-in (an opt-out is no longer reset to seeding) and the saved tier instead of overwriting them; `--config` runs behave as before.
- **[Setup]** PUID/PGID when the setup runs as root without `sudo`: an existing `.env` value is kept, else the owner of the deploy folder (when not root), else `1000:1000` with a printed warning, instead of `0:0`. `SUDO_UID` must be numeric to be used, and under `sudo` the PGID is the primary group of the `SUDO_UID` user from passwd (`SUDO_GID` is only the fallback when passwd has no entry).
- **[Setup]** Headless runs (`--defaults`, answer files, `DS_HEADLESS`) now default every prompt to the value already in the `.env`, then the built-in default: a re-run keeps `TZ`, `PUID`, `PGID`, `HTTP_USERNAME`, `DATADRIVE` and the non-secret per-service settings instead of resetting them to detected values. Answer-file values still win.
- **[GUI]** More `.env` keys are recognised as secrets (masked, kept across a re-deploy): names with a whole word `PASSWD`, `PWD`, `PASSPHRASE`, `CREDENTIALS` or `SALT`. The list of schema-flagged secret fields is no longer cached as empty when the app registry failed to load once; it is retried on the next use.
- **[Re-run]** The folder-setup step and the Summary page's manual API-token fields now read the `.env` with the shared reader, so a quoted or commented `DOCKERDIR`/`DATADRIVE` (or token) is used and shown without its quotes and inline comment instead of creating folders under a path that still contains the quote characters.
- **[Re-run]** Passwords and other values containing `$` are written to the `.env` in single quotes (or, when they also contain a single quote, double-quoted with `\$`), so docker compose no longer expands `$word` inside them and the container gets the exact value; the reader undoes both spellings, so re-runs keep the value unchanged.
- **[Re-run]** An old unquoted `.env` line such as `HTTP_PASSWORD=pw #1` is now read the way docker compose reads it (`pw`: the inline comment after whitespace and surrounding spaces are dropped), so a re-run keeps the password compose was actually using instead of silently changing it to `pw #1`. A trailing comment after a quoted value is dropped too.
- **[Unattended]** The preflight port probe no longer reports free ports as busy on Linux: a port in `TIME_WAIT` (bind now sets `SO_REUSEADDR`, like docker) and a privileged port such as 80/443 probed as a non-root user (`EACCES`) used to count as busy, so unattended runs moved Nginx Proxy Manager off 80/443. Only `EADDRINUSE` means busy there; Windows is unchanged.
- **[Unattended]** The preflight port check (used to pick the alternative port in unattended runs) now also treats a port as busy when a service listens on another local address, not only on `127.0.0.1`: it also tries to bind `0.0.0.0` (with `SO_EXCLUSIVEADDRUSE` on Windows).
- **[GUI]** A secret field you blank on the Environment page is now cleared on deploy instead of being refilled from the old `.env` value (the page is prefilled from the `.env`, so a blank is deliberate). Secrets the page does not show (written by stitching or added by hand) are still carried over, and a blank management password still keeps the existing one.
- **[GUI]** Secret detection for `.env` keys now matches whole name words (`PASS`, `PASSWORD`, `KEY`, `APIKEY`, `TOKEN`, `SECRET`, `PSK`, `AUTHKEY`) or an app-schema `is_secret` flag instead of any substring: `*_SECRET` and `*_PSK` values (for example `NEWT_SECRET`, `JELLYSTAT_JWT_SECRET`) and `NPM_ADMIN_EMAIL` (kept with its password) now survive a GUI re-deploy, while unrelated keys such as `OLD_MONKEY_SETTING` or `KEYBOARD_LAYOUT` are no longer treated as secrets.
- **[Unattended]** Answer-file `env:` pass-through is safer: values with a newline, carriage return or NUL, and non-scalar values (lists, mappings), are rejected when the file is loaded (a multi-line value used to inject extra `.env` lines such as `MYSQL_ROOT_PASSWORD=...`); `DOCKERDIR`, `USERDIR`, `MYSQL_USER` and `CROWDSEC_ENABLED` are ignored with a warning; giving `MYSQL_PASSWORD` or `DB_PASS` sets both; key names that are not UPPER_SNAKE_CASE are ignored with a warning again instead of failing validation.
- **[GUI]** Deploying again over an existing deployment no longer adds a quote layer to secrets that need quoting (containing ` #`, a leading quote, or leading/trailing spaces). The `.env` reader now returns the real value (quotes and escapes removed), so the form shows the password itself and the GUI and CLI writers re-quote it exactly once; the value is stable over repeated runs.
- **[Unattended]** A port conflict in unattended (`--config` / headless) mode is no longer ignored (compose then failed at start): the app is moved to the next free port, recorded in `resolved_ports` so the `.env` and compose files use it. If no free port is found the run stops with an error, as the interactive paths do.
- **[GUI]** Deploying again over an existing deployment no longer rotates or drops secrets. Passwords and keys already in the `.env` (database, MongoDB, Kopia, CrowdSec, management password, per-service API keys and tokens) are kept when metadata is lost or stale (for example after hand-editing `.env`) and are shown in the Environment page instead of the stale copies; a value typed in the form still wins. Secrets that only exist in `.env` (written by stitching, such as `NPM_ADMIN_PASSWORD`, `JELLYFIN_KEY` or `<SERVICE>_API_KEY`) are carried over when the file is rewritten; other keys not in the form are still dropped.
- **[Re-run]** Running the environment step again over an existing `.env` (unattended, or answering "overwrite") now keeps the database root/user, MongoDB, Kopia, CrowdSec and management passwords and any secret per-service field (API keys, tokens, VPN keys) instead of generating new ones that live databases and the Kopia repository could no longer accept. Only missing or blank values are generated. An answer file's explicit `http_password` still wins; `generate` keeps the existing password.
- **[Auto-configure]** The stitching retry no longer repeats success lines that the first pass already reported in the run report.
- **[GUI]** The 30 s wait before the stitching retry is now announced in the log at normal verbosity (it was a hidden `>>` step line) and the Cancel button ends the wait and skips the retry.
- **[Verify]** Log redaction now also masks Cookie/Set-Cookie values, *arr `{"name": "apiKey", "value": ...}` fields, quoted values with spaces, bare JWTs, `apikey <value>`, PLEX_CLAIM and schema-flagged secret env values, and no longer masks ordinary prose ("Token validation failed: expired"), `sha256:` digests or container IDs.
- **[Auto-configure]** Stitching failure messages are redacted when recorded, so a REST error that embeds `?apikey=<key>` no longer ends up in the run summary, log or stored metadata.
- **[Verify]** The post-deploy check has an overall 2 minute limit for retry probes, backoff pauses and `docker logs` fetches (retries stop 15 s earlier so FAIL rows can still get their log tail), so many slow services can no longer stretch it without bound.
- **[Verify]** The container log tail attached to FAIL rows is redacted (passwords, tokens, API keys, qBittorrent's temporary password line, URL credentials) before it is stored in `.metadata.json` or printed.
- **[Auto-configure]** In interactive CLI runs the stitching retry no longer re-asks for the premium Usenet indexer or the SABnzbd news server, and both adds are now check-before-create (an existing Prowlarr indexer or SABnzbd server block is left alone instead of duplicated).
- **[Auto-configure]** The connectivity test of a download client / Prowlarr application now also runs when the link already exists, so the stitching retry (or any re-run) no longer clears a persistent failure.
- **[Sonarr/Radarr]** A failed Plex Watchlist import list is now a recorded stitching failure (shown in the run report and verification) instead of only a log warning.
- **[Unattended]** `flags.seed_opt_in` in an answer file is now honoured (`false` skips the indexer/list seeding); when the flag is absent installs still seed, and the metadata records `true` in that case.
  - **Behaviour change:** existing answer files with `seed_opt_in: false` used to seed anyway and now really skip seeding. That includes files written by older `--generate-config` (which wrote `false` when no choice was recorded) and copies of the README example, which said `false`. Edit those files to `true` (or remove the line) to keep seeding.
  - `--generate-config` now writes `seed_opt_in: true` when no choice is recorded (it wrote `false`); the README example now says `true`.
- **[GUI]** Sidebar step labels are readable again in light and dark mode (they were white on light grey); disabled steps are dimmed but legible.
- **[Lint]** Removed the unused `default_path` in the summary export and the unused test imports; `tests/test_lint_clean.py` guards these files.
- **[GUI]** A Full Reset that raised now shows the "Reset Failed" box with the error and closes the progress dialog (the callback used the deleted `except` variable and died with NameError).
- **[Setup]** Every PUID/PGID source now has to be plain ASCII digits (`str.isdigit()` alone also accepts other scripts' digits and superscripts): `.env` values, the root-without-sudo fallback (which passed `.env` values through unchecked, so `PUID=$(id)` reached the new `.env`), `SUDO_UID`/`SUDO_GID` and the interactive prompt. A bad value is skipped in favour of the next source (deploy folder owner, then 1000) with a WARN that names the key but does not echo the value.
- **[GPU]** A compose file whose `services:` is a list or a scalar no longer raises out of the NVIDIA check (`had_nvidia_transcoding`); that file is skipped and the others are still read.
- **[Network]** On Windows the host's own connected subnets now count at any size, like on Linux: the interface addresses (`Get-NetIPAddress` prefixes) and on-link routes (next hop `0.0.0.0` / `On-link` in `route print`) are avoided even when wider than a /24 (a /22 LAN covering 192.168.88-91 no longer gets `npm_proxy` or `media-internal` created inside it). Routes reached through a gateway keep the /24 cut-off, so a VPN's `0.0.0.0/1` + `128.0.0.0/1` or a remote `/16` still does not block every subnet.
- **[Network]** When `docker network create` fails, docker's own stderr (for example `Pool overlaps with other one on this address space` or the daemon-unreachable text) is now part of the error and is written to the log; before, the error only said the command exited with status 1.

## [1.5.59] - 2026-06-17
### Added
- **[Apps Registry]** Integrated the Ryujinx LDN Matchmaking & Relay Server (`ryujinx-ldn`) to support headless multiplayer Smash Ultimate game hosting.
- **[GUI]** Added custom, theme-adaptive hover tooltips for all minimal and advanced service option descriptions.

## [1.5.58] - 2026-06-13
### Added
- **[GUI]** Added Page 5 "Next Steps" navigation button to sidebar menu and locked navigation during active deployment threads.
- **[GUI]** Added sidebar confirmation dialogs warning user of progress reset on backward navigation.
- **[GUI]** Added floating scroll-down circular button with numeric unread log counts to the Log Viewer tab.
- **[Updater]** Added downloaded binary integrity verification checking for "MZ" executable headers and `Content-Length` matches.
- **[Testing]** Added `test_exe_updater_integrity` test to verify robust self-updater integrity, size validation, locking state handling, and error propagation.

### Fixed
- **[Parser]** Added try-except fallback to regex key parsing when SABnzbd configuration lacks standard INI headers.
- **[REST Integrations]** Standardized Radarr's StevenLu import payload format and Lidarr's `/rootfolder` body configuration.
- **[Homepage]** Normalized yaml array-wrapped bookmarks to clean dictionaries to resolve Next.js rendering crashes.
- **[Updater]** Propagated success/failure boolean statuses from binary swapping routines to prevent silent update loops on permissions/write errors.

## [1.5.49] - 2026-06-12
### Added
- **[GUI]** Added a real-time search bar to filter available services dynamically in both Minimal and Advanced checklist views.
- **[GUI]** Embedded clickable `🌐` link icons next to each advanced service checkbox linking directly to their official documentation/repositories.

## [1.5.48] - 2026-06-11
### Fixed
- **[GUI]** Fixed Windows console window auto-hiding logic at startup by verifying the console owner PID matches either the child Python process or the parent PyInstaller bootloader process.

## [1.5.47] - 2026-06-11
### Added
- **[GUI]** Added checkboxes checklist modal window for recommended companion services instead of binary Yes/No dialog.
- **[GUI]** Added Docker Daemon Preflight and Pre-deployment checks to block setup/start if the daemon is stopped.
- **[GUI]** Redesigned the post-deployment "Next Steps" tab with interactive cards and buttons linking dynamically to live container host ports.
### Fixed
- **[GUI]** Implemented live Docker container inspect queries to retrieve active running status and exact bound host ports for Service Status checks.
- **[GUI]** Added window force redraws to fix graphical overlaps and glitches during manual or automatic resolution scaling.
- **[Homepage]** Fixed dashboard setup crashes by omitting empty stack groups and corrected invalid nested dashes syntax in bookmarks template.
- **[Homepage]** Dynamically mapped container ports for internal pings and widgets while keeping host ports for browser navigation.
- **[Main]** Checked socket ports against 127.0.0.1 loopback instead of localhost to prevent IPv6 DNS resolution issues.

## [1.5.46] - 2026-06-11
### Fixed
- **[GUI]** Optimized Advanced/Minimal setup visibility toggling to reuse layouts instantly rather than rebuilding all widgets from scratch, eliminating layout switches lag.
- **[GUI]** Synchronized the manual sidebar scale resizer OptionMenu selection value dynamically during automatic window resizes.
- **[GUI]** Passed a clean environment block explicitly when opening the Plex Claim token page using `xdg-open` / `open` to prevent Flatpak dynamic linking OpenSSL version mismatch errors.

## [1.5.45] - 2026-06-11
### Added
- **[GUI]** Implemented debounced dynamic window auto-scaling on `<Configure>` resize events to adjust widget scale smoothly when window bounds stabilize, preventing rendering recursions.
- **[GUI]** Increased the Linux high-DPI startup scaling baseline to a minimum factor of `1.25` for improved readability out-of-the-box.

## [1.5.44] - 2026-06-11
### Fixed
- **[Updater]** Cleared the `_MEIPASS` internal environment variable in `get_clean_env` before relaunching the application, preventing PyInstaller path pollution from tricking the bootloader into reusing outdated temporary folders and failing to load GUI libraries.

## [1.5.43] - 2026-06-11
### Fixed
- **[Updater]** Elevated the silent installation execution using PowerShell `Start-Process -Verb RunAs -Wait` to ensure updates successfully run with administrative privileges in protected directories like `C:\Program Files`, and utilized PowerShell's `Start-Process` to handle GUI relaunch reliably. For Unix/Linux systems, utilized `os.execve` to pass a clean environment block explicitly and prevent PyInstaller path pollution from crashing the relaunched GUI.
- **[GUI]** Added a real-time log queue redirection callback interface to `logger.py` to fix verbose logs toggle behavior in both text windows.
- **[GUI]** Added automatic detection and cleanup of logs directory collision at startup and log-loading phases.
- **[GUI]** Excluded FlareSolverr, database engines, and non-UI companion services from getting a Web UI button in the post-deployment dashboard.
- **[GUI]** Monkey-patched `darkdetect` theme-checks on Linux to avoid blocking subprocess calls and prevent application crashes.
- **[GUI]** Implemented dynamic screen scaling auto-detection on Linux using native Tcl DPI metrics, and added a manual UI scaling override dropdown in the sidebar.
- **[GUI]** Restructured popup dialogues to use a generic, z-indexed `center_over_parent` centering handler, and deferred `grab_set()` invocation until visibility mapping occurs to prevent TclError crashes on Linux/X11 window managers.
- **[GUI]** Restricted sidebar menu navigation to completed wizard steps, locking ahead-of-time step skipping while allowing backward traversal.
- **[GUI]** Decoupled the "View Logs" tab from locked navigation steps, allowing users to view logs at any stage of deployment.
- **[GUI]** Fixed Plex Claim token "Get Token" button on Linux systems by providing a dynamic `xdg-open` fallback helper.
- **[GUI]** Overhauled system reset process to execute within a centered, transient modal progress window while keeping the user on the welcome screen.
- **[GUI]** Implemented dynamic console logging refresh on the Deploy tab, filtering/unfiltering logs directly from `setup.log` when verbose toggle changes.
- **[GUI]** Added setup log rotation on startup to rename `setup.log` to `setup.old.log` only if it contains data.
- **[Main]** Renamed `DRIVEPOOL` to `DATADRIVE` completely across environment variables, compose templates, and tests.
- **[Main]** Integrated PlexTraktSync service including custom directory config.yml pre-seeding and a guided terminal-spawning OAuth assistant.

## [1.5.41] - 2026-06-11
### Fixed
- **[GUI]** Imported `get_clean_env` to resolve NameError crash during full system reset operations.
- **[GUI]** Moved `.env` file writing sequence before `setup_directories()` in the deployment worker thread, resolving fresh install and reset folder structure creation failures.
- **[GUI]** Initialized default log paths on startup and during directory browser navigation, enabling logs to display correctly in the Sidebar Logs tab from the start.
- **[GUI]** Refactored the PLEX_CLAIM credentials layout to include an interactive "Get Token" button that opens `plex.tv/claim` in the system browser.
- **[GUI]** Limited the Advanced Mode Left checklist pane to a single column to prevent horizontal text truncation on service ports and names.

## [1.5.40] - 2026-06-11
### Fixed
- **[Updater]** Swapped `sys.exit(0)` with `os._exit(0)` when spawning the background updater on Windows to prevent the script's `finally` block from trapping the thread in a console input prompt, ensuring the update installer executes and restarts the application automatically.

## [1.5.39] - 2026-06-11
### Added
- **[GUI]** Implemented a dedicated sidebar Logs panel showing full session logs with real-time queue redirection and verbose log level checkbox filter.
- **[GUI]** Added a Random Password generation button in the Environment wizard credentials form.
- **[GUI]** Redesigned the services selection menu into a dual-pane layout when in Advanced Mode (Left checklist, Right active selection summary) and a single-pane core service view when in Minimal Mode.
- **[GUI]** Monkey-patched customtkinter scrollable frame mouse wheel scroll resolution to prevent Tcl/Tk AttributeError on Windows.
- **[Main]** Enhanced timezone auto-detection to calculate UTC offset and map regional settings accurately.
- **[Main]** Hides Windows terminal console window at startup if launched via GUI mode double-click, while leaving it visible if sharing an active CLI terminal session.

## [1.5.38] - 2026-06-11
### Added
- **[GUI]** Implemented a Minimal vs. Advanced setup toggle mode. In Minimal mode, core selected services are read-only and locked to prevent accidental modifications.
- **[GUI]** Added a consolidated companion recommendations check on page navigation with options to auto-enable, skip, or go back.
- **[GUI]** Replaced the timezone text field with a styled scrollable combobox with native scrollbars, searchable values, and auto-detection fallback.
- **[GUI]** Expanded the environment variables credentials panel to support missing options including username, password (with show/hide eye toggle), media directory (defaulting to `D:/Media` on Windows with a browse selector), domain inputs, and VPN parameters.
- **[GUI]** Added a startup validation dialog when an existing deployment is detected to modify selections, run a fast template upgrade, or trigger a full reset.
- **[GUI]** Overhauled the deployment feedback area to include visual step progress indicators with checkmarks, spinner icons, progress bars, and a verbose log console toggle.
- **[GUI]** Added a post-deployment dashboard featuring live socket health status checks (ONLINE/OFFLINE indicators), dynamic hyperlinks to Web UIs, manual widget token sync inputs, next steps guides, and cleanup notifications.
- **[Updater]** Moved update verification on startup before GUI launch routing and added fallback support for Tkinter graphical dialog box update confirmations to prevent console stream hangs.
- **[Main]** Changed default media directory from `H:/Media` to `D:/Media` for Windows host setups.

## [1.5.37] - 2026-06-11
### Fixed
- **[GUI]** Resolved NameError and TypeError during deployment execution due to missing module imports (`setup_directories` and `setup_networks`) and incorrect parameter signatures for directory, network, compose, and deploy workers.
- **[GUI]** Corrected `save_current_selections` logic to save all state attributes within a single metadata dictionary argument using `set_metadata` instead of using non-existent/invalid `save_metadata` function and two-argument `set_metadata` calls.

## [1.5.36] - 2026-06-11
### Fixed
- **[Installer]** Added `shellexec` flag to the Inno Setup run configurations to allow standard user installers to spawn UAC-elevated GUI applications cleanly on completion without throwing Error 740.

## [1.5.35] - 2026-06-11
### Fixed
- **[GUI]** Fixed the dynamic import crash caused by importing the non-existent helper `set_deploy_dir` inside the GUI module.
- **[Installer]** Configured shortcuts in `installer.iss` to execute `{app}\dockersetup.exe` directly rather than wrapping inside a persistent, empty PowerShell window.

## [1.5.34] - 2026-06-11
### Fixed
- **[CI/CD]** Added PyInstaller hidden import declarations for `tkinter`, `customtkinter`, and `darkdetect` to ensure graphical rendering engines (Tcl/Tk) are fully packaged into standalone binaries without crashing headless Linux servers.

## [1.5.33] - 2026-06-11
### Fixed
- **[CI/CD]** Added CustomTkinter theme assets bundling to the PyInstaller build target configurations on both local compilation tools and GitHub Actions workflow runners.

## [1.5.32] - 2026-06-11
### Added
- **[GUI]** Added a fully visual setup wizard interface based on CustomTkinter.
- **[GUI]** Implemented dynamic service checklist selection and custom credential wizards matching the CLI deployment flow.
- **[GUI]** Added non-blocking background deployment worker threads with real-time log piping/redirection.
- **[Main]** Integrated auto-routing entry execution to launch GUI mode if display server is present, falling back to CLI.

## [1.5.31] - 2026-06-10
### Added
- **[Updater]** Implemented intelligent environment detection to update installed setups via the native `dockersetupinstaller.exe` silently in the background, while maintaining standalone binary-swap upgrades for portable runs.

## [1.5.30] - 2026-06-10
### Fixed
- **[Installer]** Corrected Inno Setup constant definition for user's AppData path from invalid `{userlocalappdata}` to standard `{localappdata}`.

## [1.5.29] - 2026-06-10
### Fixed
- **[CI/CD]** Fixed the missing executable icon on release binaries by passing the `--icon` parameter to the PyInstaller task in GitHub Actions.
- **[Installer]** Enabled automatic remote compilation and release uploading of the Windows `dockersetupinstaller.exe` setup wrapper by leveraging pre-installed Inno Setup on GitHub Actions runners.
- **[Installer]** Renamed output installer binary to `dockersetupinstaller.exe` for streamlined user distribution.

## [1.5.28] - 2026-06-10
### Added
- **[Installer]** Added Inno Setup compiler script configuration for Windows user-writable Local AppData packaging.
- **[Installer]** Created Zenity-based native GTK GUI installer and application launcher desktop configuration for Linux.
- **[CI/CD]** Integrated Windows & Linux automated installer generation steps into the project compilation script.

## [1.5.27] - 2026-06-10
### Fixed
- **[Main]** Fixed syntax errors (`NameError`) in `strategy_servarr.py` where lowercase `true` was evaluated instead of Python's boolean `True`.
- **[Main]** Dynamically resolved Prowlarr port from registry instead of using hardcoded port `9696`.
- **[Main]** Prevented `IndexError` on malformed line parsing in `yaml_parser.py` by adding defensive splitting logic.
- **[Main]** Handled `docker compose pull` CLI parameter differences by adding fallback pulling flags.
- **[Homepage]** Decoupled Homepage dashboard layout settings generation, dynamically pulling stack categories from `services.yml` rather than hardcoded definitions.
- **[Authelia]** Automated Nginx Proxy Manager integration when both `authelia` and `npm plus (+goaccess)` are deployed by writing a reusable `authelia-auth.conf` configuration snippet.
- **[UX]** Built interactive setup wizards for Plex claim token, Tailscale keys, and Seerr connection configurations.
- **[USENET]** Implemented interactive SABnzbd newsgroup server configurations. Added free Newznab Usenet indexers (`NZBFinder`, `Tabula-Rasa`) and prompted for premium indexers (`NZBGeek`, `NinjaCentral`, `AltHub`).

## [1.5.26] - 2026-06-10
### Fixed
- **[Updater]** Unified self-update relaunch execution to use `os.execv` on Windows (using overlay mechanism) instead of `subprocess.Popen` which caused terminal stdin control to return to the shell prompt and freeze keyboard input in the child process.

## [1.5.25] - 2026-06-10
### Fixed
- **[Main]** Resolved `NoneType` value crash during environment variable mapping inside `set_env_var` function.
- **[Homepage]** Filtered dashboard rendering to exclude the `homepage` service itself from listing.
- **[Homepage]** Configured the disk widget usage path to be lowercase (`/c`) to align with container case sensitivity.
- **[CI/CD]** Removed redundant/failing `release-please` Github workflow in favor of tag-triggered asset builder.

## [1.5.24] - 2026-06-10
### Fixed
- **[Main]** Enforced `External` authentication configurations for Sonarr, Radarr, and Lidarr by writing pre-seeded `config.xml` files prior to starting the containers, preventing double authorization prompts.
- **[Main]** Enabled episode renaming rules and default root directory paths `/movies`, `/tv`, and `/music` during servarr strategies connection calls.
- **[Main]** Auto-configured Radarr/Sonarr import lists (Plex watchlist with 3-hour refresh intervals and StevenLu popular list) when a valid `PLEX_TOKEN` is found.
- **[Prowlarr]** Configured public Usenet indexers for Minimal setups and added public Torrent indexers if a BitTorrent client is selected.
- **[Bazarr]** Integrated automated subtitle client auto-configuration linking Bazarr to Radarr and Sonarr via API.
- **[Homepage]** Filtered out all background services without an active Web UI from `services.yaml`.
- **[UX]** Expanded installer prompt detail to encourage Plex Claim tokens and updated post-setup guidelines (Tautulli, SABnzbd, Prowlarr, Seerr).
- **[Docs]** Trimmed the Key Features list in `README.md` to primary strategic highlights.

## [1.5.23] - 2026-06-10
### Fixed
- **[Docs]** Realigned the logo in `README.md` to be inline with the primary header name and scaled it down (height of 38px) for clean presentation.

## [1.5.22] - 2026-06-10
### Fixed
- **[Docs]** Added the untracked logo image file `resources/dockersetup.png` and binary icon `resources/app.ico` to the repository tracking, allowing remote GitHub rendering.

## [1.5.21] - 2026-06-10
### Fixed
- **[Homepage]** Reverted services widget key variables to double curly bracket placeholders (e.g. `{{HOMEPAGE_VAR_X}}`) and restored dynamic environmental mapping generation in `docker-compose.yml` to satisfy Homepage's strict API credential isolation rules.
- **[SABnzbd]** Expanded `host_whitelist` injection to include local subnet IPs and container hostnames (`sabnzbd, localhost, 127.0.0.1, 192.168.90.11`), resolving hostname validation access warnings in Docker networks.

## [1.5.20] - 2026-06-10
### Fixed
- **[Docs]** Replaced HTML logo tags with standard Markdown image tags in `README.md` to ensure correct rendering.
- **[Main]** Updated terminal print outputs in `dockersetup.py` using Rich OSC 8 hyperlinks to make URL shortcuts to Dashboard and Dockge clickable.

## [1.5.19] - 2026-06-10
### Fixed
- **[Homepage]** Replaced Homepage environment variable string placeholders (e.g. `{{HOMEPAGE_VAR_X}}`) with direct environmental configurations (e.g. `$X`) in `services.yaml` widgets.
### Added
- **[Homepage]** Added ChrisTitusTech Windows Debloat scripts link to `bookmarks.yaml`.
- **[Docs]** Inserted the new visual Python-Docker logo image and updated features in `README.md`.

## [1.5.18] - 2026-06-10
### Fixed
- **[Homepage]** Formatted bookmarks.yaml developer section according to the exact indentation specification.
- **[Homepage]** Replaced existing widgets.yaml content with custom resources/search/datetime setup, dynamically determining the system path disk letter based on the environment installation target location.
- **[Main]** Added trailing newlines and clean terminal relaunch headers when binary swaps are executed, avoiding console text overlaps during background process spawning.

## [1.5.17] - 2026-06-10
### Fixed
- **[Homepage]** Wrapped widget configuration blocks to only output if the corresponding service URL is successfully generated. This prevents any empty widget definitions from causing Next.js URL constructor exceptions.
### Added
- **[UX]** Added Seerr post-install manual configuration steps to notify the user how to extract the SQLite-based API Key and insert it into the environment.

## [1.5.16] - 2026-06-10
### Fixed
- **[Main]** Removed duplicate local `import re` inside `invoke_token_wizard` that was causing an `UnboundLocalError` when Python attempted to access the global name before executing the local import statement.

## [1.5.15] - 2026-06-10
### Fixed
- **[Homepage]** Avoid rendering `url` and `widget` configurations for services with unresolved ports (i.e. `port == None` or `port == "0"`). This prevents Homepage from throwing URL parsing errors.
- **[Tautulli]** Added API key extraction support for Tautulli config.ini so that Homepage widgets can query it.
- **[SABnzbd]** Injected `host_whitelist = sabnzbd, localhost` into `sabnzbd.ini` to resolve HTTP hostname validation issues when queried by the homepage container.
- **[Auto-Configure]** Triggered `.env` sync to stacks right after keys are successfully extracted and written to the master `.env`, ensuring the reloaded stacks have the latest API keys.

## [1.5.14] - 2026-06-10
### Fixed
- **[Homepage]** Jellyfin widget now correctly uses `apiKey:` field instead of `key:` — the `key:` field caused Homepage to pass a raw object reference into the Jellyfin API URL, producing `api_key=[object%20Object]` and 401 authentication failures.
### Added
- **[UX]** Post-install NEXT STEPS now includes contextual guidance for Tautulli (how to retrieve the permanent Plex auth token) and Bazarr (manual Sonarr/Radarr connection steps), shown only when those services are in the selected stack.

## [1.5.13] - 2026-06-09
### Fixed
- **[Main]** Added missing `import re` to `dockersetup.py` — caused a `NameError` crash in the post-install summary when parsing credentials from the `.env` file.

## [1.5.12] - 2026-06-09
### Fixed
- **[Updater]** Clean up leftover `.old` binary backup on startup after a self-update swap completes, instead of waiting until the next update cycle.

## [1.5.11] - 2026-06-09
### Fixed
- **[Templates]** Removed `5353:5353/udp` (mDNS) from Plex compose template — conflicts with `DNS Client` on Windows and `systemd-resolved` on Linux, causing the entire `media-server` stack to fail on startup. LAN discovery still works via ports 1900/udp and 32410–32414/udp.
- **[Stitching]** Fixed Prowlarr→PVR linking returning `400 Bad Request`: moved `syncLevel` from the `fields` array to a top-level property, added required `syncProfileIds: [1]`, `implementationName`, per-app `syncCategories` and `animeSyncCategories` to match the current Prowlarr API schema.

## [1.5.10] - 2026-06-09
### Fixed
- **[Updater]** Replaced `subprocess.Popen` + `sys.exit` restart with `os.execv` on Linux/macOS, eliminating the PyInstaller temp dir race condition that caused `libpython3.11.so.1.0` to fail loading after a self-update.
- **[CI]** Switched `build-assets` workflow trigger from `release: published` to `push: tags: v*` so binaries are automatically built for every version tag without requiring a manual release first. Added `certifi` to the workflow pip install.

## [1.5.9] - 2026-06-09
### Added
- **[Self-Update]** Fully implemented update checking and binary swapping for compiled/frozen executables (Linux and Windows).
- **[UI]** Added dynamic version display to the main menu header.
- **[Permissions]** Resolved write permission issues for containers deployed on Linux (specifically immutable setups like Bazzite/SteamOS) by auto-detecting `SUDO_UID`/`SUDO_GID` and applying proper owner mapping recursively.
- **[Security]** Hardened compiled binary updater SSL verification by establishing a dedicated `certifi` CA Cert Bundle context (resolving issuer verification crashes on immutable Linux distributions).
- **[Bugfix]** Patched temporary path resolution logic (`get_resource_path`) in `dockersetup.py` for compiled executables to prevent startup `templates.yml` and `services.yml` FileNotFound crashes on reconfigurations/removals.
- **[Wizards]** Upgraded confirmation prompts to require explicit `Enter` key validation (Yes/No select lists) to prevent accidental keystroke selections.

## [1.5.8] - 2026-06-09
### Added
- **[Homepage]** Added automatic generation of `bookmarks.yaml` providing a clickable GitHub shortcut directly to the source repository.
- **[Homepage]** Added automatic generation of `docker.yaml` mapping the local `/var/run/docker.sock` to enable live container statistics and status indicators.
- **[Testing]** Extended `test_runtime.py` to assert that `bookmarks.yaml` and `docker.yaml` files are correctly generated in the Homepage configuration folder.

## [1.5.7] - 2026-06-09
### Fixed
- **[Security]** Refactored `winget` update execution in `utils/updater.py` to run as a structured list of arguments, eliminating `shell=True`.
- **[Deployment]** Enhanced concurrent image pull error handling in `modules/deploy_start.py` to return structured success/failure dictionaries, halting deployment in headless mode or presenting retry/abort/ignore menus in interactive mode.
### Added
- **[Testing]** Implemented integration test coverage in `tests/test_runtime.py` for deployment start and uninstallation procedures, using fully mocked subprocesses and user input prompts.

## [1.5.6] - 2026-06-06
### Fixed
- **[Deployment]** Enabled shell execution on all operating systems for docker compose deployment commands, resolving subprocess `[Errno 2] No such file or directory` errors on Linux.
- **[Deployment]** Ensured docker compose commands are executed in the context of their respective stack directory (`cwd=path`) so `docker-compose.yml` config files are found correctly.

## [1.5.5] - 2026-06-06
### Fixed
- **[Timezone]** Fixed an issue where the resolved timezone name fell back to Python's `"None"` string or `None` object instead of UTC/offset deduction on certain Linux hosts.
- **[Testing]** Added unit tests covering robust timezone detection, fallback flows, and headless resolution.

## [1.5.4] - 2026-06-06
### Added
- **[Interactive UI]** Implemented interactive confirmation and a filtered timezone selection menu grouped by UTC offset.

## [1.5.3] - 2026-06-06
### Added
- **[Portability]** Added robust, container-friendly timezone detection fallback methods on Linux (TZ env variable, /etc/timezone file, /etc/localtime symlink resolution, and timedatectl check).

## [1.5.2] - 2026-06-06
### Added
- **[Release]** Compiled standalone Windows (.exe) and Linux ELF binaries for distribution.

## [1.5.1] - 2026-06-05
### Fixed
- **[Error Handling]** `modules/deploy_start.py`: Fixed `NameError: name 're' is not defined` inside `test_container_conflict` by moving the import statement to the top of the file.
- **[Security]** `modules/env_wizard.py`: Replaced platform-specific `win32api` dependency with standard library `getpass.getuser()` for Windows local username queries to ensure NTFS .env permissions hardening works out-of-the-box.
- **[Security]** `modules/auto_configure.py`: Changed `re.sub` replacement parameters to use lambda functions to avoid credential injection failures and backreference corruption for passwords containing regex special characters.
- **[Portability]** `modules/env_wizard.py`: Imported `resolve_path_slash` to prevent `NameError` crash when running the environment configuration wizard on Linux.
- **[Portability]** `modules/env_wizard.py`: Hardened timezone auto-detection to fallback to `"UTC"` if `get_localzone_name()` returns `None` (common on atomic/immutable Linux distributions like Bazzite).

## [1.5.0] - 2026-06-05
### Added
- **[Monitoring]** Added native Docker container healthchecks to MariaDB and PostgreSQL templates, and a post-deployment container state audit to `modules/deploy_start.py`.
- **[Network Isolation]** Added declarative setup of `npm_proxy` and `media-internal` custom networks in `modules/network.py`. Database engines are now isolated to `media-internal` while other apps bind to both networks for ingress/egress.
- **[Config Management]** Refactored `Get-MultilineInput` prompts and updated the batch `Save-EnvVars` caching function in `utils/state.py` to cleanly double-quote and escape multi-line values in `.env`.

## [1.4.3] - 2026-06-05
### Added
- **[Error Handling]** Implemented request retries with exponential backoff and connection timeout resilience inside `Invoke-RobustRestMethod`.
- **[Testing]** Added a live networking transient failure test to `tests/test_runtime.py` under the `$env:DS_LIVE_TESTS = "true"` hook.
- **[Portability]** Refactored drive-letter resolution in `modules/directories.py` to cleanly map to standard Unix `/mnt` layouts on Linux/macOS.
- **[Security]** Added a template auditing preflight task to warning-log floating `:latest` versions in `templates.yml` on critical databases.

## [1.4.2] - 2026-06-05
### Changed
- **[Architectural Design]** Externalized metadata/arrays (`$recMap`, `$supportedWidgets`, `$configurableApps`, and `$arrApps`) from script modules into [services.yml](../resources/services.yml) under metadata blocks, parsed dynamically by the central YAML parser.
- **[Testing]** Updated `tests/test_runtime.py` to correctly load functions from their refactored utility modules (`utils/paths.py` and `utils/logger.py`) rather than from `dockersetup.py`.
- **[Testing]** Expanded Pester unit tests in `tests/test_runtime.py` to cover the new metadata sections.
- **[Configuration Management]** Audited `templates.yml` floating tags and reverted version pins back to `latest` per user instructions.

## [1.4.1] - 2026-06-05
### Fixed
- **[Security]** `modules/auto_configure.py`: Scoped SSL certificate bypass to individual API calls using save/restore in `try/finally`. Previously the global bypass affected the entire PowerShell session.
- **[Security]** `modules/compose_build.py`: Fixed `$matches` variable collision in secret filtering logic. The user-defined `$matches` variable shadowed the `-match` automatic variable, causing stack-local `.env` files to be incorrectly generated. Renamed to `$varMatches`.
- **[Security]** `tests/test_runtime.py`: Applied same `$matches` → `$varMatches` fix so the security test accurately validates the filtering logic.
- **[Config Management]** `modules/auto_configure.py`: Removed hardcoded `"password"` fallback for management credentials. Auth injection now loads from env vars, falls back to `.env` file, and skips gracefully with a warning if credentials are unavailable.
- **[Code Quality]** `modules/env_wizard.py`: Removed corrupted dead code at end of file (orphaned string fragments from a broken edit).
- **[Error Handling]** `modules/auto_configure.py`: Replaced empty catch blocks with structured warning logs on API stitching failures, and changed qbittorrent selection `-match` check to `-contains` to prevent false matches with `qbittorrent-vpn`.
- **[Error Handling]** `modules/directories.py`: Removed obsolete `.selected_services` flat file reading logic in favor of metadata lookup (`Get-Metadata`).
- **[Error Handling]** `modules/deploy_start.py`: Fixed deployment crash by reading stack information from `.metadata.json` (`Get-Metadata`) instead of the non-existent `.generated_stacks` file.
- **[Error Handling]** `modules/network.py`: Added a `$env:TEST_MODE` guard to bypass docker network configuration during headless E2E syntax/runtime checks.
- **[Architectural Design]** Split `utils/logger.py` into `utils/logger.py` (pure logging/external command runner) and `utils/state.py` (metadata/env file caching and persistence helpers).
- **[Performance]** `modules/env_wizard.py`: Batched all `Set-EnvVar` calls using the new `Save-EnvVars` helper in `utils/state.py`, reducing .env disk writes from 25 separate write cycles to a single batched operation.
- **[Code Quality]** Fully retired `.selected_services` flat file reads across the remaining components (`02a-port-check.ps1`, `modules/compose_build.py`, and setup routine).
- **[Security]** `.gitignore`: Updated to use case-insensitive matching for `AGENTS.md` to guarantee it is ignored on case-sensitive filesystems like Linux.
- **[Code Quality]** Unified path discovery: Introduced `Get-ProjectRoot` and `Get-DeployDir` in [utils/paths.py](../src/utils/paths.py) and replaced duplicated split-path inline calculations across all modules.
- **[Code Quality]** Unified registry flattening: Created `Get-RegistryList` in [utils/yaml_parser.py](../src/utils/yaml_parser.py) and removed duplicate array mapping logic in setup, compose-build, and auto-configure scripts.




## [1.4.0] - 2026-06-04
### Added
- **Automated Bootstrap Update**: Script now checks for project updates on launch and hot-reloads if found.
- **Smart Reconfiguration Menu**: Detected existing deployments now offer specialized sub-options (Add/Remove Services, Upgrade Templates, Full Reset).
- **Git Dependency Auto-Install**: Automatically offers to install Git via winget if missing during update checks.
- **Template Hashing**: Implemented SHA256 version tracking for `templates.yml` to signal when deployments are out of date.
- **One-Command Install**: Added a streamlined PowerShell one-liner to the README for new users.

## [1.3.0] - 2026-06-04
### Added
- **New Services**: Added FlareSolverr (Minimal), Audiobookshelf (Advanced), Scrutiny (Advanced), Vaultwarden (Advanced), and Navidrome (Advanced).
- **FlareSolverr Stitching**: Automatically configure FlareSolverr as a proxy in Prowlarr if selected.
- **Enhanced Health Checks**: Added the new services to the post-deployment health check summary.

## [1.2.0] - 2026-06-04
### Added
- **Expanded Auto-Stitching**: Automatically link SABnzbd and qBittorrent-VPN to PVRs, and PVRs to Seerr.
- **CrowdSec Integration**: Added CrowdSec to Advanced tier with automatic NPM Plus integration.
- **Service Health Check**: Added a real-time TCP port-check table to the final installation summary.
- **Privacy Rule**: qBittorrent auto-linking is now restricted to the VPN-enabled version only.

### Fixed
- Resolved "NewerThan" parameter binding error in `dockersetup.py` caused by operator misparsing.
- Optimized AIT test execution by bypassing initialization waits and health checks in `TEST_MODE`.
