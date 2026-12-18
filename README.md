# Nextarr

A rolling TV library for Sonarr. Nextarr keeps only the episodes people are about to
watch, so your library stays small without anyone running out of episodes.

- Every series always keeps **S01E01**, so anyone can try it.
- Every active viewer has the **next 2 episodes** ready (configurable).
- Episodes that **every active viewer has passed** are deleted after a grace period.
- New episodes of airing shows are only fetched when **someone has caught up**.
- Works with Plex through **Tautulli**, and with **Overseerr** requests (also from Requestrr/Discord).
- Viewers can **start at any season**, by request or with `!start` on Discord.
- A **Must see** collection in Plex that the Discord server owner fills with `!mustsee`, with each viewer's own watched marks.

For people who only watch, see the [guide for viewers](docs/viewers.md). Changes are in the
[changelog](CHANGELOG.md).

Nextarr starts in **dry run**: it only logs what it would do. Nothing is monitored, searched
or deleted until you turn dry run off in the web UI.

## How it decides

| Rule | Default |
| --- | --- |
| Episodes kept ahead of each viewer | 2 |
| A viewer is active for | 120 days after their last activity |
| A viewer who has seen all that had aired waits for more | 365 days (`new_season_wait_days`) |
| Delete watched episodes after | 14 days |
| Specials (season 0) | ignored |
| Season packs | kept while someone watches that season |
| Exclude a series | Sonarr tag `keep` (configurable) |
| Never delete a series | Button on the series page: still managed, but no file is ever deleted |

Per series, each Plex user's position is their last fully watched episode (from Tautulli).
A user who requested the series in Overseerr but has not started gets the first episodes of the
lowest season they asked for, so a request for season 29 gives S29E01 + S29E02. A request only
counts while it is newer than the last episode the user finished, and never moves them back to a
season they have already reached.

Every series keeps its first episode, or the first `start_episodes` episodes. Plex builds its play
queue when play is pressed, so an episode that arrives during playback is not played next by itself;
with `start_episodes: 2` a new viewer goes on from S01E01 to S01E02 without waiting.

Pressing play also counts: when someone starts S01E01, the next episode is fetched at once, and
when they start any later episode, the next two are. So the next episodes are usually ready by the
time the current one ends. A user who only tried S01E01 keeps S01E02 ready, not more.

A viewer who has seen everything that had aired (the next episode came out after they stopped, or
does not exist yet) is remembered as waiting for more. They stay a viewer for `new_season_wait_days`
(365) even when they are no longer active, so when the next season comes, even half a year later,
its first episodes are fetched for them. When the first episode of that season is on Plex, Discord
says so (`new_season_notify`), with a mention for users who have their Discord ID in Overseerr. The
message uses the Discord bot's language. The first time, Nextarr looks back over the longer history
once to find viewers who stopped before this existed.

Overseerr refuses seasons that are already partly available. For those, viewers can write
`!start South Park 29` in a Discord channel (see [below](#discord-start-command)), or you can use
**Start a viewer at a season** on the series page in the web UI. Neither moves a viewer back to a
season they have already reached.
Episodes behind the slowest active viewer are deleted; episodes between viewers are kept;
episodes ahead of everyone are deleted unless they are in the season someone is watching.

## Safety

- **Dry run** by default.
- **Approval:** a cleanup of more than 20 files waits for approval (web UI or Discord link).
  Without an answer nothing is deleted. Approvals expire after 7 days.
- **Availability check:** before deleting, Nextarr asks Sonarr for releases of the season.
  If none is usable (also counting season packs), the season is marked *hard to find* and nothing in it is
  deleted; other seasons of the series are cleaned up as usual. Releases your Sonarr profile rejects (format,
  size, language) do not count, and neither does one worse than the file it would replace.
- **Season packs:** an episode an active viewer needs that has not been found for `season_pack_after_hours` (2)
  hours is looked for as a season pack, so shows only released as season packs still get their next episodes.
  Only a full-season release is grabbed, never single episodes for the whole season.
- Deletions go through Sonarr, so Sonarr's recycle bin applies.
- A file named `PAUSE` in the config folder stops all activity.
- **Login (optional):** turn it on under Settings → Login. The login page works with password
  managers, and you stay logged in for 30 days per device; a new password logs everyone out. Basic
  auth still works for scripts. If Nextarr is already behind a login (for example Cloudflare Access)
  and only trusted devices reach it at home, you can leave it off. Approval links carry their own
  one-time token either way.
- **Deletes one series at a time:** Sonarr's bulk delete uses the folder of the first file's series
  for every file in the request, so Nextarr sends one request per series (fixed in 0.1.18).
- Only the Python standard library. The image is pinned to an exact Python version and digest.

## Install

Images for amd64 and arm64 (Raspberry Pi, most NAS) are published on GitHub Container Registry.
Pin an exact version; Nextarr never updates itself.

```sh
mkdir -p nextarr/config && sudo chown 1000:1000 nextarr/config   # the container runs as uid 1000
```

```yaml
services:
  nextarr:
    image: ghcr.io/osakesans/nextarr:0.1.9
    container_name: nextarr
    restart: unless-stopped
    user: "1000:1000"
    environment:
      - TZ=Etc/UTC   # your time zone, used for the nightly cleanup hour
    volumes:
      - ./config:/config
    ports:
      - "8790:8790"
    labels:
      com.centurylinklabs.watchtower.enable: "false"
```

Open `http://<host>:8790` and follow the welcome message: fill in Sonarr and Tautulli
(required), Plex and Overseerr (optional) under **Settings**, save, and press
**Test connections**. Use the names your containers have on the Docker network (for example
`http://sonarr:8989`), or IP addresses. Plex usually needs `https://plex:32400` with
certificate verification turned off.

Everything is configured in the web UI and stored in `/config/config.json`; nothing is
tied to a particular machine. Nextarr starts in **dry run**, so you can look at the plan
under *Series* and *Cleanup* before anything happens.

Requirements: Sonarr v4, Tautulli, and Plex. Overseerr is optional.

### Webhooks (recommended)

Nextarr syncs every 15 minutes. Webhooks make it react within seconds. The exact URLs with
your token are shown on the Settings page.

- **Tautulli:** Settings → Notification Agents → Webhook. URL `.../webhook/tautulli?token=…`,
  method POST, triggers *Watched* and *Playback Start*, condition *Media Type is episode*. Give
  Playback Start the JSON body `{"event": "play", "user": "{username}", "title": "{show_name}
  {season_num00}x{episode_num00}"}` so the log tells starts and finished episodes apart.
- **Sonarr:** Settings → Connect → Webhook. URL `.../webhook/sonarr?token=…`, method POST,
  trigger *On Series Add*.

### Overseerr and Requestrr

Overseerr starts a search for the whole series when a request is approved. Turn off
**Enable Automatic Search** on the Sonarr server in Overseerr once Nextarr is live, so Nextarr
decides what to download. Series with the exclude tag get a full search from Nextarr instead.

To make Discord requests count for the right person, import your Plex users in Overseerr and
fill in each user's Discord ID. Requestrr then requests in their name.

### Discord start command

`!start <series> <season>` lets viewers start at a season themselves, also one Overseerr refuses.
It needs Overseerr, because viewers are matched through the Discord ID on their Overseerr user.

1. Open your bot in the [Discord Developer Portal](https://discord.com/developers/applications) and turn
   on **Message Content Intent** under *Bot*. You can use a new bot or the one Requestrr already uses.
2. Make sure the bot can view the channel, read its message history and send messages there.
3. Under **Settings → Notifications** in Nextarr, fill in the bot token, the channel ID and the reply
   language (`en` or `da`), and save.
4. Write `!start <a series> <a season>` in the channel. The bot answers within about 30 seconds.

Nextarr polls the channel over the REST API and needs no extra libraries. On its first run it only
remembers where the channel is, so old messages are never acted on. Leave the channel ID empty to turn
the command off. If you change the bot's token, also update it in Nextarr.

Send your viewers the [guide for viewers](docs/viewers.md).

### Must see collection

`!mustsee` lets the owner of the Discord server curate a Plex collection, shown on everyone's home
screen. It uses the same bot and channel as `!start` and needs Radarr.

1. Fill in Radarr's URL and API key, and set `mustsee.enabled` to `true` in `config.json`.
   Start with `mustsee.dry_run: true` to see in the log what it would do.
2. `!mustsee <film> [year]` puts a film in the collection. A film that isn't in Plex is added to
   Radarr with the tag `mustsee` and joins the collection when Plex has it. Several matches give a
   numbered list; answer with the number.
3. `!mustsee remove <film>` takes it out again (the film stays in Plex). Only the server owner can
   add or remove.
4. `!mustsee list [missing] [user]` shows the list with the reader's own watched marks from Plex.

| Setting | |
| --- | --- |
| `mustsee.collection` | Name of the collection (default `Must see`) |
| `mustsee.radarr_tag` | Tag for films that are on their way (default `mustsee`) |
| `mustsee.quality_profile` | Radarr profile for new films; empty uses the one most of the library uses |
| `mustsee.search_on_add` | `false` when another tool (such as Dubarr) starts the search for new films |

The collection itself is the list, so a deleted film never leaves a stale entry. Every 30 minutes
Nextarr moves downloaded films into the collection and reports must sees deleted from Plex to the
Discord webhook. Give Radarr a Plex connection (Settings → Connect), so new films reach Plex at once.

### 4K on request

`!highres <film> [year]` (or `!4k`) in the Discord channel fetches a film that is already in Plex again in
4K. Anyone whose Discord ID is in Overseerr can ask. The film moves in Radarr from its quality profile to
a 4K profile and Radarr searches; the old file stays until the 4K file is downloaded, and the channel is
told when it is in. `!highres list` shows what is on its way.

| Setting | |
| --- | --- |
| `highres.enabled` | `true` to turn the command on (default off) |
| `highres.dry_run` | only log what would happen |
| `highres.profiles` | Radarr profile → its 4K profile, `*` for all others. Use one 4K profile per language rule (with Dubarr: add each 4K profile under its kind's *Also score these profiles*), so a dubbed children's film stays dubbed in 4K. |

### Homepage

```yaml
labels:
  homepage.group: Media
  homepage.name: Nextarr
  homepage.href: http://nextarr.example
  homepage.widget.type: customapi
  homepage.widget.url: http://nextarr:8790/api/status
  homepage.widget.mappings[0].field: managed
  homepage.widget.mappings[0].label: Series
  homepage.widget.mappings[1].field: episodes_kept
  homepage.widget.mappings[1].label: Kept ready
  homepage.widget.mappings[2].field: delete_candidates
  homepage.widget.mappings[2].label: Can delete
  homepage.widget.mappings[3].field: pending_approvals
  homepage.widget.mappings[3].label: Waiting
```

### Discord

Create a webhook in an admin channel and paste it under Settings → Notifications. Set
*Public URL* to the address you reach Nextarr on, so the links in Discord work.
Fill in *Local URL* too (for example `http://nextarr.lan`) to get both links in each message: one
from anywhere and one for use at home.

## API

| Path | |
| --- | --- |
| `/api/status` | Counts as JSON (no login, for dashboards) |
| `/api/plan` | Full plan per series |
| `/health` | 200 when the scheduler is alive |

## License

MIT

## Private film library

`!film <title> [year]` in a private Discord channel fetches a film into a Plex library only you can see.
It uses its own Radarr instance, which Overseerr does not know about, so the titles never show up there.

1. Run a second Radarr (for example `radarr-privat`, or another service with Radarr's API) with its own
   root folder and download categories.
2. Make a Plex movie library on that folder and do not share it. Give your Plex Home profile a PIN.
3. Make a private Discord channel that only you and the bot can see.
4. Fill in `privat` in `config.json` and set `enabled` to `true`. Leave out the library in Tautulli's
   "recently added" notification (condition *Library Name is not ...*).

`!scene <title, performer or studio>` does the same for single scenes when the private service has scene
lookup. `!søg <words>` searches the indexers directly and lets you pick a release by number; map the indexer
categories to a private download category in Prowlarr, and move finished downloads into the library on the host.
`!studie <name>` (or `!studio`) lists the newest releases from one publisher, one per title, and works like `!søg`.
Answer a list with several numbers to pick more than one: `1 2 3`, `1,2,3` or `1-3`.

When Radarr finds nothing it can match, Nextarr searches by hand half an hour later and grabs the release
that best matches the film's whole title. A film that can't be fetched at all is removed again, and the
channel is told.

| Setting | Meaning |
|---|---|
| `privat.channel_id` | The private channel |
| `privat.user_ids` | Discord IDs that may use it; everyone else is ignored |
| `privat.radarr_url`, `privat.api_key` | The private Radarr |
| `privat.quality_profile`, `privat.root_folder` | Profile and folder for new films |
| `privat.library` | The Plex library (or a list of libraries), left out of must-see and `!highres` |
| `privat.dry_run` | Only log what would happen |
| `privat.aliases` | More command words that do the same as `!film` |
| `privat.done_file` | `!søg`: a JSON list `[{"navn", "tid"}]` your host writes when a picked release is in the library |
| `privat.delete_after_minutes` | The bot deletes its own messages and the commands it answers after this many minutes (0 = keep; needs Manage Messages) |
| `privat.prowlarr_url`, `privat.prowlarr_api_key`, `privat.prowlarr_categories` | Optional: `!film` shows only films a Prowlarr search can find (`!film all <title>` shows them all) |
