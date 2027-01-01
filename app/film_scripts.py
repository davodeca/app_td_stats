"""The films the app comes with: the introduction, and one short film per new feature.

Written for this app. A film is a list of scenes. A scene says one thing: `show` is what stands on
the screen (one line per phrase, *stars* around what is lit), `say` is what the narrator says over
it, `art` one drawing of static/films/art.svg, `tone` the ground it stands on. `mood` is how
much of the music plays: 1 still, 2 a pulse, 3 driving, 4 the drop. A scene without words to say
lasts `secs`. `sound` is the music a film starts with (films.SOUNDS). Everything here can be changed in Admin, Films; the narration is made again from
`say` there. The narrator never says the app's name, so the words sent to the voice hold no names.
"""
from __future__ import annotations


def _s(show: str, say: str = "", art: str = "", tone: str = "red", mood: int = 1, secs: float = 0) -> dict:
    return {"show": show, "say": say, "art": art, "tone": tone, "mood": mood, "secs": secs}


CUT = 0.4166  # one beat of the music, 60 / 144: how long each of the last words stands

# The first film ("Your briefing") and the second ("How it works") in one, quicker, with what the second
# generation brought. The music changes on the 2.0 (scripts/make_film_track.py), and its last hit is the app's mark.
MAIN = {
    "key": "main", "kind": "intro", "title": "TradeBattle 2.0", "file": "voice-second-generation.mp3", "sound": "two",
    "line": "What this is, how to use it, and what is new.",
    "was": ("7832e289d278f41e", "a5c40238878830ea"),  # earlier versions of these scenes: where nobody changed them, this one takes their place
    "waits": True,  # and then it is for every player, from the moment the admin starts it
    "turn": 16,  # the scene the music changes on, whoever's music it is
    "scenes": [
        _s("Good evening.", "Good evening.", "figure", "dark", 2),
        _s("A private\n*competition*", "You have been invited to a private competition.", "door", "red", 2),
        _s("Your friends\nOne week\n*One question*", "Your friends. The same week. And one question.", "table", "dark", 2),
        _s("Who can\n*actually*\ntrade?", "Which of you can actually trade?", "target", "red", 3),
        _s("Every week\nstarts at\n*0.00%*", "The terms are simple. Every week, everyone starts from zero.", "clock", "dark", 3),
        _s("How it\n*works*", "Here is how it works.", "app", "red", 3),
        _s("After trading\nopen *Submit*", "After you trade, open Submit.", "tap-submit", "dark", 3),
        _s("Pick\n*the day*", "Pick the day.", "days", "red", 3),
        _s("Orders\nand *balance*\nSend pictures", "Add pictures of your orders and your balance, then tap Send pictures.", "pictures", "dark", 3),
        _s("*Check*\nwhat is\nmarked", "The app reads every line. Tap anything that is marked, and correct it.", "check", "red", 3),
        _s("*Save*\nthe day", "Then save the day. Only saved days count.", "save", "dark", 3),
        _s("No trades?\n*Say so*", "No trades? Tap No trades this day.", "rest", "red", 3),
        _s("*Week*\nWho leads", "Week shows who is in front.", "tap-week", "dark", 3),
        _s("Sunday\n*Highest return*\ntakes the week", "On Sunday, the week closes. The highest return takes it.", "cup", "red", 3),
        _s("Then the part\nmost people\n*avoid*", "Then comes the part most people avoid.", "scales", "dark", 3),
        _s("*Breakdown*\nWhat worked", "Breakdown shows what made you money, and what cost you.", "tap-breakdown", "red", 3, 3.3),  # up to the bar the music changes on
        _s("*2.0*\nThe second\ngeneration", "This is the second generation.", "second", "dark", 3),
        _s("New\n*Vote* for\nthe market", "You vote together for the market that counts.", "ballot", "red", 3),
        _s("New\nThe *Challenge*\nof a real firm", "And your trades can take a real prop firm's challenge.", "tap-challenge", "dark", 3),
        _s("*Yours*\nLook, alerts\nand widget", "Make it yours. The look, the alerts, the widget.", "tap-you", "red", 3),
        _s("A clean start\n*Week 1*", "And a clean start. This is week one.", "days", "dark", 3),
        _s("It has\n*already started*", "That is all you need. The week has already started.", "clock", "red", 3),
        _s("Good luck", "Good luck. I suspect your friends will need it more.", "figure", "dark", 3),
        _s("*Trade*", art="candles", tone="red", mood=4, secs=CUT),
        _s("*Send*", art="phone", tone="dark", mood=4, secs=CUT),
        _s("*Confirm*", art="stamp", tone="red", mood=4, secs=CUT),
        _s("*Vote*", art="ballot", tone="dark", mood=4, secs=CUT),
        _s("*Climb*", art="line", tone="red", mood=4, secs=CUT),
        _s("*Repeat*", art="clock", tone="dark", mood=4, secs=CUT),
        _s("*Win the week*", art="cup", tone="red", mood=4, secs=2 * CUT),
        _s("*TradeBattle*\n2.0", art="mark", tone="dark", mood=4, secs=3.4),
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
