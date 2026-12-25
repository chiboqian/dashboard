"""Shared configuration helper for resolving the target Google Cast display name."""

import os

DEFAULT_DISPLAY_NAME = "Office Display"
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read_env_display_name(env_path=None):
    """Read DISPLAY_NAME from .env without requiring external dotenv packages."""
    path = env_path or os.path.join(_BASE_DIR, ".env")
    try:
        with open(path, encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == "DISPLAY_NAME":
                    val = value.strip()
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        val = val[1:-1]
                    return val.strip()
    except FileNotFoundError:
        pass
    return ""


def get_display_name(cli_device=None):
    """Resolve display name: CLI argument > DISPLAY_NAME env/.env > default."""
    if cli_device:
        return cli_device
    env_val = os.environ.get("DISPLAY_NAME", "").strip()
    if env_val:
        return env_val
    file_val = _read_env_display_name()
    if file_val:
        return file_val
    return DEFAULT_DISPLAY_NAME
