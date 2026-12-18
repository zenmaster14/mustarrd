# Sonarr, Radarr & Prowlarr (ARR bridge)

Mustarrd can act as an **indexer** and a **download client** for the ARR stack.
Sonarr and Radarr search your IPTV provider's On Demand catalog through it, and
when they grab something Mustarrd either writes a `.strm` file (a tiny text file
holding the stream link, played by Jellyfin, Emby and Kodi) or downloads the
real file. Sonarr/Radarr then import, rename and track it like anything else.

```
Sonarr/Radarr ──search──▶ Prowlarr ──Torznab──▶ Mustarrd /torznab  (looks in the provider's catalog)
Sonarr/Radarr ──grab────▶ Mustarrd /qbt  (pretends to be qBittorrent)
                             └─▶ <completed>/arr/<release>/  .strm (+ .nfo) or the real file
Sonarr/Radarr ◀─import── from that folder into your library
```

> **Plex can't play `.strm` files.** Use Jellyfin, Emby or Kodi for libraries built
> this way. Real-file downloads (see "Categories") work everywhere.

## 1. Turn it on

1. **Settings → Sonarr & Radarr → Turn on the ARR bridge.** The page shows every
   value you need below, with copy buttons.
2. **Settings → Poster Art → TMDB API key.** Strongly recommended. Sonarr asks for
   shows by TVDB id; Mustarrd converts that to a TMDB id and matches it against
   your provider's catalog. Without a key, only providers that publish TMDB ids
   themselves can be matched.

Mustarrd keeps a local copy of your provider's movie and show lists and refreshes
it every 12 hours (adjustable, or **Sync now**). Searches and RSS checks are answered
from that copy, so Sonarr checking every 15 minutes doesn't hit your provider.

## 2. Make the handoff folder visible to Sonarr and Radarr

Grabs land in **`<completed folder>/arr/<release name>/`**. Sonarr and Radarr have
to be able to read that folder, and they get its path from Mustarrd. Either:

- **Same path everywhere (simplest).** Mount the same host folder into all three
  containers at the same path. With Mustarrd's default `/app/completed`:

  ```yaml
  mustarrd:
    volumes:
      - /mnt/media/mustarrd:/app/completed
  sonarr:
    volumes:
      - /mnt/media/mustarrd:/app/completed
      - /mnt/media/tv:/tv
  ```

- **Or a Remote Path Mapping** in Sonarr/Radarr (Settings → Download Clients →
  Remote Path Mappings): Host = the Mustarrd host you enter in step 4,
  Remote Path = `/app/completed/arr/`, Local Path = where Sonarr sees that folder.

Put the handoff folder on the same disk as your library if you can. Sonarr can
then move files instead of copying them.

## 3. Add the indexer (Prowlarr)

Prowlarr → Indexers → **Add Indexer → Generic Torznab**

| Field | Value |
|---|---|
| URL | `http://<mustarrd-host>:4177/torznab` |
| API Path | `/api` |
| API Key | the key from Mustarrd's settings |
| Categories | Movies `2000`, TV `5000` |

Sync it to Sonarr and Radarr. You can also add it straight into Sonarr/Radarr as a
**Torznab** indexer with the same values.

## 4. Add the download client (Sonarr and Radarr)

Settings → Download Clients → **+ → qBittorrent**

| Field | Value |
|---|---|
| Name | `Mustarrd` |
| Host / Port | your Mustarrd host / `4177` |
| URL Base | `/qbt` |
| Username | anything, e.g. `mustarrd` |
| Password | the API key |
| Category | `tv-mustarrd` (Sonarr) / `radarr-mustarrd` (Radarr) |
| Remove Completed | **on**: lets Sonarr clear the handoff folder after importing |

### Categories: `.strm` or real files

- A category **without** the word `file` → **`.strm`** (instant, no storage).
- A category **with** `file`, `files` or `download` in it, e.g. `tv-file` or
  `radarr-file` → Mustarrd **downloads the real file** through its normal On Demand
  pipeline and hands it over when it's done.

Want both? Add Mustarrd twice in Sonarr, once per category, and use **tags** on
the download clients to pick per show.

### Keep Mustarrd's releases on Mustarrd

Releases from this indexer only make sense to Mustarrd's download client. In
Sonarr/Radarr, open the Mustarrd **indexer** (show advanced settings) and set
**Download Client → Mustarrd**. If you also use a real torrent client, this stops a
Mustarrd release from being sent to it.

## 5. Quality, routing and metadata

- **Quality.** A `.strm` can't be measured, so Sonarr/Radarr believe the release
  name. Mustarrd names releases with the quality you pick in its settings (default
  `1080p WEB-DL` → *WEBDL-1080p*). Make sure the quality profile you use for these
  shows allows it.
- **Upgrades.** If the profile allows upgrades and you also have other indexers,
  Sonarr may later swap a `.strm` for a torrent. Turn upgrades off, or use tags, if
  you want `.strm` to stay.
- **Only some shows through Mustarrd.** Tag the Mustarrd indexer (e.g. `iptv`) and
  tag those shows. Sonarr then searches them only on Mustarrd, and other shows
  never touch it.
- **NFO files.** With *Write .nfo files* on, each `.strm` gets a Kodi-style `.nfo`
  (plot, cast, rating, TMDB id). Sonarr/Radarr bring it into your library only if
  `nfo` is listed under Settings → Media Management → **Import Extra Files**.
  Alternatively, turn on Sonarr/Radarr's own *Kodi (XBMC) / Emby* metadata.

## What gets searched

- **Sonarr**: episode, season (offered as a season pack *and* single episodes) and
  RSS (newest episodes of recently updated shows).
- **Radarr**: by TMDB or IMDb id, by title (and year), and RSS (newest movies).
- Matching tries the TMDB id first, then the exact title (and year for movies).
  Provider name tags like `|EN|`, `EN -` or `[MULTI-SUB]` are ignored.

## Known limits

- **Episode numbering** must match TVDB's. Providers sometimes number specials,
  anime or split seasons differently, and those episodes won't be found.
- **Stream limits.** Every play goes straight to your provider. Jellyfin/Emby can't
  stop several people streaming at once and going over your plan's connection
  limit.
- **Your provider login is inside each `.strm` URL**, like any Xtream link. Anyone
  who can read your library folder can see it.
- **If your provider changes its server address or your password**, existing `.strm`
  files stop playing until they're grabbed again.
- **Sizes are invented.** Mustarrd reports a size based on runtime and quality so
  quality-profile size limits accept the release.
