"""The donate message, its payment QR, and the every-3rd-song counter."""

import io
import logging
from importlib.resources import files

import discord

log = logging.getLogger(__name__)

DONATE_TEXT = "Hãy donate vì Đăng đã hát 3 bài:\nSTK: 6420800306\nNgân hàng: BIDV"
DONATE_EVERY = 3
_QR_ASSET = files("musicbot") / "assets" / "donate_qr.png"
_QR_WARNED = False


def qr_file() -> discord.File | None:
    """A fresh QR attachment (File objects are single-use), or None if the asset is unreadable."""
    global _QR_WARNED
    try:
        data = _QR_ASSET.read_bytes()
    except OSError as e:
        if not _QR_WARNED:
            _QR_WARNED = True
            log.warning("Donate QR image unavailable, sending text only: %s", e)
        return None
    return discord.File(io.BytesIO(data), filename="donate_qr.png")


def qr_kwargs() -> dict[str, discord.File]:
    """Keyword args for send()/send_message(): the QR attachment, or nothing if it's unavailable."""
    qr = qr_file()
    return {"file": qr} if qr is not None else {}


class DonateCounter:
    """Counts song starts; True on every DONATE_EVERY-th."""

    def __init__(self) -> None:
        self._count = 0

    def on_track_start(self) -> bool:
        self._count += 1
        return self._count % DONATE_EVERY == 0

    def reset(self) -> None:
        self._count = 0
