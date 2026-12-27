from pathlib import Path
import os


PROJECT_DIR = Path(__file__).parent.parent.resolve()
CONFIG_FILE = PROJECT_DIR / "config.txt"
_BOOL_VALUES = {"true": True, "1": True, "yes": True,
                "false": False, "0": False, "no": False}


def pipeline_images():
    """Allow a worker to process an isolated download batch."""
    return Path(os.environ.get("VLCAPTIONER_IMAGES", str(PROJECT_DIR / "images"))).resolve()


def read_settings(path):
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    settings = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8-sig").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            # Setup errors reach the UI and logs. A bad line can contain an API key.
            raise ValueError(f"Invalid line {line_number} in {path}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        settings[key.strip().upper()] = value.strip()
    return settings


def load_setting(setting_name, default=None):
    value = read_settings(CONFIG_FILE).get(setting_name, default)
    if value is None or not str(value).strip():
        raise ValueError(f"Missing {setting_name} in {CONFIG_FILE}")
    return str(value).strip(), CONFIG_FILE


def load_positive_int(setting_name, default=None):
    value, config = load_setting(setting_name, default)
    try:
        result = int(value)
    except ValueError as error:
        raise ValueError(f"{setting_name} must be a positive integer") from error
    if result < 1:
        raise ValueError(f"{setting_name} must be at least 1")
    return result, config


def load_bool(setting_name, default="false"):
    value, config = load_setting(setting_name, default)
    try:
        return _BOOL_VALUES[value.lower()], config
    except KeyError:
        raise ValueError(f"{setting_name} must be true or false") from None


def refiner_defaults():
    """Keep valid UI defaults even when another option is malformed."""
    try:
        settings = read_settings(CONFIG_FILE)
    except (OSError, ValueError):
        settings = {}
    return {
        key.lower(): _BOOL_VALUES.get(settings.get(key, "").lower(), False)
        for key in ("REFINER_THINKING", "REFINER_JSON")
    }
