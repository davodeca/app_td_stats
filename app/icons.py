"""The interface's icons: one drawing each, shown in whichever family a person picks.

Every icon is drawn once, on a 24 by 24 grid, in up to three parts: the outline, the area the outline
closes, and the marks that lie on that area. A family is only a way of inking those parts (static/app.css,
"The icon families"): Line leaves the area empty, Two-tone tints it, Solid fills it and cuts the marks out,
Bold and Sharp change the pen. So a family can never lack an icon, and two families never meet on a page.

The pen has one weight on the screen whatever size an icon is drawn at: the stylesheet scales it.
"""
from __future__ import annotations

from markupsafe import Markup

FAMILIES = {"auto": "Match style", "line": "Line", "bold": "Bold", "duo": "Two-tone", "solid": "Solid", "sharp": "Sharp"}

_RING = "M12 3.5a8.5 8.5 0 1 1 0 17 8.5 8.5 0 0 1 0-17z"
_SQUARES = "".join(f"M{x} {y}h5a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1h-5a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1z" for x, y in ((5, 4), (14, 4), (5, 13), (14, 13)))
_CARD = "M5 5h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"

# name: (outline, area, marks)
ICONS: dict[str, tuple[str, str, str]] = {
    # the tabs
    "week": ("M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM17 6h2.5a.5.5 0 0 1 .5.5V8a3 3 0 0 1-3 3M7 6H4.5a.5.5 0 0 0-.5.5V8a3 3 0 0 0 3 3",
             "M7 4h10v5a5 5 0 0 1-10 0z", ""),
    "submit": ("M12 15V4M7.5 8.5 12 4l4.5 4.5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3", "M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3z", ""),
    "challenge": (_RING, _RING, "M12 8a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM12 11.9v.2"),
    "breakdown": ("M4 20h16M7 16v-4M12 16V7M17 16v-7", "M5.2 11h3.6v6H5.2zM10.2 6h3.6v11h-3.6zM15.2 8h3.6v9h-3.6z", ""),
    "you": ("M12 4a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM4.5 20a7.5 7.5 0 0 1 15 0", "M12 4a4 4 0 1 1 0 8 4 4 0 0 1 0-8zM4.5 20a7.5 7.5 0 0 1 15 0z", ""),
    "desk": ("M4 5h16v11H4zM8 20h8M12 16v4", "M4 5h16v11H4z", "M7.5 8.5l2 2-2 2M12 12.5h3.5"),
    # the rows of the You page
    "pictures": (_CARD, _CARD, "M4.5 16.5l4.5-5 4 4 2.5-2.5 4 4M15.5 10.2a1.4 1.4 0 1 0 0-2.8 1.4 1.4 0 0 0 0 2.8"),
    "market": ("M4 20h16M6 16l4-5 3.5 3L19 7M19 7h-4M19 7v4", "M6 16l4-5 3.5 3L19 7v13H6z", ""),
    "clock": (_RING, _RING, "M12 7.5V12l3 2"),
    "drop": ("M12 3.5c3.6 4 5.8 7 5.8 10.2a5.8 5.8 0 0 1-11.6 0c0-3.2 2.2-6.2 5.8-10.2z",
             "M12 3.5c3.6 4 5.8 7 5.8 10.2a5.8 5.8 0 0 1-11.6 0c0-3.2 2.2-6.2 5.8-10.2z", "M9.2 14a2.8 2.8 0 0 0 2.8 2.8"),
    "bell": ("M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 2h-14l1.5-2zM10 20.5a2.2 2.2 0 0 0 4 0", "M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 2h-14l1.5-2z", ""),
    "widget": (_SQUARES, _SQUARES, ""),
    "phone": ("M8 3h8a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z", "M8 3h8a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z",
              "M12 7.5v6.5M9.5 11.5 12 14l2.5-2.5M10.5 18h3"),
    "key": ("M8 15a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7zM11.5 11.5H20.5M18 11.5v3M15 11.5v2", "M8 15a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z", "M7.4 11.5h.2"),
    "players": ("M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3.5 19a5.5 5.5 0 0 1 11 0M15.5 5.3a3 3 0 0 1 0 5.4M17 14.2a5.5 5.5 0 0 1 3.5 4.8",
                "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3.5 19a5.5 5.5 0 0 1 11 0z", ""),
    "ballot": ("M5 5h14v14H5z", "M5 5h14v14H5z", "M8.5 12l2.5 2.5 4.5-5"),
    "sliders": ("M4 7h8.5M17.5 7H20M4 17h2.5M11.5 17H20M15 9.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM9 19.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
                "M15 9.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM9 19.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z", ""),
    "screen": (_CARD, _CARD, "M10 9l5 3-5 3z"),
    "record": ("M6 3.5h9l3.5 3.5v13H6z", "M6 3.5h9l3.5 3.5v13H6z", "M9 10h6M9 13.5h6M9 17h4"),
    "calendar": ("M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM8.5 3v3M15.5 3v3",
                 "M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z", "M4.8 9.5h14.4M8.5 14.5l2.5 2.5 4.5-4.5"),
    "message": ("M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z",
                "M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z", "M8 9h8M8 12.3h5"),
    "pulse": ("M3 12h4l2.5-6 5 12 2.5-6h4", "", ""),
    "play": ("M8 5.5l10.5 6.5L8 18.5z", "M8 5.5l10.5 6.5L8 18.5z", ""),
    "send": ("M4 12l16-8-6 16-2.5-6.5L4 12z", "M4 12l16-8-6 16-2.5-6.5L4 12z", "M11.5 13.5 19.4 4.6"),
    "download": ("M12 4v11M7.5 10.5 12 15l4.5-4.5M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3", "M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3z", ""),
    "bin": ("M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.2a1 1 0 0 0 1 .8h7.4a1 1 0 0 0 1-.8L17.5 7", "M6.5 7l.8 12.2a1 1 0 0 0 1 .8h7.4a1 1 0 0 0 1-.8L17.5 7z", "M10.2 10.8v5.6M13.8 10.8v5.6"),
    # arrows: they only point, so they are a pen stroke in every family
    "forward": ("M9 5l7 7-7 7", "", ""),
    "back": ("M15 5l-7 7 7 7", "", ""),
}


def icon(name: str, css: str = "list-icon", size: int = 20) -> Markup:
    """One icon as inline SVG. Always beside its words, so a screen reader is told to skip it."""
    outline, area, marks = ICONS[name]
    parts = (f'<path class="i-area" d="{area}"/>' if area else "") + f'<path d="{outline}"/>' + (f'<path class="i-mark" d="{marks}"/>' if marks else "")
    return Markup(f'<svg class="icon {css}" viewBox="0 0 24 24" width="{size}" height="{size}" aria-hidden="true" focusable="false">{parts}</svg>')
