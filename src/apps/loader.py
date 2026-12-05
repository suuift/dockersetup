import os
import pkgutil
import importlib
from typing import Dict, List
from src.apps.base_app import BaseApp

_loaded_apps: Dict[str, BaseApp] = {}

def load_apps() -> Dict[str, BaseApp]:
    global _loaded_apps
    if _loaded_apps:
        return _loaded_apps

    package_dir = os.path.dirname(__file__)
    for _, module_name, _ in pkgutil.iter_modules([package_dir]):
        if module_name in ["base_app", "loader"]:
            continue
        try:
            full_module_name = f"src.apps.{module_name}"
            module = importlib.import_module(full_module_name)
            
            for attribute_name in dir(module):
                try:
                    attribute = getattr(module, attribute_name)
                    if isinstance(attribute, type) and issubclass(attribute, BaseApp) and attribute is not BaseApp:
                        app_instance = attribute()
                        if app_instance.key:
                            existing = _loaded_apps.get(app_instance.key)
                            if existing is not None and type(existing) is not type(app_instance):
                                from src.utils.logger import write_log
                                write_log(
                                    f"Duplicate app key '{app_instance.key}': "
                                    f"{type(app_instance).__name__} (module '{module_name}') "
                                    f"overrides {type(existing).__name__}",
                                    level="WARN",
                                )
                            _loaded_apps[app_instance.key] = app_instance
                except Exception as ex:
                    from src.utils.logger import write_log
                    write_log(f"Failed to load class '{attribute_name}' in '{module_name}': {str(ex)}", level="ERROR")
        except Exception as e:
            from src.utils.logger import write_log
            write_log(f"Failed to load app plugin '{module_name}': {str(e)}", level="ERROR")
            
    return _loaded_apps

def get_templates_fingerprint() -> str:
    """SHA-256 over every plugin's compose template (sorted by key).

    Replaces the legacy templates.yml file hash for upgrade detection now
    that service templates live in the dynamic plugin registry.
    """
    import hashlib
    apps = load_apps()
    sha256 = hashlib.sha256()
    for key in sorted(apps):
        sha256.update(key.encode("utf-8"))
        try:
            sha256.update(apps[key].get_compose_template().encode("utf-8"))
        except Exception as e:
            from src.utils.logger import write_log
            write_log(f"Template fingerprint: could not read template for '{key}': {str(e)}", level="WARN")
    return sha256.hexdigest().upper()

def get_apps_list() -> List[BaseApp]:
    apps_dict = load_apps()
    return sorted(apps_dict.values(), key=lambda x: x.key)
