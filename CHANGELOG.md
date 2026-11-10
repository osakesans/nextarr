# Changelog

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
