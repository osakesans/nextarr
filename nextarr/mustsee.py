"""Must-see collection: the Discord server owner curates a Plex collection with `!mustsee`.

- `!mustsee <film> [year]` puts a film in the collection. A film that isn't downloaded yet is added to Radarr
  with a tag and goes into the collection by itself when the file is in Plex.
- `!mustsee remove <film>` takes it out of the collection again. The film stays in Plex.
- `!mustsee list [missing] [user]` shows the collection with the reader's own watched marks.

The Plex collection is the list itself, so a deleted film can never leave a stale entry behind.
Every viewer sees the collection on their Plex home screen (it is promoted to home and shared home).
Watched marks come from Plex with each user's own server token, so they include films marked as watched by hand.
"""
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import clients, store
from .engine import _norm

LIBRARY_SECONDS = 300      # Plex movie list cache
USERS_SECONDS = 3600       # plex.tv user tokens cache
CHOICE_SECONDS = 600       # how long "answer with the number" is valid
SYNC_SECONDS = 1800        # pick up downloaded films, notice deleted ones
MAX_CHOICES = 8
MESSAGE_LIMIT = 1900       # Discord allows 2000 characters
YEAR = re.compile(r"^(.+?)\s*\(?((?:19|20)\d\d)\)?$")

WORDS = {"remove": {"remove", "fjern", "slet"}, "list": {"list", "liste"}, "missing": {"missing", "mangler"},
         "help": {"help", "hjælp", "hjaelp"}}

TEXT = {
    "en": {
        "usage": "`!mustsee <film> [year]` adds a film, `!mustsee remove <film>` takes it out, "
                 "`!mustsee list` shows the list and `!mustsee list missing` what you haven't seen.",
        "owner_only": "Only the server owner picks the must sees. `!mustsee list` shows the list.",
        "nothing": "I can't find **{q}**, neither in Plex nor in Radarr.",
        "choose": "Which one? Answer with the number:\n{options}",
        "added": "✅ **{title}** is now a must see.",
        "already": "**{title}** is already a must see.",
        "queued": "⏳ **{title}** isn't in Plex yet. It is being downloaded and becomes a must see when it is ready.",
        "queued_already": "**{title}** is already on its way and becomes a must see when it is ready.",
        "removed": "**{title}** is no longer a must see. The film is still in Plex.",
        "not_member": "**{q}** isn't on the must see list.",
        "empty": "The must see list is empty.",
        "list_head": "**Must see for {name}**: {n} films, {seen} seen",
        "list_head_plain": "**Must see**: {n} films",
        "list_missing_head": "**Must see {name} hasn't seen**: {n} of {total}",
        "all_seen": "{name} has seen every must see 🎉",
        "on_way": "On its way: {titles}",
        "unknown_user": "I don't know the Plex user **{q}**.",
        "announce": "🎬 New must see: **{title}**",
        "deleted": "⚠️ **{title}** was deleted from Plex but was a must see. Write `!mustsee {title}` to download it again.",
        "dry": "(dry run, nothing was changed) ",
    },
    "da": {
        "usage": "`!mustsee <film> [år]` tilføjer en film, `!mustsee fjern <film>` tager den ud, "
                 "`!mustsee liste` viser listen og `!mustsee liste mangler` det, du ikke har set.",
        "owner_only": "Det er kun serverens ejer, der vælger must sees. `!mustsee liste` viser listen.",
        "nothing": "Jeg kan ikke finde **{q}**, hverken i Plex eller i Radarr.",
        "choose": "Hvilken? Svar med nummeret:\n{options}",
        "added": "✅ **{title}** er nu en must see.",
        "already": "**{title}** er allerede en must see.",
        "queued": "⏳ **{title}** er ikke i Plex endnu. Den hentes og bliver en must see, når den er klar.",
        "queued_already": "**{title}** er allerede på vej og bliver en must see, når den er klar.",
        "removed": "**{title}** er ikke længere en must see. Filmen ligger stadig i Plex.",
        "not_member": "**{q}** står ikke på must see-listen.",
        "empty": "Must see-listen er tom.",
        "list_head": "**Must see for {name}**: {n} film, {seen} set",
        "list_head_plain": "**Must see**: {n} film",
        "list_missing_head": "**Must see {name} ikke har set**: {n} af {total}",
        "all_seen": "{name} har set alle must sees 🎉",
        "on_way": "På vej: {titles}",
        "unknown_user": "Jeg kender ikke Plex-brugeren **{q}**.",
        "announce": "🎬 Ny must see: **{title}**",
        "deleted": "⚠️ **{title}** er slettet fra Plex, men var en must see. Skriv `!mustsee {title}` for at hente den igen.",
        "dry": "(prøvetilstand, intet er ændret) ",
    },
}


ARTICLE = re.compile(r"^(the|a|an|den|det|de|en|et)\s+", re.I)


def names(*titles):
    """Normalised forms of the titles, with and without a leading article ("The Godfather" ~ "godfather")."""
    return {_norm(f) for t in titles if t for f in (t, ARTICLE.sub("", t))} - {""}


def is_choice(text):
    """A plain number answering "which one?". Only ASCII digits: "²".isdigit() is True, but int("²") fails."""
    text = text.strip()
    return text.isascii() and text.isdecimal()


def label(m):
    return f"{m['title']} ({m['year']})" if m.get("year") else m["title"]


def _xml(url, token):
    req = urllib.request.Request(url, headers={"X-Plex-Token": token, "X-Plex-Client-Identifier": "nextarr",
                                               "User-Agent": clients.UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return ET.fromstring(r.read())
    except Exception as e:
        raise clients.ApiError(f"GET {url.split('?')[0]} -> {e}") from None


class MustSee:
    def __init__(self, bot):
        self.bot = bot
        self._library = (0, [])
        self._colls = (0, {})
        self._users = (0, {})
        self._owner_id = None
        self._choices = {}          # Discord author -> (expires, action, options)
        self._last_sync = 0

    # ---------- small helpers ----------
    def _t(self, cfg):
        return TEXT.get(cfg["discord_bot"].get("language"), TEXT["en"])

    def _dry(self, cfg):
        return cfg["mustsee"].get("dry_run", True)

    def _plex(self, cfg, token=None):
        return clients.Plex(cfg["plex"]["url"], token or cfg["plex"]["token"], cfg["plex"].get("verify_ssl", True))

    def _radarr(self, cfg, method, path, body=None):
        return clients._request(method, cfg["radarr"]["url"].rstrip("/") + "/api/v3" + path,
                                {"X-Api-Key": cfg["radarr"]["api_key"]}, body)

    def _write(self, cfg, what, fn):
        """Every change goes through here, so dry run can never change anything."""
        if self._dry(cfg):
            store.log(f"Must see (dry run): would {what}", "info")
            return None
        store.log(f"Must see: {what}", "action")
        return fn()

    def owner_id(self, cfg):
        if self._owner_id is None:
            ch = self.bot._call(cfg, "GET", f"/channels/{cfg['discord_bot']['channel_id']}")
            self._owner_id = str(self.bot._call(cfg, "GET", f"/guilds/{ch['guild_id']}")["owner_id"])
        return self._owner_id

    # ---------- Plex ----------
    def library(self, cfg, fresh=False):
        """Every movie in every movie library: title, year, section, rating key, TMDB id, normalised names."""
        ts, movies = self._library
        if fresh or time.time() - ts > LIBRARY_SECONDS:
            plex, movies = self._plex(cfg), []
            for sec in plex.get("/library/sections").get("Directory", []):
                private = cfg["privat"].get("library") or []
                private = [private] if isinstance(private, str) else private
                if sec.get("type") != "movie" or (cfg["privat"].get("enabled") and sec.get("title") in private):
                    continue   # the private library is never matched from the public channel
                for m in plex.get(f"/library/sections/{sec['key']}/all?type=1&includeGuids=1").get("Metadata", []):
                    tmdb = next((g["id"][7:] for g in m.get("Guid", []) if g.get("id", "").startswith("tmdb://")), None)
                    movies.append({"rk": m["ratingKey"], "sec": sec["key"], "title": m["title"], "year": m.get("year"),
                                   "tmdb": int(tmdb) if tmdb and tmdb.isdigit() else None,
                                   "names": names(m["title"], m.get("originalTitle"))})
            self._library = (time.time(), movies)
        return movies

    def _collections(self, cfg):
        """section key -> rating key of the must-see collection, for the sections that have one."""
        ts, out = self._colls
        if time.time() - ts > LIBRARY_SECONDS:
            plex, name, out = self._plex(cfg), cfg["mustsee"]["collection"], {}
            for sec in {m["sec"] for m in self.library(cfg)}:
                q = urllib.parse.quote(name)
                for c in plex.get(f"/library/sections/{sec}/collections?title={q}").get("Metadata", []):
                    if c["title"] == name:
                        out[sec] = c["ratingKey"]
            self._colls = (time.time(), out)
        return out

    def members(self, cfg, token=None):
        """The films in the collection as {rating key: viewCount}, seen with the given user's token."""
        plex, out = self._plex(cfg, token), {}
        for ck in self._collections(cfg).values():
            for m in plex.get(f"/library/collections/{ck}/children").get("Metadata", []):
                out[m["ratingKey"]] = int(m.get("viewCount") or 0)
        return out

    def _set_member(self, cfg, movie, on):
        name = cfg["mustsee"]["collection"]
        q = urllib.parse.quote
        if on:  # Plex replaces the item's collections with the ones listed, so keep the others
            plex = self._plex(cfg)
            meta = plex.get(f"/library/metadata/{movie['rk']}").get("Metadata", [{}])[0]
            tags = [c["tag"] for c in meta.get("Collection", []) if c.get("tag") != name] + [name]
            edit = "&".join(f"collection[{i}].tag.tag={q(t)}" for i, t in enumerate(tags)) + "&collection.locked=1"
        else:
            edit = f"collection[].tag.tag-={q(name)}"
        path = f"/library/sections/{movie['sec']}/all?type=1&id={movie['rk']}&{edit}"
        verb = "put" if on else "take"
        self._colls = (0, {})
        self._write(cfg, f"{verb} {label(movie)} {'in' if on else 'out of'} the Plex collection",
                    lambda: self._plex(cfg).send("PUT", path))

    def _promote(self, cfg):
        """Show the collection on the library's Recommended tab, on the owner's home and on shared users' homes."""
        colls = self._collections(cfg)
        if not colls or store.kv_get("mustsee_promoted") == sorted(colls.values()):
            return  # already done for these collections
        plex = self._plex(cfg)
        flags = "promotedToRecommended=1&promotedToOwnHome=1&promotedToSharedHome=1"
        for sec, ck in colls.items():
            hub = next((h for h in plex.get(f"/hubs/sections/{sec}/manage").get("Hub", [])
                        if h.get("identifier", "").endswith(f".{ck}")), None)
            if hub and hub.get("promotedToSharedHome") and hub.get("promotedToOwnHome"):
                continue
            path = (f"/hubs/sections/{sec}/manage/{hub['identifier']}?{flags}" if hub
                    else f"/hubs/sections/{sec}/manage?metadataItemId={ck}&{flags}")
            self._write(cfg, "show the collection on everyone's Plex home screen",
                        lambda p=path, m=("PUT" if hub else "POST"): plex.send(m, p))
        if not self._dry(cfg):
            store.kv_set("mustsee_promoted", sorted(colls.values()))

    def user_tokens(self, cfg):
        """Plex user name (lower case) -> (name, that user's token for this server). The owner uses the admin token."""
        ts, users = self._users
        if time.time() - ts > USERS_SECONDS:
            token = cfg["plex"]["token"]
            machine = self._plex(cfg).get("/identity")["machineIdentifier"]
            names = {u.get("id"): u.get("username") or u.get("title")
                     for u in _xml("https://plex.tv/api/users", token).iter("User")}
            users = {(names.get(s.get("userID")) or s.get("username") or ""): s.get("accessToken")
                     for s in _xml(f"https://plex.tv/api/servers/{machine}/shared_servers", token).iter("SharedServer")
                     if s.get("accessToken")}
            account = _xml("https://plex.tv/users/account", token)
            users[account.get("username") or account.get("title") or ""] = token
            users.pop("", None)
            users = {n.lower(): (n, tok) for n, tok in users.items()}
            self._users = (time.time(), users)
        return users

    # ---------- Radarr ----------
    def _tag_id(self, cfg, create=False):
        name = cfg["mustsee"]["radarr_tag"].lower()
        tag = next((t["id"] for t in self._radarr(cfg, "GET", "/tag") if t["label"].lower() == name), None)
        if tag is None and create:
            tag = self._write(cfg, f"create the Radarr tag {name}",
                              lambda: self._radarr(cfg, "POST", "/tag", {"label": name})["id"])
        return tag

    def waiting(self, cfg, tag=None):
        """Radarr films with the tag: requested as must sees but not in the collection yet."""
        tag = self._tag_id(cfg) if tag is None else tag
        return [m for m in self._radarr(cfg, "GET", "/movie") if tag in m.get("tags", [])] if tag else []

    def _profile(self, cfg, movies):
        wanted = cfg["mustsee"].get("quality_profile")
        if wanted:
            for p in self._radarr(cfg, "GET", "/qualityprofile"):
                if p["name"].lower() == str(wanted).lower() or str(p["id"]) == str(wanted):
                    return p["id"]
        counts = {}
        for m in movies:  # default: the profile most of the library uses
            counts[m["qualityProfileId"]] = counts.get(m["qualityProfileId"], 0) + 1
        return max(counts, key=counts.get)

    def _queue(self, cfg, found):
        """Tag a Radarr film (adding it first when needed) and start a search. Returns the reply key."""
        t_already = "queued_already"
        tag = self._tag_id(cfg, create=True)
        if found.get("id"):  # already in Radarr
            movie = self._radarr(cfg, "GET", f"/movie/{found['id']}")
            if tag is not None and tag in movie.get("tags", []):
                return t_already
            movie["tags"] = sorted(set(movie.get("tags", [])) | ({tag} if tag is not None else set()))
            movie["monitored"] = True
            self._write(cfg, f"tag {label(movie)} in Radarr",
                        lambda: self._radarr(cfg, "PUT", f"/movie/{movie['id']}", movie))
            if not movie.get("hasFile"):
                self._write(cfg, f"search for {label(movie)} in Radarr",
                            lambda: self._radarr(cfg, "POST", "/command",
                                                 {"name": "MoviesSearch", "movieIds": [movie["id"]]}))
            return "queued"
        movies = self._radarr(cfg, "GET", "/movie")
        root = self._radarr(cfg, "GET", "/rootfolder")[0]["path"]
        body = dict(found, qualityProfileId=self._profile(cfg, movies), rootFolderPath=root, monitored=True,
                    minimumAvailability="released", tags=[tag] if tag is not None else [],
                    addOptions={"searchForMovie": bool(cfg["mustsee"].get("search_on_add", True))})
        self._write(cfg, f"add {label(found)} to Radarr and search for it",
                    lambda: self._radarr(cfg, "POST", "/movie", body))
        return "queued"

    # ---------- matching ----------
    @staticmethod
    def _split_year(query):
        m = YEAR.match(query.strip())
        return (m.group(1), int(m.group(2))) if m else (query.strip(), None)

    def _match(self, movies, query):
        """(hits, exact): exact title matches, else titles containing the query. A year narrows it down.
        Only an exact match may be picked without asking: "heat" must never quietly become "Red Heat"."""
        text, year = self._split_year(query)
        hits, exact = self._hits(movies, text, year)
        if not hits and year:  # "Blade Runner 2049", "Wonder Woman 1984": the number is part of the title
            hits, exact = self._hits(movies, query.strip(), None)
        return sorted(hits, key=lambda m: (m.get("year") or 0, m["title"])), exact

    @staticmethod
    def _hits(movies, text, year):
        q = _norm(text)
        if not q:
            return [], False
        # The library names also hold the title without its article, so "godfather" finds "The Godfather".
        # The query keeps its article: "The Heat" (2013) must never quietly become "Heat" (1995).
        exact = [m for m in movies if q in m["names"]]
        hits = exact or ([m for m in movies if any(q in n for n in m["names"])] if len(q) >= 3 else [])
        if year:
            hits = [m for m in hits if m.get("year") == year] or [m for m in hits if abs((m.get("year") or 0) - year) == 1]
        return hits, bool(exact) and bool(hits)

    def _ask(self, cfg, author, action, options):
        options = options[:MAX_CHOICES]
        self._choices[author] = (time.time() + CHOICE_SECONDS, action, options)
        lines = "\n".join(f"{i}. {label(o)}{'' if o.get('rk') else ' ⬇️'}" for i, o in enumerate(options, 1))
        return self._t(cfg)["choose"].format(options=lines)

    # ---------- commands ----------
    def handle(self, cfg, author, content):
        """Reply text for a `!mustsee` message or a number answering a question. None = not for us."""
        t = self._t(cfg)
        text = content.strip()
        if is_choice(text):
            expires, action, options = self._choices.get(author, (0, None, []))
            if time.time() > expires or not 1 <= int(text) <= len(options):
                return None
            self._choices.pop(author, None)
            return self._do(cfg, action, options[int(text) - 1])
        rest = re.sub(r"^!mustsee\b", "", text, flags=re.I).strip()
        words = rest.split()
        first = words[0].lower() if words else ""
        if not rest or first in WORDS["help"]:
            return t["usage"]
        if first in WORDS["list"]:
            return self.listing(cfg, author, words[1:])
        if author != self.owner_id(cfg):
            return t["owner_only"]
        if first in WORDS["remove"]:
            query = " ".join(words[1:])
            if not query:
                return t["usage"]
            members = self.members(cfg)
            hits, exact = self._match([m for m in self.library(cfg) if m["rk"] in members], query)
            if not hits:
                return t["not_member"].format(q=query)
            return self._do(cfg, "remove", hits[0]) if exact and len(hits) == 1 else self._ask(cfg, author, "remove", hits)
        library = self.library(cfg)
        hits, exact = self._match(library, rest)
        if exact:
            return self._do(cfg, "add", hits[0]) if len(hits) == 1 else self._ask(cfg, author, "add", hits)
        # No exact title in Plex: Radarr's exact titles come first, then partial matches in Plex.
        in_plex = {m["tmdb"]: m for m in library if m["tmdb"]}
        r_exact, r_rest = self._lookup(cfg, rest)
        r_exact = [in_plex.get(f.get("tmdbId"), f) for f in r_exact]
        shown = {m.get("tmdb") or m.get("tmdbId") for m in r_exact}
        options = r_exact + [m for m in hits if m["tmdb"] not in shown]
        if not options:
            options = [in_plex.get(f.get("tmdbId"), f) for f in r_rest]
        if not options:
            return t["nothing"].format(q=rest)
        if len(options) == 1 and len(r_exact) == 1:
            return self._do(cfg, "add", options[0])
        return self._ask(cfg, author, "add", options)

    def _lookup(self, cfg, query):
        """(exact, other) films Radarr can find for a title, at most a handful of each."""
        text, year = self._split_year(query)
        found = self._radarr(cfg, "GET", "/movie/lookup?term=" + urllib.parse.quote(text)) or []
        if year:
            dated = [f for f in found if f.get("year") == year] or [f for f in found if abs((f.get("year") or 0) - year) == 1]
            if dated:
                found = dated
            else:  # the number belongs to the title ("Blade Runner 2049"): same results, whole query as title
                text = query.strip()
        q = _norm(text)
        exact = [f for f in found if q in names(f.get("title"), f.get("originalTitle"))]
        return exact[:MAX_CHOICES], [f for f in found if f not in exact][:MAX_CHOICES]

    def _do(self, cfg, action, movie):
        t = self._t(cfg)
        prefix = t["dry"] if self._dry(cfg) else ""
        title = label(movie)
        if action == "remove":
            self._set_member(cfg, movie, False)
            return prefix + t["removed"].format(title=title)
        if movie.get("rk"):  # in Plex
            if movie["rk"] in self.members(cfg):
                return t["already"].format(title=title)
            self._set_member(cfg, movie, True)
            self._promote(cfg)
            self.announce(cfg, title)
            return prefix + t["added"].format(title=title)
        return prefix + t[self._queue(cfg, movie)].format(title=title)

    def listing(self, cfg, author, words):
        t = self._t(cfg)
        only_missing = any(w.lower() in WORDS["missing"] for w in words)
        who = " ".join(w for w in words if w.lower() not in WORDS["missing"]).strip()
        users = self.user_tokens(cfg)
        key = who.lower() if who else (self.bot._discord_users(cfg).get(str(author)) or "").lower()
        if who and key not in users:
            return t["unknown_user"].format(q=who)
        name, token = users.get(key, (who or key, None))
        seen = self.members(cfg, token) if token else {}
        if not seen:  # no token, or the user can't see the movie library: show the list without marks
            seen, token = self.members(cfg), None
        by_rk = {m["rk"]: m for m in self.library(cfg)}
        films = sorted((by_rk[rk] for rk in seen if rk in by_rk), key=lambda m: m["title"].lower())
        waiting = self.waiting(cfg)
        if not films and not waiting:
            return t["empty"]
        shown = name or ""
        if token and only_missing:
            todo = [m for m in films if not seen[m["rk"]]]
            if not todo:
                return t["all_seen"].format(name=shown)
            head, lines = t["list_missing_head"].format(name=shown, n=len(todo), total=len(films)), \
                [f"⬜ {label(m)}" for m in todo]
        elif token:
            head = t["list_head"].format(name=shown, n=len(films), seen=sum(1 for m in films if seen[m["rk"]]))
            lines = [f"{'✅' if seen[m['rk']] else '⬜'} {label(m)}" for m in films]
        else:
            head, lines = t["list_head_plain"].format(n=len(films)), [f"• {label(m)}" for m in films]
        if waiting:
            lines.append(t["on_way"].format(titles=", ".join(label(m) for m in waiting)))
        return self._pages([head] + lines)

    @staticmethod
    def _pages(lines):
        pages, cur = [], ""
        for line in lines:
            if len(cur) + len(line) + 1 > MESSAGE_LIMIT:
                pages.append(cur)
                cur = ""
            cur += ("\n" if cur else "") + line
        return pages + [cur] if cur else pages

    def announce(self, cfg, title):
        text = self._t(cfg)["announce"].format(title=title)
        self._write(cfg, f"post '{text}' in Discord",
                    lambda: self.bot._call(cfg, "POST", f"/channels/{cfg['discord_bot']['channel_id']}/messages",
                                           {"content": text, "allowed_mentions": {"parse": []}}))

    # ---------- background ----------
    def sync(self, cfg, force=False):
        """Downloaded must sees go into the collection; deleted ones are reported to the admin webhook."""
        if not force and time.time() - self._last_sync < SYNC_SECONDS:
            return
        self._last_sync = time.time()
        t = self._t(cfg)
        movies = self.library(cfg, fresh=True)
        if not movies:  # Plex answered with an empty library (NAS away, scan in progress): never report deletions
            store.log("Must see: Plex returned no films, sync skipped", "warning")
            return None
        by_tmdb = {m["tmdb"]: m for m in movies if m["tmdb"]}
        members = self.members(cfg)
        tag = self._tag_id(cfg)
        added = []
        for r in self.waiting(cfg, tag):
            m = by_tmdb.get(r.get("tmdbId"))
            if not (r.get("hasFile") and m):
                continue
            if m["rk"] not in members:
                self._set_member(cfg, m, True)
                self.announce(cfg, label(m))
                added.append(m)
            r["tags"] = [x for x in r["tags"] if x != tag]
            self._write(cfg, f"remove the Radarr tag from {label(m)} (it is in the collection now)",
                        lambda r=r: self._radarr(cfg, "PUT", f"/movie/{r['id']}", r))
        if added:
            self._promote(cfg)
        # Deleted films: a member last time whose TMDB id isn't in Plex any more.
        # A film taken out of the collection by hand is still in Plex, so it is never reported.
        current = {str(m["tmdb"]): label(m) for m in movies if m["rk"] in members and m["tmdb"]}
        current.update({str(m["tmdb"]): label(m) for m in added})
        before = store.kv_get("mustsee_members", {})
        for tmdb, title in before.items():
            if int(tmdb) not in by_tmdb:
                msg = t["deleted"].format(title=title)
                store.log(f"Must see: {title} was deleted from Plex", "warning")
                if cfg.get("discord_webhook"):
                    self._write(cfg, f"send '{msg}' to the admin webhook",
                                lambda m=msg: clients.discord(cfg["discord_webhook"], m))
        store.kv_set("mustsee_members", current)  # only Nextarr's own memory, so also in dry run
        return current
