"""The films the app comes with: the introduction, and one short film per new feature.

Written for this app. A film is a list of scenes. A scene says one thing: `show` is what stands on
the screen (one line per phrase, *stars* around what is lit), `say` is what the narrator says over
it, `art` one drawing from templates/_film_art.html, `tone` the ground it stands on. `mood` is how
much of the music plays: 1 still, 2 a pulse, 3 driving, 4 the drop. A scene without words to say
lasts `secs`. Everything here can be changed in Admin, Intro; the narration is made again from
`say` there. The narrator never says the app's name, so the words sent to the voice hold no names.
"""
from __future__ import annotations


def _s(show: str, say: str = "", art: str = "", tone: str = "red", mood: int = 1, secs: float = 0) -> dict:
    return {"show": show, "say": say, "art": art, "tone": tone, "mood": mood, "secs": secs}


MAIN = {
    "key": "main", "kind": "intro", "title": "Your briefing",
    "line": "What this is, how a week works, and what is expected of you.",
    "scenes": [
        _s("Good evening.", "Good evening.", "figure", "dark"),
        _s("A private\n*competition*", "You have been invited to a private competition.", "door", "dark"),
        _s("Your friends\nOne week\n*One question*", "Your friends. The same week. And one question.", "table", "red", 2),
        _s("Who can\n*actually*\ntrade?", "Which of you can actually trade?", "target", "red", 2),
        _s("Every week\nstarts at\n*0.00%*", "The terms are simple. Every week, everyone starts from zero.", "clock", "dark", 2),
        _s("Trade\n*Take a picture*\nSend it", "Trade as you normally would. When the day is over, send a picture of your orders.", "phone", "red", 3),
        _s("Every line\nis *read*", "Every line of it will be read for you.", "scan", "red", 3),
        _s("Nothing counts\nuntil *you*\nconfirm it", "But nothing counts until you have confirmed it yourself.", "stamp", "dark", 3),
        _s("Big account?\n*No advantage*", "Your result is measured against your own starting balance. A large account buys you nothing.", "scales", "red", 3),
        _s("One vote\n*One market*", "Each weekend, you vote on a market. The one you choose together is the one that counts.", "ballot", "dark", 3),
        _s("Sunday\n*Highest return*\ntakes the week", "On Sunday, the week closes. The highest return takes it.", "cup", "red", 3),
        _s("Then the part\nmost people\n*avoid*", "Then comes the part most people avoid.", "", "dark", 1),
        _s("What worked\nWhat it cost\n*What you repeat*", "The breakdown. What worked. What it cost you. And the mistake you keep repeating.", "candles", "dark", 1),
        _s("A harder test?\n*It is on file*", "Should you want a harder test, the prop firms are on file. Their rules, your trades, an honest answer.", "folder", "red", 2),
        _s("It stays\nin *this room*", "Everything you share stays with the people in this room.", "lock", "dark", 2),
        _s("The week has\n*already started*", "That is all you need. The week has already started.", "clock", "red", 2),
        _s("Good luck", "Good luck. I suspect your friends will need it more.", "figure", "dark", 1),
        _s("*Trade*", art="candles", tone="red", mood=4, secs=0.9375),
        _s("*Send*", art="phone", tone="dark", mood=4, secs=0.9375),
        _s("*Confirm*", art="stamp", tone="red", mood=4, secs=0.9375),
        _s("*Vote*", art="ballot", tone="dark", mood=4, secs=0.9375),
        _s("*Climb*", art="line", tone="red", mood=4, secs=0.9375),
        _s("*Repeat*", art="clock", tone="dark", mood=4, secs=0.9375),
        _s("*Win the week*", art="cup", tone="red", mood=4, secs=1.875),
        _s("*TradeBattle*\nBegin", art="mark", tone="dark", mood=4, secs=6),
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
