"""Configuration: defaults, loading and saving /config/config.json."""
import copy
import json
import os
import secrets
import threading

CONFIG_DIR = os.environ.get("NEXTARR_CONFIG_DIR", "/config")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULTS = {
    # Safety first: a fresh install only logs what it would do.
    "dry_run": True,
    "sonarr": {"url": "http://sonarr:8989", "api_key": ""},
    "tautulli": {"url": "http://tautulli:8181", "api_key": ""},
    "plex": {"url": "https://plex:32400", "token": "", "verify_ssl": False},
    "overseerr": {"url": "", "api_key": ""},
    "radarr": {"url": "http://radarr:7878", "api_key": ""},
    # Rules
    "episodes_ahead": 2,
    # Episodes always kept at the start of every series, so a new viewer's first play continues by itself
    "start_episodes": 1,
    "active_days": 120,
    # A viewer who has seen everything that had aired stays a viewer this long, so the next season is
    # fetched when it comes, even half a year later; Discord says when its first episode is on Plex.
    "new_season_wait_days": 365,
    "new_season_notify": True,
    "delete_grace_days": 14,
    "exclude_tag": "keep",
    "include_specials": False,
    # Scheduling
    "sync_interval_minutes": 15,
    "cleanup_hour": 4,
    # Deletion safety
    "approval_threshold": 20,
    "approval_expiry_days": 7,
    "availability_check": True,
    "availability_recheck_days": 30,
    # An episode someone needs that no episode search has found for this many hours is looked for with a
    # season search, which can grab a season pack (0 = never)
    "season_pack_after_hours": 2,
    "max_availability_checks_per_run": 40,
    # Notifications and links
    "discord_webhook": "",
    "discord_bot": {"token": "", "channel_id": "", "language": "en"},
    "public_url": "",
    "local_url": "",
    # Must-see collection: the Discord server owner curates a Plex collection with !mustsee
    # search_on_add false: Radarr only adds the film, and another tool (e.g. Dubarr) starts the search
    "mustsee": {"enabled": False, "dry_run": True, "collection": "Must see", "radarr_tag": "mustsee",
                "quality_profile": "", "search_on_add": True},
    # !highres: a film already in Plex is fetched again in 4K. Maps the film's Radarr profile to its 4K profile
    # (each kind keeps its language rules, e.g. Dubarr's Danish dub for children's films); "*" for all others.
    "highres": {"enabled": False, "dry_run": True,
                "profiles": {"Animation": "Ultra-HD Animation", "Anime": "Ultra-HD Anime", "*": "Ultra-HD"}},
    # Private film library: !film in a private Discord channel, fetched by a separate Radarr into a Plex
    # library nobody else is given. The library is left out of must-see and !highres.
    "privat": {"enabled": False, "dry_run": True, "channel_id": "", "user_ids": [], "radarr_url": "",
               "api_key": "", "quality_profile": "", "root_folder": "", "library": ["Privat"],
               # more command words for !film
               "aliases": [],
               # the bot deletes its own messages in the private channel after this many minutes (0 = keep)
               "delete_after_minutes": 0,
               # !søg: a JSON list [{"navn", "tid"}] the host writes when a picked release is in the library
               "done_file": "",
               # optional: !film shows only films a Prowlarr search can find (Prowlarr category ids; empty = all)
               "prowlarr_url": "", "prowlarr_api_key": "", "prowlarr_categories": []},
    "webhook_token": "",
    # Web UI login (optional)
    "auth": {"enabled": False, "username": "admin", "password_hash": ""},
}

SECRET_FIELDS = {("sonarr", "api_key"), ("tautulli", "api_key"), ("plex", "token"),
                 ("overseerr", "api_key"), ("radarr", "api_key"), ("discord_webhook",), ("discord_bot", "token"), ("webhook_token",),
                 ("privat", "api_key"), ("privat", "prowlarr_api_key"),
                 ("auth", "password_hash")}

_lock = threading.Lock()
_cache = None  # (file signature, merged config): the file is only parsed again when it changes


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _signature():
    try:
        st = os.stat(CONFIG_PATH)
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def load():
    """The current configuration. Every caller gets its own copy and may change it freely."""
    global _cache
    with _lock:
        sig = _signature()
        if _cache and sig is not None and _cache[0] == sig:
            return copy.deepcopy(_cache[1])
        data = {}
        if sig is not None:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
        cfg = _merge(DEFAULTS, data)
        if not cfg["webhook_token"]:
            cfg["webhook_token"] = secrets.token_urlsafe(24)
            _write(cfg)
        _cache = (_signature(), copy.deepcopy(cfg))
        return cfg


def _write(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)


def save(cfg):
    global _cache
    with _lock:
        _write(cfg)
        _cache = None


def paused():
    return os.path.exists(os.path.join(CONFIG_DIR, "PAUSE"))
