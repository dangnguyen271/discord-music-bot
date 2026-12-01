import logging
import os

from dotenv import load_dotenv

from musicbot.bot import MusicBot
from musicbot.config import load_settings


def main() -> None:
    load_dotenv()
    settings = load_settings(os.environ)
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    MusicBot(settings).run(settings.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
