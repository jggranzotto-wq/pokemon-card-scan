"""User settings live outside the repo. Environment variables override the file."""

from __future__ import annotations

import json
import os
from pathlib import Path

ENV_KEYS = {
    "pokemon_tcg_api_key": "POKEMONTCG_API_KEY",
    "collectr_api_key": "COLLECTR_API_KEY",
    "collectr_api_base": "COLLECTR_API_BASE",
    "collectr_search_path": "COLLECTR_SEARCH_PATH",
    "collectr_product_path": "COLLECTR_PRODUCT_PATH",
    "collection_api_origin": "CARDWATCH_API_ORIGIN",
    "collection_password": "COLLECTION_PASSWORD",
    "usd_cad_rate": "USD_CAD_RATE",
    "gemini_api_key": "GEMINI_API_KEY",
}

DEFAULTS = {
    "pokemon_tcg_api_key": "",
    "collectr_api_key": "",
    "collectr_api_base": "https://api.getcollectr.com",
    "collectr_search_path": "/v1/catalog/search",
    "collectr_product_path": "/v1/catalog/products/{id}",
    "collection_api_origin": "",
    "collection_password": "",
    "usd_cad_rate": "",
    "show_cad": True,
    "region": None,
    "window": None,
    "splitter": None,
    "save_last_capture": True,
    "hotkey_scan": "F8",
    "hotkey_watch": "F9",
    "hotkey_unlock": "F10",
    "catalog_languages": "en,ja,zh-tw,zh-cn",
    "edition": "unlimited",
    "gemini_api_key": "",
    "gemini_model": "",
}


def data_dir() -> Path:
    override = os.environ.get("CARDWATCH_DATA_DIR", "").strip()
    if override:
        path = Path(override)
    elif os.name == "nt":
        path = Path(os.environ.get("APPDATA", str(Path.home()))) / "CardWatch"
    else:
        path = Path.home() / ".cardwatch"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return data_dir() / "config.json"


def catalog_path() -> Path:
    return data_dir() / "catalog.sqlite"


_LAST_GOOD: dict | None = None


def load_config() -> dict:
    """Read config.json. A transient read failure keeps the last good settings."""
    global _LAST_GOOD
    file_values: dict = {}
    path = config_path()
    if path.is_file():
        loaded = None
        for _attempt in range(3):
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                break
            except (OSError, json.JSONDecodeError):
                loaded = None
        if isinstance(loaded, dict):
            file_values = loaded
        elif _LAST_GOOD is not None:
            return dict(_LAST_GOOD)
    merged = dict(DEFAULTS)
    merged.update({key: value for key, value in file_values.items() if key in DEFAULTS or key == "region"})
    if str(merged.get("gemini_api_key") or "").strip() or _LAST_GOOD is None:
        _LAST_GOOD = dict(merged)
    return merged


def save_config(values: dict) -> None:
    current = load_config()
    current.update(values)
    # Never persist a value that only exists because an env var overrode it.
    path = config_path()
    path.write_text(json.dumps(current, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def setting(config: dict, key: str) -> str:
    env_name = ENV_KEYS.get(key, "")
    if env_name:
        env_value = os.environ.get(env_name, "").strip()
        if env_value:
            return env_value
    value = config.get(key, "")
    return "" if value is None else str(value).strip()


def env_is_set(key: str) -> bool:
    env_name = ENV_KEYS.get(key, "")
    return bool(env_name and os.environ.get(env_name, "").strip())


def runtime_env(config: dict) -> dict[str, str]:
    """Env mapping used by price calls. File settings fill holes left by the process env."""
    env = dict(os.environ)
    for key, env_name in ENV_KEYS.items():
        if not env.get(env_name, "").strip():
            env[env_name] = setting(config, key)
    return env
