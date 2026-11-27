"""Local configuration. Secrets are read at runtime and never logged."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get('GISCLOUD_CONFIG', ROOT / 'config.json')).resolve()
CONFIG = json.loads(CONFIG_PATH.read_text(encoding='utf-8')) if CONFIG_PATH.exists() else {}


def local_path(key, default):
    path = Path(CONFIG.get(key, default)).expanduser()
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


EXPORT = local_path('export_dir', 'data/export')
INPUT = local_path('input_dir', 'data/input')
WORK = local_path('work_dir', 'data/transfer')
MAP_ID = int(CONFIG.get('source_map_id', 0))
LAYER_ID = int(CONFIG.get('source_layer_id', 0))
MAIN_LAYER = int(CONFIG.get('main_layer_id', 0))
ISOTOPE_LAYER = int(CONFIG.get('isotope_layer_id', 0))
TARGETS = {MAIN_LAYER: int(CONFIG.get('main_map_id', 0)),
           ISOTOPE_LAYER: int(CONFIG.get('isotope_map_id', 0))}


def validate_targets():
    ids = [MAIN_LAYER, ISOTOPE_LAYER]
    if any(value <= 0 for value in ids) or len(set(ids)) != 2:
        raise ValueError('Configure two distinct positive target layer IDs in config.json')
    if LAYER_ID in ids:
        raise ValueError('Source and target layers must be different')
    if any(value <= 0 for value in TARGETS.values()):
        raise ValueError('Configure positive target map IDs in config.json')


def api_key():
    value = os.environ.get('API_KEY', '').strip()
    if value:
        return value
    env_path = Path(os.environ.get('GISCLOUD_ENV_FILE', ROOT / '.env'))
    if env_path.exists():
        for raw in env_path.read_text(encoding='utf-8-sig').splitlines():
            name, separator, value = raw.strip().partition('=')
            if separator and name.strip() == 'API_KEY':
                value = value.strip().strip('\"\'')
                if value:
                    return value
    raise ValueError('Set API_KEY in the environment or in the local .env file')
