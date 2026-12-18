# Changelog

## 0.1.34 (2026-12-18)

- Several picks from one list in the private channel: answer `1 2 3`, `1,2,3` or `1-3` (or a mix) and each is
  fetched, with one line back per pick. A single number works as before.

## 0.1.33 (2026-12-18)

- `!studie <name>` (or `!studio`, `!udgiver`) in the private channel lists the newest releases from one
  publisher: the indexers are searched for the name with and without spaces, newest first, one per title (the
  best quality of each), up to 10. Pick one by number, as with `!søg`.

## 0.1.32 (2026-12-13)

- "Never delete": a series can be marked by hand on its series page. Nextarr still manages it (monitoring and
  searches follow the viewers), but never deletes a file from it. The mark is kept by TVDB id, so it survives
  the series being removed and added again in Sonarr. The overview shows how many series are marked.

## 0.1.31 (2026-12-09)

- Season packs are only looked for when an active viewer needs the missing episode, not for the first
  episodes that are only kept so anyone can try a series (in 0.1.30 every series without its first episode
  started a season search).
- Only a full-season release is grabbed (the best usable one from an interactive season search). Sonarr's
  season search, which also grabbed single episodes for the whole season, is no longer used, and the season
  is no longer monitored while it runs. At most 2 season searches per sync.

## 0.1.30 (2026-12-08)

- The season search for an episode nobody can find comes after 2 hours instead of 2 days. The setting is now
  `season_pack_after_hours` (replaces `season_pack_after_days`).

## 0.1.29 (2026-12-08)

- Season packs: an episode a viewer needs that episode searches have not found for `season_pack_after_days`
  (2) days is looked for with a season search, which can grab a season pack. The season stays monitored for a
  day after the search, so Sonarr accepts the pack; the pack is kept while someone watches that season.
  The availability check before deleting also accepts a usable season pack.
- *Hard to find* now holds back only the seasons where no usable release was found; the rest of the series is
  cleaned up as usual.

## 0.1.28 (2026-12-06)

- Release lists in the private channel name the indexer first.

## 0.1.27 (2026-12-06)

- `!scene`: the scene database answers only about ten scenes, so searching for a studio or performer with many
  left most of them out. After the database's scenes, up to eight releases the indexers have that none of
  those match (all the words searched for in the name) are listed too, and can be picked like with `!søg`.

## 0.1.26 (2026-11-26)

- `!scene <title, performer or studio>`: single scenes, for services with scene lookup (`/lookup/scene`).
- `!søg <words>` (or `!search`): search the indexers directly and pick a release by number; Prowlarr sends it
  to the download client (map the categories to a private client category there). `privat.done_file`: a JSON
  list the host writes when a picked release is in the library; the channel is told.
- Prowlarr searches: indexers whose categories all lie in `privat.prowlarr_categories` are searched without the
  category filter (some answer nothing to one); only releases in those categories are used.
- Release titles of the form "Title / translated title (studio) [...]" match on the title alone; a number
  that is the film's own last word is not taken for a sequel.
- `privat.delete_after_minutes`: the bot deletes its own messages in the private channel, and the users'
  messages it reads there, this long after they were sent (0 = keep, the default; needs Manage Messages). Kept in the store, so a restart deletes them too.

## 0.1.25 (2026-11-26)

- Private films: some releases are named in ways Radarr can't match to the film, so it grabs nothing.
  Half an hour after a film is asked for, a film with nothing downloading gets an interactive search; the
  best release that holds the film's whole title (at least 1 GB, no sequel number after the title, the year
  preferred) is grabbed with the film given by hand, and the private channel is told which one. A finished
  download that can't be imported alone is imported by hand. When nothing is found, the film is removed and
  the channel is told.
- `!film` shows only films a Prowlarr search can find (new config `privat.prowlarr_url`,
  `privat.prowlarr_api_key`, `privat.prowlarr_categories`); `!film all <title>` shows them all.
- `privat.aliases`: more command words for `!film`.

## 0.1.24

- Private film library: `!film <title> [year]` in a private Discord channel fetches a film with a separate
  Radarr into a Plex library nobody else is given. Only `privat.user_ids` are answered. The library is left out
  of must-see and `!highres`, and the log never names the films. Choices survive a restart; `privat.library`
  may list several libraries.

## 0.1.23

- New Discord command `!highres <film> [year]` (also `!4k`): a film that is already in Plex is fetched
  again in 4K. The film moves in Radarr to the 4K profile for its kind (`highres.profiles`, so a dubbed
  children's film keeps its language rules), Radarr searches, and the channel is told when the 4K file
  is in. The old file stays until then. `!highres list` shows what is on its way. Anyone with a Plex
  user can ask. Off by default (`highres.enabled`), with its own dry run.

## 0.1.22

- Files left on disk by the bulk delete bug (fixed in 0.1.18) are no longer protected by a fresh delete
  grace period. The disk scan imported them again with a new date; episodes Nextarr had logged as
  deleted before the fix count as old files again. The grace period after the last watch still applies.

## 0.1.21

- Error messages never contain a webhook's key: Discord keeps it in the URL path, so a failed
  notification (HTTP 429 or 5xx) used to write the whole webhook URL to the log.

## 0.1.20

- The nightly cleanup only deletes from a fresh plan. If the last sync failed (Tautulli, Sonarr or
  Plex down) or the plan is older than two sync intervals, it is skipped and tried again after the
  next sync, so episodes a viewer has reached since are never deleted from old positions.

## 0.1.19

- New seasons: a viewer who has seen everything that had aired is remembered as waiting for more
  and stays a viewer for `new_season_wait_days` (365), also after `active_days`. When the next season
  comes, its first episodes are fetched, and Discord says when the first one is on Plex
  (`new_season_notify`, in the Discord bot's language, with a mention when Overseerr knows the user's
  Discord ID). The first run looks back over the longer history once. The series page marks these
  viewers "waiting for more".

## 0.1.18

- Fix: deleting files from several series at once only removed the files of the first series.
  Sonarr's bulk delete uses the folder of the first file's series for every file in the request,
  so files from the other series were not found on disk: Sonarr dropped its record, the file
  stayed, and the next disk scan imported it again (and Nextarr "deleted" it again next time).
  Deletes are now sent one series at a time.

## 0.1.17

- Login page instead of the browser's login box, so password managers can fill it in. You stay
  logged in for 30 days on each device (session cookie); changing the password logs everyone out.
  Log out from the top bar. Basic auth still works for scripts, and approval links from Discord
  lead to the login page and back.

## 0.1.16

- New `start_episodes` (default 1): how many episodes at the start of every series are always kept.
  Plex fixes its play queue when play is pressed, so with 2 a new viewer's S01E01 goes on to S01E02.
- Pressing play also fetches the next episodes when someone watches a series again from an earlier
  episode.

## 0.1.15

- The next episodes are fetched when someone presses play, not only when they finish an episode.
  Starting S01E01 fetches S01E02; starting any later episode fetches the next two. Add *Playback
  Start* to the Tautulli webhook (README).
- A viewer who started S01E01 without finishing it keeps S01E02 ready (was S01E02 and S01E03).

## 0.1.14

- Missing episodes that aired more than 30 days ago are searched again every 3 days instead of every
  12 hours. The first search still happens at once, and newer episodes keep the 12-hour retry.

## 0.1.13

- Only the newest approval can be answered. When a new cleanup needs approval, older approvals that
  are still waiting are marked expired, so the web UI and Discord show one task instead of several.
- New optional `local_url`: Discord approval links then show both the public address and the home
  address (Settings → Notifications).

## 0.1.12

Fixes (must sees):

- `!mustsee remove` without a title, or any odd message, could stop the Discord bot from reading the
  channel. A failing command is now answered with an error and marked as read.
- Titles with a year-like number ("Blade Runner 2049", "Wonder Woman 1984") are found again.
- A leading article in the query is kept: "The Heat" (2013) is never taken for "Heat" (1995), while
  "godfather" still finds "The Godfather".
- `!mustsee list` for a user who cannot see the movie library shows the list without watched marks
  instead of "empty".
- An empty answer from Plex (library unavailable) no longer reports every must see as deleted.
- New `mustsee.search_on_add` (default true). Set it to false when another tool, such as Dubarr,
  starts the search for new films, so each film is searched once.

## 0.1.11

New:

- Must see: the Discord server owner picks films for a Plex collection with `!mustsee <film> [year]`
  and takes them out with `!mustsee remove <film>`. A film that isn't downloaded is added to Radarr
  with a tag and goes into the collection when it is ready. `!mustsee list [missing] [user]` shows the
  list with the reader's own watched marks from Plex. The collection is shown on every user's home
  screen, and a must see deleted from Plex is reported to the Discord webhook. Off by default
  (`mustsee.enabled`), and `mustsee.dry_run` only logs what it would do. Needs Radarr's URL and API key.

## 0.1.10

Fixes:

- An approval could stay "running" for ever when it was approved in dry run, or when Nextarr was
  restarted while deleting. In dry run or with the PAUSE file it now stays pending, and an approval
  cut off by a restart is marked failed.
- Approving while a sync was running deleted from the previous plan. It now waits for the sync,
  plans again and deletes only what the new plan still wants gone. If planning fails, nothing is deleted.
- Approvals older than the newest 50 could not be opened.
- The nightly cleanup was skipped when the sync interval was longer than an hour.
- Overseerr requests beyond the newest 200 were not read.
- Forms are only accepted from Nextarr's own pages (same-origin check on every POST).

Faster:

- Episodes and their files are read from Sonarr in one call per series instead of two.
- The configuration file is only parsed again when it has changed.
- Old log lines are pruned once an hour instead of on every line, and search history is read once per sync.

## 0.1.9

- New Discord command `!start <series> <season>`, so viewers can start at a season themselves, also
  one that is partly available. Turn it on with a bot token and channel ID under Settings.
- Replies in English or Danish (`discord_bot.language`).
- New guide for viewers: [docs/viewers.md](docs/viewers.md).

## 0.1.8

- A request for a specific season in Overseerr or Requestrr now starts the viewer at that season
  instead of S01E01. It only counts while it is newer than the last episode they finished, and never
  moves them back to a season they have already reached.
- New **Start a viewer at a season** form on the series page, for seasons Overseerr refuses.

Upgrading: viewers with an open request for a later season, who have not watched since, move to that
season. Their first episodes are fetched at the next sync. Run in dry run first to see the plan.
