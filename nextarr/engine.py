"""The rules: who watches what, which episodes to keep, monitor, search or delete."""
import datetime as dt
import json
import os
import re
import secrets
import threading
import time

from . import clients, config, store

DAY = 86400
SEARCH_COOLDOWN = 12 * 3600
# Episodes that aired long ago and still aren't found are searched again less often: the first search
# happens at once, a new upload is picked up by Sonarr's RSS sync anyway, and asking the indexers the
# same question twice a day only uses up API calls.
OLD_EPISODE_AGE = 30 * DAY
# Before 0.1.18 (deployed 2026-11-22 ~20:20), Sonarr's bulk delete left the files of every series but the
# first on disk; the next disk scan imported them again with a new date, so they got a fresh delete grace
# period. Files Nextarr had already deleted before this moment are treated as old again.
BULK_DELETE_FIX = dt.datetime(2026, 11, 22, 21, 0, tzinfo=dt.timezone(dt.timedelta(hours=1))).timestamp()
SEARCH_COOLDOWN_OLD = 3 * DAY
# A season search (for a season pack) is repeated at most this often, and the whole season stays monitored
# this long after one, so Sonarr may grab a pack that holds episodes nobody needs yet.
SEASON_SEARCH_COOLDOWN = 3 * DAY
# Interactive season searches take up to a few minutes each; at most this many per sync.
MAX_SEASON_SEARCHES_PER_SYNC = 2

# Rejections that only exist because we still have the file (or it is unmonitored).
# A release rejected for these reasons alone could be downloaded again after deletion.
_IGNORABLE = re.compile(r"existing file|meets cutoff|not an upgrade|is not monitored|not monitored|"
                        r"upgrades? (are )?not allowed|already (been )?(imported|grabbed)|in queue", re.I)


def usable_release(r, min_score=None):
    """True when Sonarr would grab this release once our file is gone, and it is at least
    as good (custom format score, e.g. language) as the file we delete."""
    if min_score is not None and (r.get("customFormatScore") or 0) < min_score:
        return False
    return all(_IGNORABLE.search(x) for x in r.get("rejections") or [])


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _ts(iso):
    if not iso:
        return 0
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def _key(e):
    return (e["seasonNumber"], e["episodeNumber"])


def _label(k):
    return f"S{k[0]:02d}E{k[1]:02d}" if k else "-"


def _set_start(v, season, ts):
    """Remember the newest requested start season for a viewer."""
    if ts >= v.get("start_ts", 0):
        v["start"], v["start_ts"] = season, ts


def _effective_pos(v, eps):
    """Where the viewer's window starts from.

    A start season counts only while it is newer than the viewer's last finished episode,
    so an old request never pulls someone back once they are watching.
    """
    start = v.get("start")
    if start is None or v.get("start_ts", 0) <= max(v["watched"].values(), default=0):
        return v["pos"]
    if not any(e["seasonNumber"] == start for e in eps):
        return v["pos"]
    if v["pos"] is None and start <= eps[0]["seasonNumber"]:
        return None  # a request from the first season is the normal S01E01 + n
    if v["pos"] is not None and start <= v["pos"][0]:
        return v["pos"]  # never pulled back to a season they have already reached
    return (start, 0)


def _waiting_for_more(series, eps, v):
    """True when the viewer had seen everything that had aired when they last watched: the next
    episode came out later, has no air date yet, or (for a series that is not ended) does not exist."""
    if v["pos"] is None:
        return False
    nxt = next((e for e in eps if _key(e) > v["pos"]), None)
    if nxt is None:
        return series.get("status") != "ended"
    air = _ts(nxt.get("airDateUtc"))
    return not air or air > v["last"]


NEW_SEASON_TEXT = {
    "en": "📺 New season on Plex: **{title}** season {season} is ready. Episode 1 is there now, "
          "and the next ones are fetched as you watch. ({who})",
    "da": "📺 Ny sæson på Plex: **{title}** sæson {season} er klar. Afsnit 1 ligger klar nu, "
          "og de næste hentes, mens du ser. ({who})",
}


class Engine:
    def __init__(self):
        self.lock = threading.Lock()
        self.plans = {}          # series id -> plan dict (for the web UI)
        self.summary = store.kv_get("summary", {})
        self.preview = store.kv_get("cleanup_preview", [])
        self.last_error = None
        self._wake = threading.Event()
        self._last_plan_msg = {}  # series id -> last dry-run message, to log changes only
        self._searched = {}       # episode id -> last search time, read once per sync
        self._first_searched = {}  # episode id -> first search time while missing
        self._season_searched = {}  # "series id:season" -> last season search time
        self._reimported = set()  # (series title, label) deleted before BULK_DELETE_FIX: no new grace

    # ---------- clients ----------
    def _clients(self, cfg):
        s = clients.Sonarr(cfg["sonarr"]["url"], cfg["sonarr"]["api_key"])
        t = clients.Tautulli(cfg["tautulli"]["url"], cfg["tautulli"]["api_key"])
        p = clients.Plex(cfg["plex"]["url"], cfg["plex"]["token"], cfg["plex"].get("verify_ssl", True)) if cfg["plex"]["token"] else None
        o = (clients.Overseerr(cfg["overseerr"]["url"], cfg["overseerr"]["api_key"])
             if cfg["overseerr"]["url"] and cfg["overseerr"]["api_key"] else None)
        return s, t, p, o

    # ---------- viewers ----------
    def _viewers(self, cfg, series_list, tautulli, plex, overseerr, now):
        """tvdb id -> {user(lower): {name, pos, last, watched{key: ts}, requested}}"""
        by_title = {}
        for s in series_list:
            for t in [s["title"], f"{s['title']} ({s.get('year')})"] + \
                     [a.get("title") for a in s.get("alternateTitles", [])]:
                by_title.setdefault(_norm(t), s["tvdbId"])
        rk_map = plex.show_tvdb_map() if plex else {}
        after = dt.date.fromtimestamp(now - cfg["active_days"] * DAY).isoformat()
        rows = tautulli.episode_history(after)
        viewers, unmatched = {}, set()
        for r in rows:
            tvdb = rk_map.get(int(r.get("grandparent_rating_key") or 0)) or \
                by_title.get(_norm(r.get("grandparent_title")))
            if not tvdb:
                unmatched.add(r.get("grandparent_title"))
                continue
            name = r.get("user") or "?"
            v = viewers.setdefault(tvdb, {}).setdefault(
                name.lower(), {"name": name, "pos": None, "last": 0, "watched": {}, "requested": False})
            v["last"] = max(v["last"], r.get("date") or 0)
            if r.get("watched_status") == 1 and r.get("parent_media_index") is not None \
                    and r.get("media_index") is not None:
                k = (int(r["parent_media_index"]), int(r["media_index"]))
                if k[0] == 0 and not cfg["include_specials"]:
                    continue
                v["watched"][k] = max(v["watched"].get(k, 0), r.get("date") or 0)
                if v["pos"] is None or k > v["pos"]:
                    v["pos"] = k
        # Episodes being watched right now: the next ones are fetched at once, not only when this one
        # is finished (Tautulli sends a "play" webhook, so the sync runs as soon as someone presses play).
        try:
            sessions = tautulli.playing_episodes()
        except clients.ApiError as e:
            store.log(f"Tautulli activity unavailable: {e}", "warning")
            sessions = []
        for s in sessions:
            tvdb = rk_map.get(int(s.get("grandparent_rating_key") or 0)) or \
                by_title.get(_norm(s.get("grandparent_title")))
            if not tvdb or s.get("parent_media_index") in (None, "") or s.get("media_index") in (None, ""):
                continue
            name = s.get("user") or "?"
            v = viewers.setdefault(tvdb, {}).setdefault(
                name.lower(), {"name": name, "pos": None, "last": 0, "watched": {}, "requested": False})
            v["last"] = max(v["last"], now)
            v["playing"] = (int(s["parent_media_index"]), int(s["media_index"]))
        if overseerr:
            try:
                for q in overseerr.tv_requests():
                    created = _ts(q["created"])
                    if not q["tvdb_id"] or not q["user"] or created < now - cfg["active_days"] * DAY:
                        continue
                    v = viewers.setdefault(q["tvdb_id"], {}).setdefault(
                        q["user"].lower(), {"name": q["user"], "pos": None, "last": 0,
                                            "watched": {}, "requested": False})
                    v["requested"] = True
                    v["last"] = max(v["last"], created)
                    seasons = [s for s in q.get("seasons") or [] if s]
                    if seasons:
                        _set_start(v, min(seasons), created)
            except clients.ApiError as e:
                store.log(f"Overseerr unavailable, requests ignored this run: {e}", "warning")
        # A start set by hand in the web UI, for a season Overseerr refuses to request
        # (it does not allow seasons that are already partly available).
        for st in store.viewer_starts():
            if st["ts"] < now - cfg["active_days"] * DAY:
                continue
            v = viewers.setdefault(st["tvdb_id"], {}).setdefault(
                st["user"], {"name": st["name"], "pos": None, "last": 0, "watched": {}, "requested": False})
            v["last"] = max(v["last"], st["ts"])
            _set_start(v, st["season"], st["ts"])
        return viewers, unmatched

    # ---------- per-series plan ----------
    def plan_series(self, cfg, series, episodes, viewers, now, exclude_tag_id, unavailable):
        plan = {"id": series["id"], "title": series["title"], "tvdb": series["tvdbId"],
                "status": "managed", "viewers": [], "keep": [], "monitor_on": [], "monitor_off": [],
                "search": [], "season_search": [], "delete": [], "files": 0, "episodes": 0,
                "series_fix": False, "protected": False}
        if exclude_tag_id is not None and exclude_tag_id in series.get("tags", []):
            plan["status"] = "excluded"
            return plan
        if not series.get("monitored"):
            plan["status"] = "series unmonitored"
            return plan
        eps = sorted((e for e in episodes if cfg["include_specials"] or e["seasonNumber"] > 0), key=_key)
        if not eps:
            plan["status"] = "no episodes"
            return plan
        n = int(cfg["episodes_ahead"])
        grace = cfg["delete_grace_days"] * DAY
        all_v = list(viewers.values())
        # A viewer waiting for the next season stays a viewer while they wait (new_season_wait_days)
        active = [v for v in all_v if v["last"] >= now - cfg["active_days"] * DAY or v.get("waiting")]
        plan["episodes"] = len(eps)
        plan["files"] = sum(1 for e in eps if e.get("hasFile"))
        first = eps[0]
        # The first episodes are always kept. Plex builds its play queue when play is pressed, so an
        # episode fetched during playback is not played next on its own; S01E02 must already be there.
        keep = {e["id"] for e in eps[:max(1, int(cfg.get("start_episodes", 1)))]}
        ends, next_seasons, positions = [], set(), []
        wanted = set()  # episodes an active viewer needs next (not the always-kept first episodes alone)
        for v in active:
            pos = _effective_pos(v, eps)
            positions.append(pos)
            if pos is None and not v["requested"] and v.get("start") is None:
                # Tried S01E01 without finishing it: only the next episode is fetched. Watching on
                # (or a request) gives the full window.
                window = eps[:2]
            elif pos is None:
                window = eps[:1 + n]
            else:
                i = sum(1 for e in eps if _key(e) <= pos)
                window = eps[i:i + n]
            playing = v.get("playing")
            if playing:
                # Pressed play (also when watching again from an earlier episode): S01E01 fetches only
                # the next episode, any later episode the next n.
                i = sum(1 for e in eps if _key(e) <= playing)
                window = window + [e for e in eps[i:i + (1 if playing == _key(first) else n)] if e not in window]
            keep.update(e["id"] for e in window)
            wanted.update(e["id"] for e in window)
            if window:
                ends.append(_key(window[-1]))
                next_seasons.add(window[0]["seasonNumber"])
            else:
                ends.append(pos)
            plan["viewers"].append({"name": v["name"], "pos": _label(v["pos"]),
                                    "next": [_label(_key(e)) for e in window],
                                    "requested": v["requested"], "waiting": bool(v.get("waiting")),
                                    "start": v.get("start") if pos != v["pos"] else None,
                                    "last": v["last"]})
        plan["inactive_viewers"] = [v["name"] for v in all_v if v not in active]
        min_pos = None
        if active and all(p is not None for p in positions):
            min_pos = min(positions)
        max_end = max(ends) if ends else None
        last_activity = max((v["last"] for v in all_v), default=0)

        # Season packs: an episode an active viewer needs that no episode search has found for a while is
        # looked for as a season pack. Only a full-season release is grabbed (never single episodes), and
        # never for the first episodes that are only kept so anyone can try the series.
        pack_after = float(cfg.get("season_pack_after_hours") or 0) * 3600
        if pack_after:
            for e in eps:
                se, first_search = e["seasonNumber"], self._first_searched.get(e["id"])
                air = _ts(e.get("airDateUtc"))
                if (e["id"] in wanted and not e.get("hasFile") and air and air <= now and first_search
                        and now - first_search >= pack_after and se not in plan["season_search"]
                        and now - self._season_searched.get(f"{series['id']}:{se}", 0) > SEASON_SEARCH_COOLDOWN):
                    plan["season_search"].append(se)

        for e in eps:
            k = _key(e)
            air = _ts(e.get("airDateUtc"))
            aired = air and air <= now
            if e["id"] in keep:
                plan["keep"].append(_label(k))
                if not e.get("monitored"):
                    plan["monitor_on"].append(e["id"])
                cooldown = SEARCH_COOLDOWN_OLD if aired and now - air > OLD_EPISODE_AGE else SEARCH_COOLDOWN
                if not e.get("hasFile") and aired and now - self._searched.get(e["id"], 0) > cooldown:
                    plan["search"].append(e["id"])
                continue
            if e.get("monitored"):
                plan["monitor_off"].append(e["id"])
            if not e.get("hasFile") or e["id"] == first["id"]:
                continue
            added = _ts((e.get("episodeFile") or {}).get("dateAdded"))
            if (series["title"], _label(k)) in self._reimported:
                added = 0   # left on disk by the old bulk delete bug and imported again: not a new file
            reason = None
            if not active:
                if now - last_activity >= grace and now - added >= grace:
                    reason = "no active viewers"
            elif min_pos is not None and k <= min_pos:
                # When did each viewer pass this episode? Their watch of it, or else their
                # first watch of anything later (they skipped ahead).
                passed = max(v["watched"].get(k) or min((t for wk, t in v["watched"].items() if wk > k),
                                                        default=v["last"]) for v in active)
                if now - passed >= grace:
                    reason = "watched by all active viewers"
            elif max_end is not None and k > max_end:
                if e["seasonNumber"] in next_seasons:
                    continue  # season pack in the season someone is watching: keep it
                if now - added >= grace:
                    reason = "ahead of every viewer"
            if reason:
                plan["delete"].append({"episode_id": e["id"], "file_id": e["episodeFileId"],
                                       "label": _label(k), "season": e["seasonNumber"], "reason": reason,
                                       "score": (e.get("episodeFile") or {}).get("customFormatScore")})
        # A multi-episode file is only deleted when every episode in it is a candidate.
        doomed = {d["episode_id"] for d in plan["delete"]}
        shared = {e["episodeFileId"] for e in episodes
                  if e.get("hasFile") and e["id"] not in doomed}
        plan["delete"] = [d for d in plan["delete"] if d["file_id"] not in shared]
        # Only the seasons that looked hard to find are held back; the rest of the series is cleaned up.
        held = [d for d in plan["delete"] if (series["id"], d["season"]) in unavailable]
        if held:
            plan["status"] = "hard to find"
            plan["held"] = len(held)
            plan["held_seasons"] = sorted({d["season"] for d in held})
            plan["delete"] = [d for d in plan["delete"] if (series["id"], d["season"]) not in unavailable]
        # Marked by hand as never to be deleted: still managed (monitoring, searches), but no file is deleted.
        if series.get("tvdbId") in getattr(self, "_protected", set()):
            plan["protected"] = True
            plan["delete"] = []
        plan["series_fix"] = series.get("monitorNewItems", "all") != "none"
        return plan

    # ---------- sync ----------
    def sync(self, reason="schedule"):
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._sync(reason)
            self.last_error = None
        except Exception as e:  # keep the loop alive, show the error in the UI
            self.last_error = str(e)
            store.log(f"Sync failed: {e}", "error")
        finally:
            self.lock.release()

    def configured(self, cfg=None):
        cfg = cfg or config.load()
        return bool(cfg["sonarr"]["url"] and cfg["sonarr"]["api_key"]
                    and cfg["tautulli"]["url"] and cfg["tautulli"]["api_key"])

    def test_connections(self):
        """Try every configured service once; returns [(name, ok, detail)]."""
        cfg = config.load()
        sonarr, tautulli, plex, overseerr = self._clients(cfg)
        out = []
        for name, fn in (("Sonarr", lambda: f"version {sonarr.status().get('version')}"),
                         ("Tautulli", lambda: f"{len(tautulli.call('get_users') or [])} users"),
                         ("Plex", (lambda: f"{len(plex.show_tvdb_map())} shows") if plex else None),
                         ("Overseerr", (lambda: f"{len(overseerr.tv_requests(take=20, limit=20))} recent TV requests")
                          if overseerr else None)):
            if fn is None:
                out.append((name, None, "not configured (optional)"))
                continue
            try:
                out.append((name, True, fn()))
            except Exception as e:
                out.append((name, False, str(e)[:200]))
        return out

    def _sync(self, reason):
        cfg = config.load()
        if not self.configured(cfg):
            self.summary = {"last_sync": None, "setup_needed": True}
            store.kv_set("heartbeat", time.time())
            return
        if config.paused():
            store.log("PAUSE file present: sync skipped", "warning")
            return
        sonarr, tautulli, plex, overseerr = self._clients(cfg)
        now = time.time()
        series_list = sonarr.series()
        tags = sonarr.tags()
        tag_id = next((i for i, l in tags.items() if l.lower() == cfg["exclude_tag"].lower()), None)
        viewers, unmatched = self._viewers(cfg, series_list, tautulli, plex, overseerr, now)
        unavailable = store.unavailable_seasons()
        plans, dry = {}, cfg["dry_run"]
        self._searched = store.search_times()
        self._first_searched = store.first_search_times()
        self._season_searched = store.kv_get("season_searches", {})
        self._reimported = store.deleted_before(BULK_DELETE_FIX)
        self._protected = store.protected_series()
        episode_cache = {s["id"]: sonarr.episodes(s["id"], with_files=True) for s in series_list}
        found = [e["id"] for eps in episode_cache.values() for e in eps
                 if e.get("hasFile") and e["id"] in self._first_searched]
        if found and not cfg["dry_run"]:
            store.forget_first_searches(found)
            for i in found:
                self._first_searched.pop(i, None)
        waiting = self._load_waiting(cfg, series_list, episode_cache, viewers, tautulli, plex, now)
        notices = {}
        if not dry and not store.kv_get("monitor_backup"):
            # First live run: remember how Sonarr was set up before Nextarr changes anything.
            self._write_backup(series_list, episode_cache)
        totals = {"series": 0, "managed": 0, "keep": 0, "monitor_on": 0, "monitor_off": 0,
                  "search": 0, "season_search": 0, "delete_candidates": 0, "hard_to_find": 0, "excluded": 0, "protected": 0}
        season_searches = 0
        for s in series_list:
            eps = episode_cache[s["id"]]
            p = self.plan_series(cfg, s, eps, viewers.get(s["tvdbId"], {}), now, tag_id, unavailable)
            plans[s["id"]] = p
            if p["status"] in ("managed", "hard to find"):
                self._track_waiting(cfg, s, eps, viewers.get(s["tvdbId"], {}), waiting, now, notices)
            totals["series"] += 1
            if p["status"] in ("managed", "hard to find"):
                totals["managed"] += 1
                totals["keep"] += len(p["keep"])
                for k in ("monitor_on", "monitor_off", "search", "season_search"):
                    totals[k] += len(p[k])
                totals["delete_candidates"] += len(p["delete"])
            totals["hard_to_find"] += p["status"] == "hard to find"
            totals["excluded"] += p["status"] == "excluded"
            totals["protected"] += p["protected"]
            if p["status"] not in ("managed", "hard to find"):
                continue
            changes = []
            if p["series_fix"]:
                changes.append("stop auto-monitoring new episodes")
            if p["monitor_on"]:
                changes.append(f"monitor {len(p['monitor_on'])}")
            if p["monitor_off"]:
                changes.append(f"unmonitor {len(p['monitor_off'])}")
            if p["search"]:
                changes.append(f"search {len(p['search'])}")
            if p["season_search"]:
                changes.append("season search (pack) for " + ", ".join(f"S{x:02d}" for x in p["season_search"]))
            if not changes:
                continue
            if dry:
                msg = f"[dry run] {s['title']}: would {', '.join(changes)}"
                if self._last_plan_msg.get(s["id"]) != msg:
                    self._last_plan_msg[s["id"]] = msg
                    store.log(msg, "plan")
                continue
            if p["series_fix"]:
                full = sonarr.one_series(s["id"])
                full["monitorNewItems"] = "none"
                sonarr.update_series(full)
            sonarr.set_monitored(p["monitor_on"], True)
            sonarr.set_monitored(p["monitor_off"], False)
            sonarr.search_episodes(p["search"])
            store.mark_searched(p["search"])
            self._searched.update(dict.fromkeys(p["search"], now))
            for se in p["season_search"]:
                if season_searches >= MAX_SEASON_SEARCHES_PER_SYNC:
                    break   # the rest waits for the next sync
                season_searches += 1
                self._season_searched[f"{s['id']}:{se}"] = now
                self._grab_season_pack(sonarr, s, se, p)
            if p["season_search"]:
                store.kv_set("season_searches", {k: t for k, t in self._season_searched.items()
                                                 if now - t < SEASON_SEARCH_COOLDOWN * 4})
            store.log(f"{s['title']}: {', '.join(changes)}", "action")
        self.plans = plans
        self._notify_new_seasons(cfg, notices, overseerr, dry)
        self.summary = {"last_sync": now, "reason": reason, "dry_run": dry, **totals,
                        "unmatched": sorted(x for x in unmatched if x)[:50],
                        "pending_approvals": store.count_approvals("pending")}
        store.kv_set("summary", self.summary)
        store.kv_set("heartbeat", now)

    # ---------- new seasons ----------
    def _load_waiting(self, cfg, series_list, episode_cache, viewers, tautulli, plex, now):
        """Read the viewers who wait for more and put those who are no longer active back in as viewers."""
        wait_days = int(cfg.get("new_season_wait_days", 365))
        active_cut = now - cfg["active_days"] * DAY
        if not store.kv_get("waiting_backfill") and wait_days > cfg["active_days"]:
            # Once: viewers who stopped before Nextarr remembered them, from the longer history
            old, _ = self._viewers(dict(cfg, active_days=wait_days), series_list, tautulli, plex, None, now)
            by_tvdb = {s["tvdbId"]: s for s in series_list}
            n = 0
            for tvdb, vs in old.items():
                s = by_tvdb.get(tvdb)
                if not s:
                    continue
                eps = sorted((e for e in episode_cache[s["id"]] if cfg["include_specials"] or e["seasonNumber"] > 0), key=_key)
                for v in vs.values():
                    if v["last"] < active_cut and _waiting_for_more(s, eps, v):
                        store.set_waiting(tvdb, v["name"], v["pos"], v["last"])
                        n += 1
            store.kv_set("waiting_backfill", now)
            store.log(f"New seasons: {n} earlier viewers wait for more episodes", "info")
        waiting = store.waiting()
        for (tvdb, user), w in list(waiting.items()):
            if w["ts"] < now - wait_days * DAY:
                store.clear_waiting(tvdb, user)
                del waiting[(tvdb, user)]
                continue
            vs = viewers.setdefault(tvdb, {})
            if user not in vs:
                vs[user] = {"name": w["name"], "pos": (w["season"], w["episode"]), "last": w["ts"],
                            "watched": {}, "requested": False, "waiting": True}
        return waiting

    def _track_waiting(self, cfg, series, episodes, viewers, waiting, now, notices):
        """Remember active viewers who have seen all that had aired, and find the ones whose next
        season now has its first episode on Plex."""
        eps = sorted((e for e in episodes if cfg["include_specials"] or e["seasonNumber"] > 0), key=_key)
        tvdb = series["tvdbId"]
        for user, v in viewers.items():
            if v.get("waiting") or v["pos"] is None or v["last"] < now - cfg["active_days"] * DAY:
                continue
            rec = waiting.get((tvdb, user))
            same = rec is not None and (rec["season"], rec["episode"]) == v["pos"]
            if _waiting_for_more(series, eps, v):
                if not same or rec["ts"] != v["last"]:
                    store.set_waiting(tvdb, v["name"], v["pos"], v["last"])
                    waiting[(tvdb, user)] = {"tvdb_id": tvdb, "user": user, "name": v["name"],
                                             "season": v["pos"][0], "episode": v["pos"][1], "ts": v["last"],
                                             "notified": rec["notified"] if same else 0}
            elif rec is not None and v["pos"] > (rec["season"], rec["episode"]):
                store.clear_waiting(tvdb, user)  # watching on: no longer waiting
                del waiting[(tvdb, user)]
        for (t, user), w in waiting.items():
            if t != tvdb:
                continue
            nxt = next((e for e in eps if _key(e) > (w["season"], w["episode"])), None)
            if nxt and nxt["seasonNumber"] > w["season"] and nxt.get("hasFile") \
                    and (w["notified"] or 0) < nxt["seasonNumber"]:
                notices.setdefault((series["title"], nxt["seasonNumber"]), []).append(w)

    def _notify_new_seasons(self, cfg, notices, overseerr, dry):
        if not notices:
            return
        if dry:
            for (title, season), ws in notices.items():
                store.log(f"[dry run] would tell {', '.join(w['name'] for w in ws)}: {title} season {season} is on Plex", "plan")
            return
        mentions = {}
        if cfg.get("new_season_notify", True) and overseerr:
            try:
                mentions = {name.lower(): did for did, name in overseerr.users_by_discord().items()}
            except clients.ApiError:
                pass
        text = NEW_SEASON_TEXT.get(cfg["discord_bot"].get("language"), NEW_SEASON_TEXT["en"])
        for (title, season), ws in sorted(notices.items()):
            who = ", ".join(f"<@{mentions[w['user']]}>" if w["user"] in mentions else w["name"] for w in ws)
            if cfg.get("new_season_notify", True):
                self._notify(cfg, text.format(title=title, season=season, who=who))
            store.log(f"New season: {title} season {season} is on Plex for {', '.join(w['name'] for w in ws)}", "action")
            for w in ws:
                store.mark_waiting_notified(w["tvdb_id"], w["user"], season)

    def _grab_season_pack(self, sonarr, series, season, plan):
        """Grab the best usable full-season release (Sonarr lists the best first), at least as good as the
        files already in the season. Single-episode releases are never grabbed here."""
        try:
            rel = sonarr.season_releases(series["id"], season)
        except clients.ApiError as e:
            store.log(f"{series['title']}: season pack search for S{season:02d} failed: {e}", "warning")
            return
        packs = [r for r in rel if r.get("fullSeason") and usable_release(r)]
        if not packs:
            store.log(f"{series['title']}: no usable season pack for S{season:02d}", "info")
            return
        try:
            sonarr.grab_release(packs[0])
            store.log(f"{series['title']}: grabbed season pack {packs[0].get('title')}", "action")
        except clients.ApiError as e:
            store.log(f"{series['title']}: grabbing season pack for S{season:02d} failed: {e}", "warning")

    def _season_usable(self, cfg, sonarr, sid, season, episode_id, min_score):
        """Can the season's deleted episodes be fetched again? An episode search first; when that has nothing
        usable and season packs are used (season_pack_after_hours), a season search, whose packs count too."""
        rel = sonarr.releases(episode_id)
        if any(usable_release(r, min_score) for r in rel):
            return True, rel
        if cfg.get("season_pack_after_hours"):
            packs = [r for r in sonarr.season_releases(sid, season) if r.get("fullSeason")]
            if any(usable_release(r, min_score) for r in packs):
                return True, rel + packs
        return False, rel

    # ---------- availability check without deleting ----------
    def check_availability(self, limit):
        """Check up to `limit` unchecked seasons (largest first). Never deletes; works in dry run."""
        cfg = config.load()
        sonarr = self._clients(cfg)[0]
        groups = {}
        for p in self.plans.values():
            for d in p["delete"]:
                groups.setdefault((p["id"], d["season"]), []).append(dict(d, title=p["title"]))
        now, done = time.time(), []
        for (sid, season), items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            if len(done) >= limit:
                break
            ts, ok = store.availability(sid, season)
            if ok is not None and now - ts < cfg["availability_recheck_days"] * DAY:
                continue
            scores = [c["score"] for c in items if c.get("score") is not None]
            try:
                ok, rel = self._season_usable(cfg, sonarr, sid, season, items[0]["episode_id"],
                                              max(scores) if scores else None)
            except clients.ApiError as e:
                store.log(f"Availability check failed for {items[0]['title']} S{season:02d}: {e}", "warning")
                continue
            store.set_availability(sid, season, ok)
            done.append((items[0]["title"], season, len(items), ok, sum(usable_release(r) for r in rel)))
            store.log(f"Availability {items[0]['title']} S{season:02d} ({len(items)} files): "
                      f"{'OK' if ok else 'HARD TO FIND'}", "info" if ok else "warning")
        return done

    # ---------- monitoring backup ----------
    def _write_backup(self, series_list, episode_cache):
        data = {"created": time.time(), "series": {
            str(s["id"]): {"title": s["title"], "monitorNewItems": s.get("monitorNewItems", "all"),
                           "monitored": [e["id"] for e in episode_cache[s["id"]] if e.get("monitored")],
                           "unmonitored": [e["id"] for e in episode_cache[s["id"]] if not e.get("monitored")]}
            for s in series_list}}
        path = os.path.join(config.CONFIG_DIR, f"backup-monitoring-{time.strftime('%Y-%m-%d')}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        store.kv_set("monitor_backup", path)
        store.log(f"Saved Sonarr monitoring backup before the first live run: {os.path.basename(path)}", "action")

    def restore_backup(self):
        """Put every episode's monitored flag and each series' new-episode setting back."""
        path = store.kv_get("monitor_backup")
        if not path or not os.path.exists(path):
            return "No backup found."
        cfg = config.load()
        sonarr = self._clients(cfg)[0]
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        with self.lock:
            existing = {s["id"] for s in sonarr.series()}
            n = 0
            for sid, b in data["series"].items():
                if int(sid) not in existing:
                    continue
                sonarr.set_monitored(b["monitored"], True)
                sonarr.set_monitored(b["unmonitored"], False)
                full = sonarr.one_series(int(sid))
                if full.get("monitorNewItems") != b["monitorNewItems"]:
                    full["monitorNewItems"] = b["monitorNewItems"]
                    sonarr.update_series(full)
                n += 1
            cfg["dry_run"] = True
            config.save(cfg)
        store.log(f"Restored monitoring for {n} series from {os.path.basename(path)}; dry run turned on", "action")
        return f"Restored {n} series. Dry run is on again."

    # ---------- cleanup ----------
    def cleanup(self, reason="schedule"):
        if not self.lock.acquire(blocking=True, timeout=600):
            return
        try:
            self._cleanup(reason)
        except Exception as e:
            self.last_error = str(e)
            store.log(f"Cleanup failed: {e}", "error")
        finally:
            self.lock.release()

    def _cleanup(self, reason):
        cfg = config.load()
        if config.paused():
            store.log("PAUSE file present: cleanup skipped", "warning")
            return
        now = time.time()
        # Only delete from a fresh plan: if the last sync failed (Tautulli, Sonarr or Plex down) the plan
        # still holds old viewer positions, and episodes someone has reached since could be deleted.
        max_age = 2 * int(cfg["sync_interval_minutes"]) * 60 + 600
        age = now - (self.summary.get("last_sync") or 0)
        if self.last_error or not self.plans or age > max_age:
            why = f"last sync failed ({self.last_error})" if self.last_error else f"plan is {int(age // 60)} min old"
            store.log(f"Cleanup skipped: {why}. Nothing deleted; tried again after the next sync.", "warning")
            return
        sonarr = self._clients(cfg)[0]
        store.kv_set("last_cleanup", now)
        cands = [dict(d, series_id=p["id"], title=p["title"])
                 for p in self.plans.values() for d in p["delete"]]
        ready, deferred, checks = [], 0, 0
        if cfg["availability_check"]:
            groups = {}
            for c in cands:
                groups.setdefault((c["series_id"], c["season"]), []).append(c)
            for (sid, season), items in groups.items():
                ts, ok = store.availability(sid, season)
                if ok is None or now - ts > cfg["availability_recheck_days"] * DAY:
                    if checks >= cfg["max_availability_checks_per_run"] or cfg["dry_run"]:
                        deferred += len(items)
                        continue
                    checks += 1
                    scores = [c["score"] for c in items if c.get("score") is not None]
                    try:
                        ok, _ = self._season_usable(cfg, sonarr, sid, season, items[0]["episode_id"],
                                                    max(scores) if scores else None)
                    except clients.ApiError as e:
                        store.log(f"Availability check failed for {items[0]['title']}: {e}", "warning")
                        deferred += len(items)
                        continue
                    store.set_availability(sid, season, ok)
                    if not ok:
                        msg = (f"Nextarr: **{items[0]['title']}** season {season} looks hard to find "
                               f"(no usable release right now). No episodes of this season will be deleted.")
                        store.log(msg, "warning")
                        self._notify(cfg, msg)
                if ok:
                    ready.extend(items)
        else:
            ready = cands
        if cfg["dry_run"]:
            self.preview = cands
            store.kv_set("cleanup_preview", cands)
            store.log(f"[dry run] cleanup: {len(cands)} files would be considered for deletion "
                      f"(availability not checked in dry run)", "plan")
            return
        if not ready:
            store.log(f"Cleanup: nothing to delete ({deferred} deferred to a later run)", "info")
            return
        if len(ready) > cfg["approval_threshold"]:
            pending = store.approvals("pending")
            ids = sorted(c["file_id"] for c in ready)
            if any(sorted(c["file_id"] for c in a["payload"]) == ids for a in pending):
                return
            token = secrets.token_urlsafe(16)
            aid = store.create_approval(token, ready, cfg["approval_expiry_days"])
            store.log(f"Cleanup of {len(ready)} files waits for approval #{aid}", "warning")
            # Only the newest plan can be approved: approving an older one deletes just the overlap
            # with the current plan, and several open approvals for nearly the same files only confuse.
            for old in pending:
                if store.supersede_approval(old["id"]):
                    store.log(f"Approval #{old['id']} replaced by #{aid} (newer plan)", "info")
            path = f"/approvals/{aid}?token={token}"
            public, local = cfg["public_url"].rstrip("/"), cfg.get("local_url", "").rstrip("/")
            if public and local and public != local:  # both ways in: from anywhere and at home
                links = f"\nFrom anywhere: {public}{path}\nAt home: {local}{path}"
            else:
                links = f" {public or local}{path}"
            series = sorted({c["title"] for c in ready})
            self._notify(cfg, (f"Nextarr wants to delete **{len(ready)} episodes** from {len(series)} series "
                               f"({', '.join(series[:8])}{' …' if len(series) > 8 else ''}).\n"
                               f"Review, then Approve or Stop:{links}\n"
                               f"Nothing happens without an answer. Expires in {cfg['approval_expiry_days']} days."))
            return
        self._delete(sonarr, ready)

    def _delete(self, sonarr, items):
        # Sonarr's bulk delete looks up the series folder of the FIRST file only and uses it for the
        # whole request. Files from other series are then not found on disk: Sonarr drops the record,
        # leaves the file, and the next disk scan imports it again. So send one request per series.
        by_series = {}
        for c in items:  # one file can hold several episodes
            by_series.setdefault(c["series_id"], {}).setdefault(c["file_id"], []).append(c)
        for by_file in by_series.values():
            ids = list(by_file)
            for i in range(0, len(ids), 50):
                chunk = ids[i:i + 50]
                sonarr.send("DELETE", "/episodefile/bulk", {"episodeFileIds": chunk}, timeout=600)
                for fid in chunk:
                    for c in by_file[fid]:
                        store.log(f"Deleted {c['title']} {c['label']} ({c['reason']})", "delete")

    def approval_blocked(self, cfg=None):
        """Why an approval cannot be carried out right now, or None."""
        cfg = cfg or config.load()
        if cfg["dry_run"]:
            return "Nextarr is in dry run mode. Nothing was deleted."
        if config.paused():
            return "The PAUSE file is present. Nothing was deleted."
        return None

    def approve(self, aid):
        """Carry out an approval the web page has claimed (status running). Always ends in a final status."""
        a = store.get_approval(aid)
        if not a or a["status"] != "running":
            return "This approval is no longer pending."
        cfg = config.load()
        blocked = self.approval_blocked(cfg)
        if blocked:
            store.set_approval_status(aid, "stopped")
            store.log(f"Approval #{aid} stopped: {blocked}", "warning")
            return blocked
        # Wait for a sync that is already running, then plan again under the lock: files are only
        # deleted if a plan made right now still wants them gone.
        if not self.lock.acquire(blocking=True, timeout=900):
            store.set_approval_status(aid, "failed")
            store.log(f"Approval #{aid} failed: another job did not finish in time. Nothing was deleted.", "error")
            return "Failed: Nextarr was busy. Nothing was deleted."
        try:
            self._sync("approval")
            still = {(p["id"], d["file_id"]) for p in self.plans.values() for d in p["delete"]}
            items = [c for c in a["payload"] if (c["series_id"], c["file_id"]) in still]
            self._delete(self._clients(cfg)[0], items)
        except Exception as e:
            store.set_approval_status(aid, "failed")
            store.log(f"Approval #{aid} failed: {e}", "error")
            return f"Failed: {e}"
        finally:
            self.lock.release()
        store.set_approval_status(aid, "approved")
        store.log(f"Approval #{aid}: deleted {len(items)} files", "action")
        skipped = len(a["payload"]) - len(items)
        return f"Deleted {len(items)} files." + (f" {skipped} skipped (no longer candidates)." if skipped else "")

    def stop(self, aid):
        store.set_approval_status(aid, "stopped")
        store.log(f"Approval #{aid} stopped", "warning")

    def _notify(self, cfg, msg):
        try:
            clients.discord(cfg["discord_webhook"], msg)
        except clients.ApiError as e:
            store.log(f"Discord notification failed: {e}", "warning")

    # ---------- scheduler ----------
    def trigger(self):
        self._wake.set()

    def cleanup_due(self, cfg, now=None):
        """True once a day, from cleanup_hour and for as long as one sync interval can last."""
        now = now or time.time()
        t = time.localtime(now)
        due = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, int(cfg["cleanup_hour"]), 0, 0, 0, 0, -1))
        window = max(3600, int(cfg["sync_interval_minutes"]) * 60 + 900)
        return due <= now < due + window and store.kv_get("last_cleanup", 0) < due

    def run_forever(self):
        for aid in store.fail_interrupted_approvals():
            store.log(f"Approval #{aid} was interrupted by a restart and is marked failed", "warning")
        while True:
            self.sync()
            cfg = config.load()
            if self.cleanup_due(cfg):
                self.cleanup()
            self._wake.wait(timeout=max(60, int(cfg["sync_interval_minutes"]) * 60))
            if self._wake.is_set():
                self._wake.clear()
                time.sleep(20)  # debounce bursts of webhooks
