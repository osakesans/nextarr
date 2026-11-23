"""Discord `!highres <film> [year]`: a film that is already in Plex is fetched again in a higher resolution (at most 4K).

The film moves in Radarr from its own quality profile to the matching 4K profile, and Radarr searches for it.
The old file stays until the new one is downloaded, so the film can be watched all the time. When the 4K file is in,
the channel is told. Several 4K profiles keep each kind's language rules (for example a Danish dub for children's
films): `highres.profiles` maps the film's current profile to its 4K profile, `*` for all others.

- `!highres <film> [year]` (or `!4k`): ask for a higher resolution. Anyone with a Plex user can ask.
- `!highres list`: films on their way to 4K.
"""
import json
import re
import time

from . import clients, store
from .mustsee import CHOICE_SECONDS, MAX_CHOICES, is_choice, label

COMMAND = re.compile(r"^!(?:highres|4k)\b", re.I)
CHECK_SECONDS = 1800
KV = "highres_pending"   # radarr movie id -> {title, by, from, ts}

TEXT = {
    "en": {
        "usage": "`!highres <film> [year]` fetches a film from Plex again in 4K. `!highres list` shows what is on its way.",
        "unknown_user": "I can't match your Discord account to a Plex user. Ask the admin to add your Discord ID in Overseerr.",
        "nothing": "**{q}** isn't in Plex. Only films that are already in Plex can be fetched in 4K.",
        "choose": "Which one? Answer with the number:\n{options}",
        "not_radarr": "**{title}** isn't in Radarr, so I can't fetch it again.",
        "already_4k": "**{title}** is already in 4K.",
        "on_way": "**{title}** is already on its way in 4K.",
        "started": "⬆️ **{title}** is being fetched in 4K. The current version stays until the new one is in; I'll say so here.",
        "done": "🎞️ **{title}** is now in 4K on Plex.",
        "list_empty": "Nothing is on its way in 4K right now.",
        "list": "On its way in 4K:\n{lines}",
        "dry": "(dry run, nothing changed) ",
    },
    "da": {
        "usage": "`!highres <film> [år]` henter en film fra Plex igen i 4K. `!highres liste` viser, hvad der er på vej.",
        "unknown_user": "Jeg kan ikke koble din Discord til en Plex-bruger. Bed administratoren om at tilføje dit Discord-ID i Overseerr.",
        "nothing": "**{q}** ligger ikke i Plex. Kun film, der allerede er i Plex, kan hentes i 4K.",
        "choose": "Hvilken? Svar med nummeret:\n{options}",
        "not_radarr": "**{title}** er ikke i Radarr, så jeg kan ikke hente den igen.",
        "already_4k": "**{title}** er allerede i 4K.",
        "on_way": "**{title}** er allerede på vej i 4K.",
        "started": "⬆️ **{title}** hentes nu i 4K. Den nuværende udgave bliver liggende, til den nye er hentet; jeg siger til her.",
        "done": "🎞️ **{title}** ligger nu i 4K på Plex.",
        "list_empty": "Der er ingen film på vej i 4K lige nu.",
        "list": "På vej i 4K:\n{lines}",
        "dry": "(prøvetilstand, intet ændret) ",
    },
}
LIST_WORDS = {"list", "liste"}
HELP_WORDS = {"help", "hjælp", "hjaelp"}


class HighRes:
    def __init__(self, bot):
        self.bot = bot
        self._choices = {}   # Discord author -> (expires, options)
        self._last_check = 0

    def _t(self, cfg):
        return TEXT.get(cfg["discord_bot"].get("language"), TEXT["en"])

    def _radarr(self, cfg, method, path, body=None):
        return clients._request(method, cfg["radarr"]["url"].rstrip("/") + "/api/v3" + path,
                                {"X-Api-Key": cfg["radarr"]["api_key"]}, body, timeout=60)

    def has_choice(self, author):
        exp, _ = self._choices.get(author, (0, None))
        return time.time() < exp

    def handle(self, cfg, author, content):
        t = self._t(cfg)
        text = content.strip()
        if is_choice(text):
            exp, options = self._choices.pop(author, (0, []))
            if time.time() > exp or not 1 <= int(text) <= len(options):
                return None
            return self._do(cfg, author, options[int(text) - 1])
        rest = COMMAND.sub("", text).strip()
        first = rest.split()[0].lower() if rest else ""
        if not rest or first in HELP_WORDS:
            return t["usage"]
        if first in LIST_WORDS:
            pending = store.kv_get(KV, {})
            if not pending:
                return t["list_empty"]
            return t["list"].format(lines="\n".join(f"- {p['title']} ({p['by']})" for p in pending.values()))
        if not self.bot._discord_users(cfg).get(author):
            return t["unknown_user"]
        ms = self.bot.mustsee
        hits, exact = ms._match(ms.library(cfg), rest)
        if not hits:
            return t["nothing"].format(q=rest)
        if exact and len(hits) == 1:
            return self._do(cfg, author, hits[0])
        options = hits[:MAX_CHOICES]
        self._choices[author] = (time.time() + CHOICE_SECONDS, options)
        return t["choose"].format(options="\n".join(f"{i}. {label(o)}" for i, o in enumerate(options, 1)))

    def _target(self, cfg, profiles, current):
        wanted = cfg["highres"]["profiles"]
        name = wanted.get(current, wanted.get("*"))
        return next((p for p in profiles if p["name"] == name), None)

    def _do(self, cfg, author, movie):
        t = self._t(cfg)
        title = label(movie)
        found = self._radarr(cfg, "GET", f"/movie?tmdbId={movie['tmdb']}") if movie.get("tmdb") else []
        if not found:
            return t["not_radarr"].format(title=title)
        m = found[0]
        res = ((m.get("movieFile") or {}).get("quality") or {}).get("quality", {}).get("resolution") or 0
        if res >= 2160:
            return t["already_4k"].format(title=title)
        profiles = self._radarr(cfg, "GET", "/qualityprofile")
        current = next((p["name"] for p in profiles if p["id"] == m["qualityProfileId"]), "")
        if current in cfg["highres"]["profiles"].values():
            return t["on_way"].format(title=title)
        target = self._target(cfg, profiles, current)
        if not target:
            store.log(f"!highres: 4K profile for '{current}' not found in Radarr", "error")
            return self.bot_text_error(cfg)
        name = self.bot._discord_users(cfg).get(author, "?")
        if cfg["highres"].get("dry_run"):
            store.log(f"!highres (dry run): would move {title} from {current} to {target['name']} for {name}", "info")
            return t["dry"] + t["started"].format(title=title)
        full = self._radarr(cfg, "GET", f"/movie/{m['id']}")
        full["qualityProfileId"] = target["id"]
        self._radarr(cfg, "PUT", f"/movie/{m['id']}", full)
        self._radarr(cfg, "POST", "/command", {"name": "MoviesSearch", "movieIds": [m["id"]]})
        pending = store.kv_get(KV, {})
        pending[str(m["id"])] = {"title": title, "by": name, "from": current, "ts": time.time()}
        store.kv_set(KV, pending)
        store.log(f"!highres: {name} asked for {title} in 4K ({current} -> {target['name']}), search started", "action")
        return t["started"].format(title=title)

    def bot_text_error(self, cfg):
        from .discordbot import TEXT as BOT_TEXT
        return BOT_TEXT.get(cfg["discord_bot"].get("language"), BOT_TEXT["en"])["error"]

    def check(self, cfg):
        """Tell the channel when a requested film is in 4K. Runs every 30 minutes."""
        if time.time() - self._last_check < CHECK_SECONDS:
            return
        self._last_check = time.time()
        pending = store.kv_get(KV, {})
        if not pending:
            return
        t = self._t(cfg)
        changed = False
        for mid, p in list(pending.items()):
            try:
                m = self._radarr(cfg, "GET", f"/movie/{mid}")
            except clients.ApiError:
                pending.pop(mid); changed = True   # film deleted in Radarr
                continue
            res = ((m.get("movieFile") or {}).get("quality") or {}).get("quality", {}).get("resolution") or 0
            if res >= 2160:
                self.bot._call(cfg, "POST", f"/channels/{cfg['discord_bot']['channel_id']}/messages",
                               {"content": t["done"].format(title=p["title"]), "allowed_mentions": {"parse": []}})
                store.log(f"!highres: {p['title']} is in 4K", "action")
                pending.pop(mid); changed = True
        if changed:
            store.kv_set(KV, pending)
