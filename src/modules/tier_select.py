import os
import questionary
from src.utils.paths import get_project_root, get_resource_path
from src.utils.logger import write_log, console, write_step, safe_confirm
from src.utils.state import get_metadata, set_metadata
from src.utils.yaml_parser import get_yaml_content, get_registry_list, YamlService

# Shared minimal-tier key set. services_frame.py (GUI) imports this so the two
# lists cannot drift out of sync.
MINIMAL_KEYS = {
    "sonarr", "radarr", "lidarr", "flaresolverr", "bazarr", "prowlarr",
    "sabnzbd", "seerr", "recyclarr", "plex", "watchtower", "docker-prune",
    "tautulli", "homepage"
}


def _matches_search(app, term: str) -> bool:
    term = term.lower().strip()
    if not term:
        return True
    return (
        term in app.key.lower()
        or term in (app.name or "").lower()
        or term in (app.description or "").lower()
    )


def _checklist_for(apps, selected, title):
    choices = [
        questionary.Choice(
            title=f"{svc.key} - {svc.description}" if svc.description else svc.key,
            value=svc.key,
            checked=(svc.key in selected)
        )
        for svc in apps
    ]
    result = questionary.checkbox(title, choices=choices).ask()
    return result or []


def select_services(preselected=None) -> list:
    """The interactive service selection. `preselected` (Change setup over an existing
    deployment: the apps its setup file lists) opens the wizard on that selection: the tier
    question defaults to it, the Advanced checklists start from it and replace the chosen
    categories, so an app can be taken out as well as added. Without it nothing changes:
    Minimal or Advanced starts from the minimal set and only adds."""
    write_step("Selecting Stack Services & Tier")
    project_root = get_project_root()
    services_path = get_resource_path("services.yml")

    from src.apps.loader import get_apps_list
    apps = get_apps_list()

    metadata = get_metadata()
    if os.getenv("SKIP_SELECTION") == "true" and metadata.get("selected_services"):
        write_log("[UPGRADE] Recovered existing service selection from metadata. Skipping menu.", level="DEBUG")
        console.print("[✓] Service selections loaded from metadata", style="green")
        return metadata["selected_services"]

    prefill = [str(k) for k in dict.fromkeys(preselected or []) if k]
    minimal_available = {app.key for app in apps if app.key in MINIMAL_KEYS}

    # 1. Tier selection
    tier_kwargs = {}
    if prefill:
        tier_kwargs["default"] = "1" if set(prefill) == minimal_available else "2"
    choice = questionary.select(
        "Choose Stack Tier Selection Mode:",
        choices=[
            questionary.Choice("Minimal (Standard Media Stack)", value="1"),
            questionary.Choice("Advanced (Custom Selection)", value="2")
        ],
        **tier_kwargs
    ).ask()

    selected = []

    # 2. Add minimal services (Change setup in Advanced mode starts from the saved selection)
    if prefill and choice == "2":
        write_log("Configuring services from the saved selection:", level="DEBUG")
        selected.extend(prefill)
    else:
        write_log("Configuring MINIMAL services:", level="DEBUG")
        for app in apps:
            if app.key in MINIMAL_KEYS:
                write_log(f" + {app.key}", level="DEBUG")
                selected.append(app.key)

    # 3. Custom / Advanced selections
    if choice == "2":
        categories = {}
        for app in apps:
            cat = app.stack_group.upper() if app.stack_group else "GENERAL"
            if not cat or cat == "NONE":
                cat = "UTILITIES"
            if cat not in categories:
                categories[cat] = []
            categories[cat].append(app)

        SEARCH_OPTION = "🔍 Search services..."
        cat_names = sorted(categories.keys())
        cat_choices = [
            questionary.Choice(title=cat, value=cat)
            for cat in cat_names
        ]
        chosen_cats = questionary.checkbox(
            "Which categories do you want to configure? (space to select, enter to confirm)",
            choices=cat_choices
        ).ask() or []

        for cat in chosen_cats:
            cat_selection = _checklist_for(categories[cat], selected, f"Select services in {cat}:")
            if prefill:
                # the checklist shows the saved state, so what is unchecked here is taken out
                in_cat = {app.key for app in categories[cat]}
                selected = [s for s in selected if s not in in_cat]
            for s in cat_selection:
                if s not in selected:
                    selected.append(s)

        # Optional search/filter pass, repeatable until the user is done
        while True:
            do_search = safe_confirm("\nSearch for a specific service to add?", default=False)
            if not do_search:
                break
            term = questionary.text("Search term (matches key, name, or description):").ask()
            if not term or not term.strip():
                continue
            matches = [app for app in apps if _matches_search(app, term)]
            if not matches:
                console.print(f"No services matched '{term}'.", style="yellow")
                continue
            search_selection = _checklist_for(matches, selected, f"Services matching '{term}':")
            for s in search_selection:
                if s not in selected:
                    selected.append(s)

    # 4. Dependency Mapping & Auto-Inclusion (Edge Case 11)
    db_addons = {
        "mariadb (+adminer)": "adminer",
        "postgresql (+cloudbeaver)": "cloudbeaver",
        "mongodb (+mongo-express)": "mongo-express"
    }
    for db, addon in db_addons.items():
        if db in selected and addon not in selected:
            selected.append(addon)
            write_log(f"Automatically added dependency helper application: {addon}", level="DEBUG")

    # 5. Recommendation Engine
    rec_map = {app.key: app.recommendations for app in apps if app.recommendations}

    suggested = []
    # Only suggest companion recommendations if custom/advanced setup mode (Tier 2) is chosen
    if choice == "2":
        for s in selected:
            # an app that was already selected has had its add-ons offered before
            if s in rec_map and s not in prefill:
                for rec in rec_map[s]:
                    if rec not in selected and rec not in suggested and rec.strip():
                        suggested.append(rec)
    
    if suggested:
        console.print("\n--- Recommended Add-ons ---", style="yellow")
        console.print("Based on your selections, we recommend adding these services:", style="grey50")
        
        rec_choices = [
            questionary.Choice(title=f"Add {rec}?", value=rec, checked=True)
            for rec in suggested
        ]
        
        confirmed_recs = questionary.checkbox(
            "Select recommended add-ons to enable:",
            choices=rec_choices
        ).ask()
        
        if confirmed_recs:
            for rec in confirmed_recs:
                if rec not in selected:
                    selected.append(rec)
                    write_log(f"Added recommended service: {rec}", level="DEBUG")

    # Update metadata
    metadata["selected_services"] = selected
    metadata["tier"] = choice
    set_metadata(metadata)
    write_log("Selection and Tier saved to metadata.", level="DEBUG")
    console.print("[✓] Service selection saved", style="green")
    
    return selected
