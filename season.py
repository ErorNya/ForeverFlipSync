"""25 December to 4 January: the window's coin wears snow, its background has a few snowflakes and the
caption greets. The addon keeps the same days (ForeverFlip/Modules/Season.lua). The tray and the window
icon stay as they are, because they show the state and are looked for by their shape."""

from __future__ import annotations

import datetime


def greeting(day=None):
    """The caption of the season on this local date, None outside it."""
    day = day or datetime.date.today()
    if day.month == 12 and day.day >= 25:
        return 'Happy Winter Veil'
    if day.month == 1 and day.day <= 4:
        return 'Happy New Year'
    return None
