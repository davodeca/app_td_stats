"""The films the app comes with: the introduction, and one short film per new feature.

Written for this app. A film is a list of scenes. A scene says one thing: `show` is what stands on
the screen (one line per phrase, *stars* around what is lit), `say` is what the narrator says over
it, `art` one drawing of static/films/art.svg, `tone` the ground it stands on. `mood` is how
much of the music plays: 1 still, 2 a pulse, 3 driving, 4 the drop. A scene without words to say
lasts `secs`. `sound` is the music a film starts with (films.SOUNDS). Everything here can be changed in Admin, Intro; the narration is made again from
`say` there. The narrator never says the app's name, so the words sent to the voice hold no names.
"""
from __future__ import annotations


def _s(show: str, say: str = "", art: str = "", tone: str = "red", mood: int = 1, secs: float = 0) -> dict:
    return {"show": show, "say": say, "art": art, "tone": tone, "mood": mood, "secs": secs}


# Only how to use the app: one scene, one thing to tap. The first half sends a day, the second half
# shows the other tabs; the music changes between them (scripts/make_film_track.py).
MAIN = {
    "key": "main", "kind": "intro", "title": "How it works", "file": "voice-how-it-works.mp3", "speed": 1.13, "sound": "two",
    "line": "What to tap, and when. Under a minute.",
    "was": ("7832e289d278f41e",),  # earlier versions of these scenes: where nobody changed them, this one takes their place
    "scenes": [
        _s("How it\n*works*", "Here is how it works.", "app", "dark", 2),
        _s("After trading\nopen *Submit*", "After you trade, open Submit.", "tap-submit", "red", 3),
        _s("Pick\n*the day*", "Pick the day.", "days", "dark", 3),
        _s("Orders\nand *balance*\nSend pictures", "Add pictures of your orders and your balance, then tap Send pictures.", "pictures", "red", 3),
        _s("*Check*\nwhat is\nmarked", "The app reads every line. Tap anything that is marked, and correct it.", "check", "dark", 3),
        _s("*Save*\nthe day", "Then save the day. Only saved days count.", "save", "red", 3),
        _s("No trades?\n*Say so*", "No trades? Tap No trades this day.", "rest", "dark", 3, 3.3),  # up to the bar the music changes on
        _s("*Week*\nWho leads", "Week shows who is in front.", "tap-week", "red", 3),
        _s("Weekend\n*Vote*", "At the weekend, vote for the market that counts next.", "ballot", "dark", 3),
        _s("*Breakdown*\nWhat worked", "Breakdown shows what made you money, and what cost you.", "tap-breakdown", "red", 3),
        _s("*Challenge*\nA firm's rules\nYour trades", "Challenge checks your trades against a prop firm's rules.", "tap-challenge", "dark", 3),
        _s("*You*\nAlerts, widget\nand the look", "Under You, turn on alerts, add the widget, and pick your look.", "tap-you", "red", 3),
        _s("Your turn\n*Send a day*", "That is everything. Send your first day.", "tap-submit", "dark", 3, 2.9),  # and to its last hit
    ],
}

MARKET_VOTE = {
    "key": "market-vote", "kind": "update", "title": "The market vote",
    "line": "One market counts each week, and you choose it together.", "link": "/market",
    "scenes": [
        _s("A change\nto the *rules*", "A small change to the rules.", "folder", "dark", 2),
        _s("One tap\n*One market*", "Each weekend, everyone votes for one market.", "ballot", "red", 3),
        _s("Only that\nmarket *counts*", "The winner is the only market that scores. Trade anything else you like. It simply won't count.", "target", "dark", 3),
        _s("Same week\n*Same ground*", "So everyone is judged on the same ground.", "scales", "red", 3),
        _s("*You*, then\nMarket vote", "It opens at the weekend. Do take part.", "clock", "dark", 2),
    ],
}

FIRM_SEARCH = {
    "key": "firm-search", "kind": "update", "title": "Find a prop firm",
    "line": "Search by rule, or ask which firms suit your trades.", "link": "/challenges/firms",
    "scenes": [
        _s("The files are\n*in order*", "The prop firm files have been put in order.", "folder", "dark", 2),
        _s("Search by name\nBy rule\n*By what you want*", "Search by name, by rule, or simply by what you want.", "scan", "red", 3),
        _s("Which one\n*suits you?*", "Better still, ask which firms suit you. The answer comes from your own trades.", "target", "dark", 3),
        _s("*Challenge*, then\nFind a firm", "You will find it under Challenge. Some of the results may be unflattering.", "door", "red", 2),
    ],
}

BUILT_IN = (MAIN, MARKET_VOTE, FIRM_SEARCH)
