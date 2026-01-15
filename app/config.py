"""Application configuration management."""

import os
from pathlib import Path
from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Application
    app_name: str = "Solar Control"
    secret_key: str = "change-this-in-production"
    debug: bool = False

    # Database
    database_url: str = "sqlite:///./data/solar_control.db"

    # Meshtastic
    mesh_serial_port: str = "/dev/meshtastic"  # Use udev symlink for stable path
    mesh_channel_psk: str = ""  # REQUIRED: Generate unique PSK, never use default
    mesh_hop_limit: int = 3  # Limit mesh hops for control messages
    mesh_hmac_secret: str = ""  # REQUIRED: Shared secret for message authentication
    mesh_use_binary_protocol: bool = False  # Use binary protocol (requires firmware v2+)

    # JWT
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440  # 24 hours

    # Timezone
    timezone: str = "UTC"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    settings = Settings()

    # Warn about insecure configuration
    if not settings.mesh_channel_psk or settings.mesh_channel_psk == "AQ==":
        import logging
        logging.getLogger(__name__).warning(
            "SECURITY WARNING: mesh_channel_psk is not set or using default. "
            "Generate a unique PSK with: meshtastic --ch-set psk random --ch-index 0"
        )

    if not settings.mesh_hmac_secret:
        import logging
        logging.getLogger(__name__).warning(
            "SECURITY WARNING: mesh_hmac_secret is not set. "
            "Message authentication is disabled. Set MESH_HMAC_SECRET in .env"
        )

    return settings


# Ensure data directory exists
def ensure_data_dir():
    """Create data directory if it doesn't exist."""
    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
