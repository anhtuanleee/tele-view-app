# TeleView

[English](README.md) | **Tiếng Việt**

[Sơ đồ kiến trúc và luồng tự phục hồi VPN](docs/ARCHITECTURE.md)

Bot Telegram giúp xem bài mạng xã hội ngay trong chat:

| Link | Bot làm gì |
|---|---|
| TikTok, Facebook, Instagram, Threads, X, Reddit, Douyin, YouTube Shorts | Gửi bài với đúng những gì bài có: video xem ngay trong chat, ảnh, chữ, hoặc album trộn ảnh và video |
| YouTube thường, Vimeo | Metadata, tác giả, thumbnail nếu có, link gốc; không tải video |
| Spotify, SoundCloud | Tên bài hát/album/podcast/playlist, ảnh bìa nếu có, link gốc; không tải audio |
| Bluesky | Bài công khai: chữ, ảnh, lượt thích/chia sẻ/trả lời; video mở link gốc |
| Link ngoài danh sách (trang báo…) | Bỏ qua |

## Chạy

1. Tạo bot với [@BotFather](https://t.me/BotFather), lấy token.
2. **Dùng trong group**: tắt privacy mode (`/setprivacy` → *Disable*) hoặc cho bot làm admin, nếu không bot sẽ không thấy tin nhắn.
3. Cấu hình rồi chạy:

```bash
cp .env.example .env   # điền BOT_TOKEN
uv run tele-view
```

Máy cần có `ffmpeg`. Hoặc chạy bằng Docker: `docker compose up -d --build`.

## Deploy

### VPS

VPN Gateway tùy chọn dành cho video TikTok: [docs/VPN-GATEWAY.md](docs/VPN-GATEWAY.md).

**Oracle 2 OCPU / 4 GiB + Dokploy:** dùng [docs/DEPLOY-DOKPLOY.md](docs/DEPLOY-DOKPLOY.md) và `compose.dokploy.yml`. Bản này giới hạn toàn bộ request, không chỉ FFmpeg: 1 job chạy, tối đa 8 job đang chờ/chạy toàn bot và 2 mỗi chat. API metadata dùng HTTP nhỏ, không cần browser. Xem thêm [docs/RESOURCE-PROFILE.md](docs/RESOURCE-PROFILE.md).


Cần VPS Ubuntu có SSH. Chạy `./deploy.sh root@IP_VPS`. Script tự cài Docker, copy code và `.env` lên, rồi build và chạy. Sửa code xong thì chạy lại đúng lệnh này.

Nhớ tắt bot trên máy local trước, vì hai nơi dùng chung token sẽ báo lỗi `Conflict`.

### Render (free)

1. Tạo *Web Service* từ repo GitHub: Language chọn **Docker**, Instance Type chọn **Free**, Health Check Path đặt **`/health`**.
2. Thêm biến môi trường `BOT_TOKEN`. Nên đặt thêm `MAX_JOBS=1` vì bản free ít RAM.
3. Không bắt buộc, dùng cho nội dung cần đăng nhập (riêng tư, giới hạn độ tuổi, nhạy cảm): đăng nhập trang đó trên trình duyệt, xuất `cookies.txt` (định dạng Netscape), thêm vào *Environment → Secret Files* với tên `cookies.txt`, rồi đặt `COOKIES_FILE=/etc/secrets/cookies.txt`. Cookie của nhiều trang có thể gộp chung một file. Nên dùng tài khoản phụ, vì nền tảng có thể đánh dấu tài khoản.
4. Bản free sẽ ngủ sau 15 phút không có request. Dùng [cron-job.org](https://cron-job.org) hoặc [UptimeRobot](https://uptimerobot.com) ping `https://<tên-service>.onrender.com/health` mỗi 5–10 phút.

Bản free không có ổ đĩa lưu trữ, nên cache mất mỗi lần restart. Video đã gửi vẫn nằm trên Telegram, gửi lại link cũ thì bot chỉ tải lại từ đầu.

### Health check

Khi có biến `PORT` (Render tự đặt), bot mở endpoint `/health`:

```json
{
  "status": "ok",
  "bot": "@ten_bot",
  "version": "0.1.0",
  "uptime_s": 3600,
  "telegram": { "ok": true, "last_ok_s_ago": 12, "error": null },
  "jobs": { "processing": 0, "max_concurrent": 2, "succeeded": 42, "failed": 1 }
}
```

Cứ 60 giây bot gọi thử Telegram một lần. Nếu mất kết nối quá 5 phút, hoặc token bị revoke, endpoint trả `503` để Render tự restart service.

## Giới hạn và cách nâng

- **Video tối đa 50MB** khi dùng Bot API thường. Video lớn hơn sẽ tự nén xuống 720p. VPS từ chối video trên 15 phút và livestream. Không giới hạn cứng dung lượng tải xuống hoặc tổng thời gian encode; giữ dự trữ ổ đĩa và giới hạn upload Telegram.
  Local Bot API có giới hạn upload cao hơn, nhưng vẫn chịu ngân sách tải/nén của ứng dụng. Muốn dùng Local Bot API: lấy `api_id`/`api_hash` ở <https://my.telegram.org>, thêm `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `BOT_API_URL=http://telegram-bot-api:8081` vào `.env`, rồi chạy `docker compose --profile local up -d --build`.
- **Douyin** bắt buộc có cookie: đặt `COOKIES_FROM_BROWSER=chrome` (khi chạy trên máy có Chrome) hoặc xuất `cookies.txt` (định dạng Netscape) rồi đặt `COOKIES_FILE`. Facebook/TikTok riêng tư cũng cần cookie.
- **Instagram, Reddit, YouTube** hay chặn IP máy chủ (Render, VPS). Nếu trên server bị lỗi đòi đăng nhập hoặc "not a bot", thêm cookie theo cách trên.
- **YouTube** từ IP máy chủ hay bị lỗi bot check ("Sign in to confirm you're not a bot"). Docker Compose đã tích hợp sẵn container `bgutil-provider` tự tạo PO Token (Proof-of-Origin qua BotGuard) để tải video công khai mà không cần đăng nhập hay dùng cookie. Image bot cũng kèm sẵn Cloudflare WARP proxy tự động để dự phòng.
- **Threads** không có extractor trong yt-dlp: bot đọc bài từ trang mà Threads trả cho bot tìm kiếm. Nếu Threads đổi trang đó, link Threads sẽ ngừng chạy cho tới khi sửa code.
- Bot nhìn dạng link để chọn cách lấy: Instagram `/reel/`, Facebook `/videos/`, TikTok `/video/` lấy như video; Facebook `/photo/`, TikTok `/photo/` lấy như bài ảnh; link chưa rõ (Instagram `/p/`, Facebook `/posts/`, Reddit) thử video trước, không có thì lấy chữ và ảnh. Bài X, Threads và Facebook (trừ link video) được đọc nguyên bài trước: Facebook trả đầy đủ dữ liệu bài cho request giống trình duyệt mà không cần đăng nhập.
- Album tối đa 10 mục. Carousel Instagram `/p/` chỉ gửi video đầu tiên, vì yt-dlp không trả về ảnh của nó.
- **TikTok**: bài ảnh và trường hợp rõ ràng không có video dùng dịch vụ bên thứ ba [tikwm](https://www.tikwm.com); link được gửi qua dịch vụ này, không gửi link riêng tư. Bot dừng fallback tải video khi có hạn chế truy cập rõ ràng hoặc vượt ngân sách.
- **Dịch**: caption và nội dung bài không phải tiếng Việt sẽ được dịch, bản gốc giữ trong khung thu gọn. Bot dùng endpoint miễn phí, không chính thức của Google Translate (không cần key), nên có thể ngừng chạy bất cứ lúc nào; khi đó bot chỉ hiện bản gốc. Đặt `TRANSLATE_TO` thành mã ngôn ngữ khác, hoặc để trống để tắt dịch.
- Khi link lỗi, bot trả lời kèm lý do ngắn (giới hạn khu vực, riêng tư, đã xoá, không có video…). Lỗi chi tiết của yt-dlp chỉ ghi vào log.
- Các nền tảng hay đổi cơ chế chống tải. Khi bị lỗi thì cập nhật yt-dlp trước: `uv lock --upgrade-package yt-dlp && uv sync`.
- Mặc định tắt cache URL/file_id (CACHE_TTL_SECONDS=0) và cố định tắt trong Dokploy. Video chỉ là file tạm, không lưu vào database; gửi lại cùng link phải tải lại.

## Cấu trúc

```
src/tele_view/
  __init__.py   bot: nhận link, điều phối, gửi kết quả
  links.py      tách link khỏi tin nhắn, phân loại nền tảng
  video.py      yt-dlp tải video + ffmpeg chuyển/nén cho Telegram
  tweet.py      tweet không có video (qua FxTwitter)
  threads.py    bài Threads (video, ảnh, chữ)
  tiktok.py     TikTok dự phòng qua tikwm (bài ảnh, không có video)
  translate.py  dịch qua endpoint miễn phí của Google Translate
  facebook.py   bài Facebook: chữ đầy đủ, ảnh, video (dữ liệu trang, không cần đăng nhập)
  post.py       mô hình bài: chữ, ảnh và video theo thứ tự
  preview.py    bài chữ/ảnh Facebook, Instagram, Reddit (thẻ Open Graph)
  cache.py      cache SQLite
  health.py     endpoint /health (bật khi có biến PORT)
```
