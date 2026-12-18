"""A private film library: films asked for in a private Discord channel go to a Plex library only the owner sees.

The films are fetched by a separate Radarr (`privat.radarr_url`) that no other tool knows about, so the titles
never show up in Overseerr, in the public channel or in Tautulli's "new on Plex" message. The Plex library
(`privat.library`) is left out of the must-see and !highres lookups for the same reason.

Only Discord users in `privat.user_ids` are answered; anything else in the channel is ignored without a reply.

- `!film <title> [year]`: find the film and fetch it (answer with the number when there are several).
- `!film list`: films on their way.
- With `privat.prowlarr_url` set, `!film` shows only films a Prowlarr search can find (the same rules as the
  hand-picked grab below); `!film alle <title>` shows them all. The channel is told when a film is in Plex.
- `!scene <title, performer or studio> [year]`: the same for single scenes, when `privat.radarr_url` is a service
  with scene lookup (`/lookup/scene`). The same rules apply.
- `!scene` also lists, after the database's scenes, up to MAX_DIRECT releases the indexers have that none of those
  scenes match (all the words searched for in the name): the scene database answers only about ten scenes, so a
  studio or performer with many leaves most of them out. Picking one works like `!søg`.
- `!søg <words>` (or `!search`): search the indexers directly through Prowlarr and pick a release by number;
  Prowlarr sends it to the download client (map the indexer categories to a private client category in Prowlarr),
  and the host moves it into the private library. When `privat.done_file` names a new file, the channel is told.
- `!studie <name>` (or `!studio`, `!udgiver`): the newest releases from one publisher. The indexers are searched for
  the name with and without spaces, only releases whose name holds it are kept, newest first, one per title (the
  best quality of each), up to MAX_STUDIO. Picking one works like `!søg`.
- `privat.aliases`: more command words that do the same as `!film`.
- `privat.delete_after_minutes`: the bot deletes its own messages, and the messages it answers, this long after they
  were sent (0 = keep). Deleting other people's messages needs the bot's Manage Messages permission in the channel.
- `privat.radarr_url` may point at any service with Radarr's API.

Help when Radarr can't do it alone (0.1.25): some releases are named in ways Radarr can't match to the film (by
studio or date, for example), so it grabs nothing. Half an hour after a film is asked for, and then once a
day, a film that has nothing downloading gets an interactive search; the release whose title holds the film's whole
title (at least MIN_SIZE, the year preferred, then the largest) is grabbed with the film given by hand, and the
channel is told which one. A finished download that can't be imported on its own is imported by hand into that film.
When nothing is found, the film is deleted from Radarr and the channel is told.
"""
import json
import re
import time
import urllib.parse

from . import clients, store
from .mustsee import CHOICE_SECONDS, YEAR

SCENE_WORDS = ("scene", "scener", "scenes")
SEARCH_WORDS = ("søg", "sog", "search")
STUDIO_WORDS = ("studie", "studio", "udgiver", "publisher")
WORDS = ("film", "privat") + SCENE_WORDS + SEARCH_WORDS + STUDIO_WORDS
MAX_STUDIO = 10
MAX_RELEASES = 8
DONE_SEEN = "privat_done_seen"


def command(cfg):
    words = list(WORDS) + [re.escape(a) for a in cfg["privat"].get("aliases") or []]
    return re.compile(r"^!(" + "|".join(words) + r")\b", re.I)
CHECK_SECONDS = 600
FIRST_HELP_SECONDS = 1800   # give Radarr's own search this long first
HELP_SECONDS = 86400        # then one interactive search a day per film
MIN_SIZE = 10**9            # smaller releases are samples or extras, not the film
MAX_SIZE = 30 * 10**9
BAD_REJECTIONS = ("seeder", "blocklist", "maximum size", "minimum size", "larger", "smaller")
SEQUEL = re.compile(r"\d{1,2}|ii|iii|iv|v|vi|vii|viii|ix|x|part|del")
VIDEO = (".mkv", ".mp4", ".avi", ".m4v", ".wmv", ".mov", ".ts")
MAX_OPTIONS = 6
MAX_DIRECT = 8              # !scene: releases the scene database doesn't know, shown after its scenes
CHOICES = "privat_choices"   # author -> (expires, kind, options)
SENT = "privat_sent"   # [[message id, sent at], ...] for delete_after_minutes
KV = "privat_pending"   # "<kind>:<movie id>" (or the old plain id = film) -> {title, ts}

TEXT = {
    "en": {
        "usage": "`!film <title> [year]` fetches a film into the private library, `!scene <title, performer or studio>` a single scene, `!studie <name>` the newest from one publisher. `!film list` shows what is on its way.",
        "nothing": "I can't find **{q}**.",
        "not_available": "I found **{q}** in the database, but no release of it can be fetched right now. `!{cmd} all {q}` shows them anyway.",
        "choose": "Which one? Answer with the number (several: 1 2 3):\n{options}",
        "have": "**{title}** is already in the private library.",
        "on_way": "**{title}** is already on its way.",
        "started": "⬇️ **{title}** is on its way. I'll say so here when it is in Plex.",
        "done": "🎞️ **{title}** is now in the private library on Plex.",
        "list_empty": "Nothing is on its way right now.",
        "search_choose": "Found at the indexers. Answer with the number (several: 1 2 3):\n{options}",
        "search_none": "The indexers have nothing that fits **{q}**.",
        "grabbed": "⬇️ **{title}** is sent to download. I'll say so here when it is in Plex.",
        "direct_done": "🎞️ **{title}** is now in the private library on Plex.",
        "list": "On its way:\n{lines}",
        "dry": "(dry run, nothing changed) ",
        "error": "Something went wrong. Try again later.",
        "expired": "I have no open question to that number. Write the command again.",
        "found_alt": "🔎 The download program couldn't recognise a release of **{title}** by itself, so I picked the best match: `{release}`. It is on its way.",
        "removed": "❌ **{title}** can't be fetched after all: no indexer has it. I have removed it again. Try `!film` again later.",
        "direct_head": "Straight from the indexers:",
        "studio_choose": "Newest from **{name}**. Answer with the number (several: 1 2 3):\n{options}",
    },
    "da": {
        "usage": "`!film <titel> [år]` henter en film til det private bibliotek, `!scene <titel, skuespiller eller studie>` en enkelt scene, `!studie <navn>` det nyeste fra én udgiver. `!film liste` viser, hvad der er på vej.",
        "nothing": "Jeg kan ikke finde **{q}**.",
        "not_available": "Jeg fandt **{q}** i databasen, men ingen udgivelse af den kan hentes lige nu. `!{cmd} alle {q}` viser dem alligevel.",
        "choose": "Hvilken? Svar med nummeret (flere: 1 2 3):\n{options}",
        "have": "**{title}** ligger allerede i det private bibliotek.",
        "on_way": "**{title}** er allerede på vej.",
        "started": "⬇️ **{title}** er på vej. Jeg siger til her, når den ligger i Plex.",
        "done": "🎞️ **{title}** ligger nu i det private bibliotek på Plex.",
        "list_empty": "Der er ingen film på vej lige nu.",
        "search_choose": "Fundet hos kilderne. Svar med nummeret (flere: 1 2 3):\n{options}",
        "search_none": "Kilderne har intet, der passer til **{q}**.",
        "grabbed": "⬇️ **{title}** er sendt til download. Jeg siger til her, når den ligger i Plex.",
        "direct_done": "🎞️ **{title}** ligger nu i det private bibliotek på Plex.",
        "list": "På vej:\n{lines}",
        "dry": "(prøvetilstand, intet ændret) ",
        "error": "Noget gik galt. Prøv igen senere.",
        "expired": "Jeg har ikke noget åbent spørgsmål til det nummer. Skriv kommandoen igen.",
        "found_alt": "🔎 Downloadprogrammet kunne ikke selv genkende en udgivelse af **{title}**, så jeg har valgt den, der passer bedst: `{release}`. Den er på vej.",
        "removed": "❌ **{title}** kan alligevel ikke hentes: ingen af kilderne har den. Jeg har fjernet den igen. Prøv `!film` igen senere.",
        "direct_head": "Direkte fra kilderne:",
        "studio_choose": "Nyeste fra **{name}**. Svar med nummeret (flere: 1 2 3):\n{options}",
    },
}
LIST_WORDS = {"list", "liste"}
ALL_WORDS = {"all", "alle"}
HELP_WORDS = {"help", "hjælp", "hjaelp"}


def _numbers(text):
    """The numbers in an answer to "which one?": "2", "1 2 3", "1,2,3" or "1-3" (in order, each once).
    None when the text is anything else, so ordinary messages are not taken for an answer."""
    text = text.strip()
    if not text.isascii() or not re.fullmatch(r"\d+(?:\s*-\s*\d+)?(?:[\s,]+\d+(?:\s*-\s*\d+)?)*", text):
        return None
    out = []
    for a, b in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", text):
        lo, hi = int(a), int(b or a)
        for n in range(lo, min(hi, lo + MAX_STUDIO) + 1) if lo <= hi else []:
            if n not in out:
                out.append(n)
    return out or None


def _label(m):
    if m.get("itemType") == "scene":
        bits = [b for b in (m.get("studioTitle"), str(m.get("releaseDate") or "")[:10]) if b]
        return f"{m['title']} ({', '.join(bits)})" if bits else m["title"]
    return f"{m['title']} ({m['year']})" if m.get("year") else m["title"]


def _norm(s):
    return re.sub(r"[^0-9a-zæøå]+", "", (s or "").lower())


def _words(s):
    return " " + re.sub(r"[^0-9a-zæøå]+", " ", (s or "").lower()).strip() + " "


def pick_release(movie, releases):
    """The release that is most surely this film, or None. Radarr's own approved ones first."""
    approved = [r for r in releases if not r.get("rejections") and not r.get("rejected")]
    if approved:
        return approved[0]
    year = str(movie.get("year") or "")
    found = [r for r in releases if matches(movie, r)]
    found.sort(key=lambda r: (bool(year) and year in r["title"], r.get("size") or 0), reverse=True)
    return found[0] if found else None


# "English title / Русское название 2 (Studio) [...]": the translation after " / " is dropped, or its
# numbers would look like a sequel or a stray word
TRANSLATION = re.compile(r"\s/\s*[\u0400-\u04ff][^(\[]*")


SCENE_MIN_SIZE = 50 * 10**6
# where the quality part of a release name starts; what comes before it names the title (one per title in !studie)
STUDIO_QUALITY = re.compile(r"[ ._\-\[(](?:2160p|1080p|720p|540p|480p|360p|4k|uhd|xvid|divx|web|webrip|web-dl|mp4|hevc|x264|x265|h264|h265)\b", re.I)


def matches_scene(scene, r):
    """Is this release most likely this scene? Its whole title, and the studio or the year, must be in the name:
    scene titles alone are often common words."""
    got = _words(TRANSLATION.sub(" ", r.get("title") or ""))
    want = _words(scene.get("title"))
    if want.strip() == "" or want not in got:
        return False
    studio = _norm(scene.get("studioTitle"))
    year = str(scene.get("year") or str(scene.get("releaseDate") or "")[:4])
    if not ((studio and studio in _norm(r.get("title"))) or (year and year in got)):
        return False
    if not SCENE_MIN_SIZE <= (r.get("size") or 0) <= MAX_SIZE:
        return False
    if r.get("protocol") == "torrent" and not (r.get("seeders") or 0):
        return False
    return not any(b in str(x).lower() for x in r.get("rejections") or [] for b in BAD_REJECTIONS)


def matches(movie, r):
    """Is this release most likely the whole film (not a scene, a sequel or another film with a shared word)?"""
    if movie.get("itemType") == "scene":
        return matches_scene(movie, r)
    want = _words(movie.get("title"))
    year = str(movie.get("year") or "")
    got = _words(TRANSLATION.sub(" ", r.get("title") or ""))
    if want.strip() == "" or want not in got:
        return False
    after = got.split(want, 1)[1].split()
    if after and SEQUEL.fullmatch(after[0]) and after[0] != want.split()[-1]:   # "Pirates 2" is not "Pirates"
        return False
    if len(want.split()) < 2 and year not in got:   # one word alone is too loose
        return False
    if re.search(r"scene ?\d", got):   # "scene1", "Scene #4": one scene of the film
        return False
    if not MIN_SIZE <= (r.get("size") or 0) <= MAX_SIZE:
        return False
    if r.get("protocol") == "torrent" and not (r.get("seeders") or 0):
        return False
    return not any(b in str(x).lower() for x in r.get("rejections") or [] for b in BAD_REJECTIONS)


class Privat:
    def __init__(self, bot):
        self.bot = bot
        self._last_check = 0

    def _t(self, cfg):
        return TEXT.get(cfg["discord_bot"].get("language"), TEXT["en"])

    @staticmethod
    def _settings(cfg, kind):
        return cfg["privat"]   # one service; "kind" stays in the stored keys for old entries

    def _radarr(self, cfg, method, path, body=None, kind="film", timeout=60):
        p = self._settings(cfg, kind)
        return clients._request(method, p["radarr_url"].rstrip("/") + "/api/v3" + path,
                                {"X-Api-Key": p["api_key"]}, body, timeout=timeout)

    def _prowlarr_search(self, cfg, kind, query):
        """Every release Prowlarr's indexers have for the query, or None when Prowlarr can't be asked.

        Indexers whose categories all lie in `prowlarr_categories` (or are their own, >= 100000) are searched
        without a category filter, since some of them answer nothing to one; the others with the filter.
        Only releases in those categories are returned, so Prowlarr's category mapping sends them where they belong."""
        p = self._settings(cfg, kind)
        base, key = p["prowlarr_url"].rstrip("/"), {"X-Api-Key": p.get("prowlarr_api_key", "")}
        wanted = [int(c) for c in p.get("prowlarr_categories") or []]
        in_wanted = (lambda c: any(w <= c < w + 1000 if w % 1000 == 0 else c == w for w in wanted)) if wanted \
            else (lambda c: True)
        q = "&query=" + urllib.parse.quote(query)
        try:
            urls = [base + "/api/v1/search?type=search&limit=300" + "".join(f"&categories={c}" for c in wanted) + q]
            if wanted:
                own = [i["id"] for i in clients._request("GET", base + "/api/v1/indexer", key, timeout=30) or []
                       if i.get("enable") and (cats := [c["id"] for c in (i.get("capabilities") or {}).get("categories", [])])
                       and all(in_wanted(c) or c >= 100000 for c in cats)]
                if own:
                    urls.append(base + "/api/v1/search?type=search&limit=300" + "".join(f"&indexerIds={i}" for i in own) + q)
            seen, out = set(), []
            for u in urls:
                for r in clients._request("GET", u, key, timeout=120) or []:
                    if r.get("guid") in seen or not any(in_wanted(c["id"]) for c in r.get("categories") or []):
                        continue
                    seen.add(r.get("guid"))
                    out.append(r)
            return out
        except Exception as e:
            store.log(f"Private film: Prowlarr search failed: {type(e).__name__}", "error")
            return None

    def _send(self, cfg, text, reply_to=None):
        body = {"content": text, "allowed_mentions": {"parse": []}}
        if reply_to:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
        sent = self.bot._call(cfg, "POST", f"/channels/{cfg['privat']['channel_id']}/messages", body)
        if cfg["privat"].get("delete_after_minutes") and isinstance(sent, dict) and sent.get("id"):
            store.kv_set(SENT, store.kv_get(SENT, []) + [[sent["id"], time.time()]])

    def clean(self, cfg):
        """Delete the bot's own messages that are older than delete_after_minutes. Kept in the store, so a
        restart deletes them too; a message someone already deleted is simply forgotten."""
        minutes = cfg["privat"].get("delete_after_minutes") or 0
        sent = store.kv_get(SENT, [])
        if not minutes or not sent:
            return
        keep = []
        for mid, ts in sent:
            if time.time() - ts < minutes * 60:
                keep.append([mid, ts])
                continue
            try:
                self.bot._call(cfg, "DELETE", f"/channels/{cfg['privat']['channel_id']}/messages/{mid}")
            except clients.ApiError as e:
                if "HTTP 404" not in str(e):   # gone already: forget it; anything else: try again next round
                    keep.append([mid, ts])
                    store.log(f"Private film: could not delete a message: {e}", "warning")
        if len(keep) != len(sent):
            store.kv_set(SENT, keep)

    # ---------- the command ----------
    def handle(self, cfg, author, content):
        t = self._t(cfg)
        text = content.strip()
        picks = _numbers(text)
        if picks:
            # kept in the store, so a restart between the question and the answer loses nothing (2026-11-24)
            choices = store.kv_get(CHOICES, {})
            exp, kind, options = choices.pop(author, (0, "film", []))
            store.kv_set(CHOICES, choices)
            if time.time() > exp:
                return t["expired"]
            picks = [n for n in picks if 1 <= n <= len(options)]
            if not picks:
                return None
            answers = []
            for n in picks:   # "1 2 3", "1,2,3" or "1-3": several from the same list (0.1.34)
                o = options[n - 1]
                answers.append(self._grab(cfg, o) if kind == "release" or o.get("release") else self._add(cfg, o, kind))
            return "\n".join(a for a in answers if a)
        cmd = command(cfg)
        cm = cmd.match(text)
        if not cm:
            return None
        kind = "film"
        scene = cm.group(1).lower() in SCENE_WORDS
        rest = cmd.sub("", text).strip()
        first = rest.split()[0].lower() if rest else ""
        show_all = first in ALL_WORDS
        if show_all:
            rest = rest.split(None, 1)[1] if len(rest.split()) > 1 else ""
            first = rest.split()[0].lower() if rest else ""
        if not rest or first in HELP_WORDS:
            return t["usage"]
        if cm.group(1).lower() in SEARCH_WORDS:
            return self._search(cfg, t, author, rest)
        if cm.group(1).lower() in STUDIO_WORDS:
            return self._studio(cfg, t, author, rest)
        if first in LIST_WORDS:
            pending = store.kv_get(KV, {})
            if not pending:
                return t["list_empty"]
            return t["list"].format(lines="\n".join(f"- {p['title']}" for p in pending.values()))
        m = YEAR.match(rest)
        query, year = (m.group(1), int(m.group(2))) if m else (rest, None)
        if scene:
            found = [x.get("movie") or x for x in
                     self._radarr(cfg, "GET", "/lookup/scene?term=" + urllib.parse.quote(query), kind=kind) or []]
            found = [f for f in found if f.get("title")]
        else:
            found = self._radarr(cfg, "GET", "/movie/lookup?term=" + urllib.parse.quote(query), kind=kind) or []
        if year:
            found = [f for f in found if f.get("year") == year] or found
        direct = []
        if not show_all and self._settings(cfg, kind).get("prowlarr_url"):
            releases = self._prowlarr_search(cfg, kind, query)
            if releases is not None:   # None = Prowlarr didn't answer: show everything rather than nothing
                found = [f for f in found if f.get("id") or f.get("hasFile")
                         or any(matches(f, r) for r in releases)]
                if scene:
                    # the scene database answers only ~10 scenes, so a studio or performer with many scenes
                    # leaves most of them out: show the releases the indexers have that none of those match too
                    direct = [o for o in self._release_options(query, releases, strict=True)
                              if not any(matches_scene(f, o) for f in found)][:MAX_DIRECT]
                if not found and not direct:
                    return t["not_available"].format(q=rest, cmd=cm.group(1).lower())
        if not found and not direct:
            return t["nothing"].format(q=rest)
        exact = [f for f in found if _norm(f["title"]) == _norm(query) and (not year or f.get("year") == year)]
        if len(exact) == 1 and (year or len(found) == 1) and not direct:
            return self._add(cfg, exact[0], kind)
        options = found[:MAX_OPTIONS] + direct
        choices = store.kv_get(CHOICES, {})
        choices[author] = (time.time() + CHOICE_SECONDS, kind, options)
        store.kv_set(CHOICES, choices)
        lines = [f"{i}. {self._release_line(o) if o.get('release') else _label(o)}" for i, o in enumerate(options, 1)]
        if direct and found:
            lines.insert(len(found[:MAX_OPTIONS]), t["direct_head"])
        elif direct:
            lines.insert(0, t["direct_head"])
        return t["choose"].format(options="\n".join(lines))

    @staticmethod
    def _release_options(query, releases, strict=False):
        """Releases that can be picked directly, best first: of a sensible size, with seeders, and holding the
        words searched for (all of them; when none do and not `strict`, at least 60 %). Some indexers answer an
        unknown search with their newest releases, which this keeps out."""
        ok = [r for r in releases or [] if SCENE_MIN_SIZE <= (r.get("size") or 0) <= MAX_SIZE
              and (r.get("protocol") != "torrent" or (r.get("seeders") or 0) > 0)]
        words = [w for w in _words(query).split() if len(w) > 1] or _words(query).split()

        def score(r):
            got = _words(TRANSLATION.sub(" ", r.get("title") or "")).split()
            return sum(w in got for w in words) / len(words) if words else 0
        best = [r for r in ok if score(r) == 1] or ([] if strict else [r for r in ok if score(r) >= 0.6])
        best.sort(key=lambda r: (score(r), (r.get("seeders") if r.get("protocol") == "torrent" else 25) or 0),
                  reverse=True)
        return [{"release": True, "guid": r["guid"], "indexerId": r["indexerId"], "title": r["title"],
                 "size": r.get("size") or 0, "seeders": r.get("seeders"), "indexer": r.get("indexer"),
                 "protocol": r.get("protocol")} for r in best]

    @staticmethod
    def _release_line(o):
        seed = f", {o['seeders']} seedere" if o["protocol"] == "torrent" else ", usenet"
        return f"**{o['indexer']}** · {o['title'][:100]} – {o['size'] / 1e9:.1f} GB{seed}"

    def _search(self, cfg, t, author, query):
        options = self._release_options(query, self._prowlarr_search(cfg, "film", query))[:MAX_RELEASES]
        if not options:
            return t["search_none"].format(q=query)
        choices = store.kv_get(CHOICES, {})
        choices[author] = (time.time() + CHOICE_SECONDS, "release", options)
        store.kv_set(CHOICES, choices)
        return t["search_choose"].format(
            options="\n".join(f"{i}. {self._release_line(o)}" for i, o in enumerate(options, 1)))

    def _studio(self, cfg, t, author, name):
        """The newest releases from one publisher (see the module text)."""
        key = _norm(name)
        if len(key) < 3:
            return t["usage"]
        releases, seen = [], set()
        for q in dict.fromkeys([name, name.replace(" ", "")]):
            for r in self._prowlarr_search(cfg, "film", q) or []:
                if r.get("guid") not in seen:
                    seen.add(r.get("guid"))
                    releases.append(r)
        ok = [r for r in releases if key in _norm(r.get("title"))
              and SCENE_MIN_SIZE <= (r.get("size") or 0) <= MAX_SIZE
              and (r.get("protocol") != "torrent" or (r.get("seeders") or 0) > 0)]

        def quality(r):
            title = (r.get("title") or "").lower()
            res = next((v for k, v in (("1080p", 3), ("2160p", 2), ("720p", 1)) if k in title), 0)
            return res, (r.get("seeders") if r.get("protocol") == "torrent" else 25) or 0
        best = {}
        for r in ok:
            k = _norm(STUDIO_QUALITY.split(r.get("title") or "", 1)[0]) or _norm(r.get("title"))
            if k not in best or quality(r) > quality(best[k]):
                best[k] = r
        newest = sorted(best.values(), key=lambda r: r.get("publishDate") or "", reverse=True)[:MAX_STUDIO]
        if not newest:
            return t["search_none"].format(q=name)
        options = [{"release": True, "guid": r["guid"], "indexerId": r["indexerId"], "title": r["title"],
                    "size": r.get("size") or 0, "seeders": r.get("seeders"), "indexer": r.get("indexer"),
                    "protocol": r.get("protocol"), "date": (r.get("publishDate") or "")[:10]} for r in newest]
        choices = store.kv_get(CHOICES, {})
        choices[author] = (time.time() + CHOICE_SECONDS, "release", options)
        store.kv_set(CHOICES, choices)
        return t["studio_choose"].format(name=name, options="\n".join(
            f"{i}. {self._release_line(o)}" + (f" ({o['date']})" if o.get("date") else "")
            for i, o in enumerate(options, 1)))

    def _grab(self, cfg, release):
        t, p = self._t(cfg), cfg["privat"]
        if p.get("dry_run"):
            store.log("Private film (dry run): would send a release to download", "info")
            return t["dry"] + t["grabbed"].format(title=release["title"][:100])
        clients._request("POST", p["prowlarr_url"].rstrip("/") + "/api/v1/search",
                         {"X-Api-Key": p.get("prowlarr_api_key", "")},
                         {"guid": release["guid"], "indexerId": release["indexerId"]}, timeout=120)
        store.log("Private film: a release was picked from a search and sent to download", "action")
        return t["grabbed"].format(title=release["title"][:100])

    def _announce_done(self, cfg):
        """Tell the channel about what the host has moved into the private library (privat.done_file)."""
        path = cfg["privat"].get("done_file")
        if not path:
            return
        try:
            with open(path) as f:
                done = json.load(f)
        except (OSError, ValueError):
            return
        seen = store.kv_get(DONE_SEEN, 0)
        new = [d for d in done if d.get("tid", 0) > seen]
        for d in new:
            self._send(cfg, self._t(cfg)["direct_done"].format(title=d.get("navn", "?")[:100]))
        if new:
            store.kv_set(DONE_SEEN, max(d["tid"] for d in new))

    def _add(self, cfg, movie, kind="film"):
        t, p = self._t(cfg), self._settings(cfg, kind)
        title = _label(movie)
        if movie.get("id"):   # already in the private Radarr
            have = self._radarr(cfg, "GET", f"/movie/{movie['id']}", kind=kind)
            return (t["have"] if have.get("hasFile") else t["on_way"]).format(title=title)
        if cfg["privat"].get("dry_run"):
            store.log(f"Private film (dry run): would fetch {title}", "info")
            return t["dry"] + t["started"].format(title=title)
        profiles = self._radarr(cfg, "GET", "/qualityprofile", kind=kind)
        profile = next((x["id"] for x in profiles if x["name"] == p["quality_profile"]), profiles[0]["id"])
        body = dict(movie, qualityProfileId=profile, rootFolderPath=p["root_folder"], monitored=True,
                    minimumAvailability="released", addOptions={"searchForMovie": True})
        added = self._radarr(cfg, "POST", "/movie", body, kind=kind)
        pending = store.kv_get(KV, {})
        pending[f"{kind}:{added['id']}"] = {"title": title, "ts": time.time()}
        store.kv_set(KV, pending)
        store.log("Private film asked for, search started", "action")   # no title: the log is seen in the web UI
        return t["started"].format(title=title)

    # ---------- the channel ----------
    def poll(self, cfg):
        p = cfg["privat"]
        channel = p["channel_id"]
        key = f"discord_bot_last_{channel}"
        last = store.kv_get(key)
        if last is None:  # first run: never act on old messages
            newest = self.bot._call(cfg, "GET", f"/channels/{channel}/messages?limit=1") or []
            store.kv_set(key, newest[0]["id"] if newest else "0")
            store.log("Discord bot: listening in the private film channel", "info")
            return
        messages = self.bot._call(cfg, "GET", f"/channels/{channel}/messages?after={last}&limit=50") or []
        allowed = {str(u) for u in p.get("user_ids", [])}
        for m in sorted(messages, key=lambda x: int(x["id"])):
            author = m.get("author") or {}
            if not author.get("bot") and str(author.get("id")) in allowed:
                if p.get("delete_after_minutes"):
                    store.kv_set(SENT, store.kv_get(SENT, []) + [[m["id"], time.time()]])
                try:
                    text = self.handle(cfg, str(author["id"]), m.get("content") or "")
                except Exception as e:  # one odd message must never block the channel
                    store.log(f"Private film command failed: {type(e).__name__}", "error")
                    text = self._t(cfg)["error"]
                if text:
                    try:
                        self._send(cfg, text, m["id"])
                    except clients.ApiError as e:
                        store.log(f"Discord reply failed: {e}", "error")
            store.kv_set(key, m["id"])

    def check(self, cfg):
        """Tell the private channel when a film is in, and help the ones that are stuck. Every 10 minutes."""
        if time.time() - self._last_check < CHECK_SECONDS:
            return
        self._last_check = time.time()
        self._announce_done(cfg)
        pending = store.kv_get(KV, {})
        if not pending:
            return
        t = self._t(cfg)
        changed = False
        queues = {}
        searched = False   # at most one interactive search per round: it can take minutes
        for pid, info in list(pending.items()):
            kind, _, mid = pid.rpartition(":")
            kind = kind or "film"
            try:
                m = self._radarr(cfg, "GET", f"/movie/{mid}", kind=kind)
            except clients.ApiError:
                pending.pop(pid); changed = True   # removed from Radarr
                continue
            if m.get("hasFile"):
                self._send(cfg, t["done"].format(title=info["title"]))
                pending.pop(pid); changed = True
                continue
            try:
                if kind not in queues:
                    q = self._radarr(cfg, "GET", "/queue?pageSize=200&includeUnknownMovieItems=true", kind=kind) or {}
                    queues[kind] = q.get("records", []) if isinstance(q, dict) else q
                mine = [r for r in queues[kind] if str(r.get("movieId")) == str(mid)]
                if mine:
                    changed |= self._import_stuck(cfg, kind, int(mid), mine, info)
                elif not searched and self._help_due(info):
                    searched = True
                    if self._search_by_hand(cfg, t, kind, m, info) == "removed":
                        pending.pop(pid)
                    changed = True
            except Exception as e:   # one film must never stop the others
                store.log(f"Private film: help failed: {type(e).__name__}", "error")
        if changed:
            store.kv_set(KV, pending)

    @staticmethod
    def _help_due(info):
        now = time.time()
        if now - info.get("ts", 0) < FIRST_HELP_SECONDS:
            return False
        return now - info.get("tried", 0) >= HELP_SECONDS

    def _search_by_hand(self, cfg, t, kind, movie, info):
        info["tried"] = time.time()
        releases = self._radarr(cfg, "GET", f"/release?movieId={movie['id']}", kind=kind, timeout=300) or []
        best = pick_release(movie, releases)
        if not best:
            if cfg["privat"].get("dry_run"):
                store.log("Private film (dry run): would remove a film that can't be fetched", "info")
                return True
            self._radarr(cfg, "DELETE", f"/movie/{movie['id']}?deleteFiles=false&addImportExclusion=false", kind=kind)
            self._send(cfg, t["removed"].format(title=info["title"]))
            store.log("Private film: nothing to fetch, removed again", "action")
            return "removed"
        self._radarr(cfg, "POST", "/release",
                     {"guid": best["guid"], "indexerId": best["indexerId"], "movieId": movie["id"]}, kind=kind)
        self._send(cfg, t["found_alt"].format(title=info["title"], release=best["title"][:150]))
        store.log("Private film: a release was picked by hand and sent to download", "action")
        return True

    def _import_stuck(self, cfg, kind, mid, records, info):
        """A finished download that Radarr can't import alone: import its largest video file into the film."""
        changed = False
        for r in records:
            did = r.get("downloadId")
            if not did or r.get("trackedDownloadState") not in ("importBlocked", "importPending", "importFailed"):
                continue
            if r.get("status") != "completed" or did in info.get("imported", []):
                continue
            items = self._radarr(cfg, "GET", f"/manualimport?downloadId={did}&movieId={mid}&filterExistingFiles=false",
                                 kind=kind) or []
            videos = [i for i in items if str(i.get("path", "")).lower().endswith(VIDEO)]
            if not videos:
                continue
            v = max(videos, key=lambda i: i.get("size") or 0)
            self._radarr(cfg, "POST", "/command", {"name": "ManualImport", "importMode": "auto", "files": [{
                "path": v["path"], "movieId": mid, "quality": v.get("quality"), "languages": v.get("languages") or [],
                "downloadId": did, "releaseGroup": v.get("releaseGroup") or ""}]}, kind=kind)
            info.setdefault("imported", []).append(did)
            store.log("Private film: a stuck download was imported by hand", "action")
            changed = True
        return changed
