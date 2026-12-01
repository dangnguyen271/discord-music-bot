"""The donate message and the every-3rd-song counter."""

DONATE_TEXT = "Hãy donate vì Đăng đã hát 3 bài:\nSTK: 6420800306\nNgân hàng: BIDV"
DONATE_EVERY = 3


class DonateCounter:
    """Counts song starts; True on every DONATE_EVERY-th."""

    def __init__(self) -> None:
        self._count = 0

    def on_track_start(self) -> bool:
        self._count += 1
        return self._count % DONATE_EVERY == 0

    def reset(self) -> None:
        self._count = 0
