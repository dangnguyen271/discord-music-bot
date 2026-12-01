from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    discord_token: str = field(repr=False)
    dev_guild_id: int | None
    db_path: str
    pot_provider_url: str
    log_level: str


def load_settings(env: Mapping[str, str]) -> Settings:
    token = env.get("DISCORD_TOKEN", "").strip()
    if not token:
        raise ValueError("DISCORD_TOKEN is required")
    guild = env.get("DEV_GUILD_ID", "").strip()
    return Settings(
        discord_token=token,
        dev_guild_id=int(guild) if guild else None,
        db_path=env.get("DB_PATH") or "data/musicbot.db",
        pot_provider_url=env.get("POT_PROVIDER_URL") or "http://127.0.0.1:4416",
        log_level=env.get("LOG_LEVEL") or "INFO",
    )
