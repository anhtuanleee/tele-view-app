# TeleView

**English** | [Tiếng Việt](README.vi.md)

[Architecture & VPN recovery flowcharts (Vietnamese)](docs/ARCHITECTURE.md) · [Retry and Reddit diagnostics (Vietnamese)](docs/RETRY.md)

A Telegram bot that lets you view social media posts right inside the chat:

| Link | What the bot does |
|---|---|
| TikTok, Facebook, Instagram, Threads, X, Reddit, Douyin, YouTube Shorts | Sends the post with whatever it holds: a video that plays in the chat, photos, text, or a mixed album of photos and videos |
| Regular YouTube, Vimeo | Title, author, thumbnail when available and original link; no video download |
| Spotify, SoundCloud | Track/album/podcast/playlist metadata and artwork when available; no audio download |
| Bluesky | Public post text, images and engagement counters; video links open at source |
| Other links (news sites…) | Ignored |

## Running

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. **For groups**: turn off privacy mode (`/setprivacy` → *Disable*) or make the bot an admin, otherwise it can't see messages.
3. Configure and run:

```bash
cp .env.example .env   # fill in BOT_TOKEN
uv run tele-view
```

Requires `ffmpeg`. Or run with Docker: `docker compose up -d --build`.

## Deploying

### VPS

**Oracle 2 OCPU / 4 GiB + Dokploy:** use [docs/DEPLOY-DOKPLOY.md](docs/DEPLOY-DOKPLOY.md) and `compose.dokploy.yml`. The lightweight profile caps end-to-end jobs, not just FFmpeg: one active, eight active/queued globally and two per chat. See [docs/RESOURCE-PROFILE.md](docs/RESOURCE-PROFILE.md).


You need an Ubuntu VPS with SSH access. Run `./deploy.sh root@VPS_IP`. The script installs Docker if needed, uploads the code and `.env`, then builds and starts the bot. Run the same command again after changing the code.

Stop the bot on your local machine first: two instances using the same token fail with `Conflict`.

### Render (free)

1. Create a *Web Service* from the GitHub repo: Language **Docker**, Instance Type **Free**, Health Check Path **`/health`**.
2. Add the `BOT_TOKEN` environment variable. Also recommended: `MAX_JOBS=1`, since the free tier has little RAM.
3. Optional, for content that needs a login (private, age-restricted, sensitive): export a `cookies.txt` (Netscape format) while logged in to the site, add it under *Environment → Secret Files* as `cookies.txt`, and set `COOKIES_FILE=/etc/secrets/cookies.txt`. Cookies for several sites can go in one file. Use a throwaway account, since the platform may flag it.
4. Free services sleep after 15 minutes without requests. Use [cron-job.org](https://cron-job.org) or [UptimeRobot](https://uptimerobot.com) to ping `https://<service-name>.onrender.com/health` every 5–10 minutes.

The free tier has no persistent disk, so the cache is lost on every restart. Videos already sent stay on Telegram; resending an old link just makes the bot download it again.

### Health check

When `PORT` is set (Render sets it automatically), the bot serves `/health`:

```json
{
  "status": "ok",
  "bot": "@your_bot",
  "version": "0.1.0",
  "uptime_s": 3600,
  "telegram": { "ok": true, "last_ok_s_ago": 12, "error": null },
  "jobs": { "processing": 0, "max_concurrent": 2, "succeeded": 42, "failed": 1 }
}
```

The bot checks its connection to Telegram every 60 seconds. If Telegram has been unreachable for more than 5 minutes, or the token was revoked, the endpoint returns `503` so Render restarts the service.

## Limits and how to raise them

- **Videos up to 50MB** with the regular Bot API. Larger videos are compressed to 720p automatically. The VPS profile rejects videos over 15 minutes and livestreams. No fixed input size or total encoding-time cap; disk reserve and Telegram upload limits still apply.
  The Local Bot API has a higher upload limit but app download/encoding budgets still apply. To use it: get an `api_id`/`api_hash` at <https://my.telegram.org>, add `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` and `BOT_API_URL=http://telegram-bot-api:8081` to `.env`, then run `docker compose --profile local up -d --build`.
- **Douyin** requires cookies: set `COOKIES_FROM_BROWSER=chrome` (on a machine with Chrome) or export a `cookies.txt` (Netscape format) and set `COOKIES_FILE`. Private Facebook/TikTok videos need cookies too.
- **Instagram, Reddit, YouTube** often block server IPs (Render, VPS). If downloads fail there with a login or "not a bot" error, add cookies the same way.
- **YouTube** behind a server IP often triggers bot detection ("Sign in to confirm you're not a bot"). Docker Compose includes a `bgutil-provider` sidecar container that mints Proof-of-Origin (PO) tokens via BotGuard, allowing downloads without any cookies or accounts. The bot image also includes an automatic Cloudflare WARP proxy as a fallback.
- **Threads** has no yt-dlp extractor: the bot reads the post from the page Threads serves to search crawlers. If Threads changes that page, Threads links stop working until the code is updated.
- The link's shape decides the first step: Instagram `/reel/`, Facebook `/videos/` or TikTok `/video/` are fetched as videos, Facebook `/photo/` or TikTok `/photo/` as photo posts, and ambiguous links (Instagram `/p/`, Facebook `/posts/`, Reddit) are tried as video first, then as text/photo posts. X, Threads and Facebook posts (except video links) are read whole first: Facebook serves a browser-like request the full post data without a login.
- Albums hold up to 10 items. Instagram `/p/` carousels only send their first video, since yt-dlp doesn't return their photos.
- **TikTok**: known photo posts and explicit no-video cases use the existing third-party [tikwm](https://www.tikwm.com) service. Links are sent to that third party; do not use private links. Explicit access restrictions and resource-limit failures stop download fallback.
- **Translation**: captions and post text that aren't in Vietnamese are translated, with the original kept in a collapsed quote. It uses Google Translate's free, unofficial endpoint (no key), so it may stop working without notice; the bot then just shows the original. Set `TRANSLATE_TO` to another language code, or leave it empty to turn translation off.
- When a link fails, the bot replies with a short reason (geo-restricted, private, deleted, no video…). The full yt-dlp error only goes to the log.
- Platforms change their anti-download measures often. When downloads break, update yt-dlp first: `uv lock --upgrade-package yt-dlp && uv sync`.
- Persistent URL/file ID caching is disabled by default (CACHE_TTL_SECONDS=0) and fixed off in the Dokploy Compose profile. Videos are temporary files, not database blobs; sending the same link downloads it again.

## Structure

```
src/tele_view/
  __init__.py   bot: receives links, dispatches, sends results
  links.py      extracts links from messages, classifies the platform
  video.py      yt-dlp download + ffmpeg conversion/compression for Telegram
  tweet.py      tweets without video (via FxTwitter)
  threads.py    Threads posts (video, photos, text)
  tiktok.py     TikTok fallback for photo posts and no-video cases
  translate.py  translation via Google Translate's free endpoint
  facebook.py   Facebook posts: full text, photos, videos (page data, no login)
  post.py       Post model: text, photos and videos in order
  preview.py    Facebook/Instagram/Reddit text and photo posts (Open Graph tags)
  cache.py      SQLite cache
  health.py     /health endpoint (enabled when PORT is set)
```
