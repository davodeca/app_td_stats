# ROADMAP

The section below is section 11 of the build specification (`PROMPT.md`),
recorded verbatim. None of it is implemented.

---

## 11. FUTURE DIRECTIONS — BUILD NONE OF THIS NOW

Write this section verbatim into `ROADMAP.md`. It is recorded so the
architecture leaves room, NOT so it gets implemented. Add no UI, routes, tables
or dependencies for any of it. Its only influence: where a v1 choice would make
one of these impossible later, pick the other choice.

Parked, pending an explicit decision to go bigger:
1. Trade battles opened to the public as its own app.
2. Battles plus minigames plus a TikTok-style scroll feed.
3. A browser-styled app with social logins, user-made games, and a feed of
   other people's games.
4. Connecting out to other apps while keeping a feed and minigames.

Forward-compatibility rules for v1:
- No hardcoded assumption of exactly two players anywhere. A battle has N
  participants through the join table, even though N=2 today.
- Battles, seasons and rulesets are rows in tables, not constants in code.
- Identity is a `players` row with a nullable `auth_identity`. v1 uses a name
  dropdown and no passwords; nothing may assume a player can never have an
  account.
- Extraction, scoring and AI review are separate modules with plain function
  signatures, importable without the web layer. No logic in templates or route
  handlers.
