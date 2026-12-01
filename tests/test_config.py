import pytest

from musicbot.config import load_settings


def test_defaults():
    s = load_settings({"DISCORD_TOKEN": "t"})
    assert (s.dev_guild_id, s.db_path, s.pot_provider_url, s.log_level) == (None, "data/musicbot.db", "http://127.0.0.1:4416", "INFO")


def test_dev_guild_parsed():
    assert load_settings({"DISCORD_TOKEN": "t", "DEV_GUILD_ID": "123"}).dev_guild_id == 123


def test_missing_token():
    with pytest.raises(ValueError, match="DISCORD_TOKEN"):
        load_settings({})


def test_repr_hides_token():
    assert "secret-token" not in repr(load_settings({"DISCORD_TOKEN": "secret-token"}))
