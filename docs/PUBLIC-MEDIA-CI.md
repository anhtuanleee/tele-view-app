# TeleView — nội dung công khai và CI ARM64

## Cập nhật đường tải video Shorts

Mặc định **YOUTUBE_SHORTS_PREVIEW=0**: Shorts phải trả file video hoặc báo lỗi; ảnh
thumbnail không còn được tính là một lần tải video thành công. Muốn dùng preview
công khai dự phòng như trước thì đặt YOUTUBE_SHORTS_PREVIEW=1. YouTube thường vẫn
là preview-only.

Bộ thư viện mới: yt-dlp 2026.12.12, yt-dlp-ejs 0.9.0, certifi 2026.11.20,
Deno 2.9.8. BGUtil plugin/server giữ cùng phiên bản 2.0.2. Dockerfile kiểm tra lock
với uv sync --locked. Các package mới khóa URL và SHA-256 từ PyPI. Không cập nhật
thư viện lúc container đang chạy.

Chọn MP4 H.264/AAC có sẵn trước, giới hạn chiều rộng và chiều cao 1280, ưu tiên
720p, sau đó các format video+audio tương thích khác. Không tự chuyển client,
thêm cookie/proxy hoặc thử vượt lỗi quyền truy cập. FFmpeg giữ tỷ lệ khung hình
dọc và kiểm tra đầu ra thật. Nếu video công khai bị từ chối từ IP VPS, nâng
phiên bản không bảo đảm khắc phục. Chỉ xử lý nội dung có quyền tải.

## Phân biệt các tình huống

| Tình huống | Kết quả |
|---|---|
| Shorts / Reels tải được bằng luồng đang có | Video gửi vào Telegram trong ngân sách VPS |
| YouTube báo "not a bot" hoặc yêu cầu đăng nhập | Mặc định báo lỗi video. Nếu bật YOUTUBE_SHORTS_PREVIEW=1 thì thử oEmbed; endpoint từ chối: chỉ trả link gốc |
| Instagram báo đăng nhập hoặc chống bot | Thông báo đúng lý do và link gốc; không đoán video bị giới hạn tuổi |
| Age restriction, private, geo restriction, 403, 429, nội dung bị xoá | Dừng, không thử đường tải thay thế |
| Lỗi extractor không xác định | Thông báo lỗi kỹ thuật; Shorts chỉ thử oEmbed nếu bật tùy chọn preview và không có dấu hiệu từ chối truy cập |
| Video trên 15 phút hoặc livestream; không đủ chỗ trống | Dừng, báo đúng lý do |

Không thêm cookie, tài khoản, proxy, Chromium hoặc dịch vụ thứ ba để vượt kiểm tra truy cập. 
YouTube oEmbed là metadata/preview, không phải API tải MP4. Instagram oEmbed chỉ phục vụ nhúng nội dung 
được phép nhúng, không phải lấy file media; Telegram không render iframe như trang web. 
Không thể bảo đảm mọi Shorts/Reels công khai đều tải được trên IP datacenter.
Nội dung giới hạn tuổi thật vẫn cần người xem đủ điều kiện và có quyền truy cập tại nguồn.
Phân loại lỗi dựa trên thông báo extractor, có thể sai khi nền tảng đổi wording; không phải phép kiểm tra quyền.
Production đặt cố định CACHE_TTL_SECONDS=0; mỗi lần gửi sẽ tải lại. Không tạo/mở cache.sqlite3, không lưu file ID, URL, caption vào database.

Tài liệu:
- YouTube age restrictions: https://support.google.com/youtube/answer/2802167
- YouTube developer policies: https://developers.google.com/youtube/terms/developer-policies
- Instagram oEmbed: https://developers.facebook.com/docs/instagram-platform/oembed/
- GitHub ARM64 runners: https://docs.github.com/en/actions/reference/runners/github-hosted-runners
- GitHub branch protection: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches

## CI/CD

CI chạy trên runner ARM64 của GitHub cho PR vào main và push main, không trên VPS.
CI kiểm tra compose, build Dockerfile.dokploy, chạy unit tests/mock dispatch không network,
rồi kiểm tra executable FFmpeg, Deno, yt-dlp và UID non-root. Không cần Telegram token thật.
CI không chứng minh tải video thật từ VPS thành công (IP server và platform thay đổi).
CI cũng không test khởi động PostgreSQL/Dokploy hoặc sidecar kết nối thật.

1. Mở PR → Checks → chờ `arm64-build-and-test` xanh.
2. Trong repo Settings → Rules → Rulesets (hoặc Branches → branch protection),
   bảo vệ main, yêu cầu pull request và status check `arm64-build-and-test`.
   Chỉ bật sau khi check xuất hiện ít nhất một lần; cần quyền admin.
3. Dokploy: GitHub provider đã kết nối, branch main, compose path compose.dokploy.yml,
   Autodeploy bật; xác nhận webhook push main trả 2xx.
4. Merge PR khi CI pass. Dokploy clone commit mới rồi build/deploy. Verify deployment commit,
   Containers healthy và test Telegram. Không chạy thêm bot cùng token.
   Chừng nào chưa bảo vệ main thì CI/CD chưa phải cổng chặn merge/deploy.

## Đo và test trên VPS

- Gửi một Shorts công khai có thể xem khi signed-out, một Reels công khai, 
  một link không tồn tại và nếu có một link đang bị giới hạn quyền để test lỗi.
- Gửi từng link và chờ xong rồi gửi link tiếp theo; production không dùng cache.
- So sánh full video / public preview / chỉ source / lỗi. Không coi preview là tải video thành công.
- Dokploy Logs hoặc chạy (tên container có thể đổi):

```bash
sudo docker ps --filter label=com.docker.compose.service=bot --format '{{.Names}}'
sudo docker ps --filter label=com.docker.compose.service=bgutil-provider --format '{{.Names}}'
sudo docker logs --tail 100 tele-view-app-telegrambot-l0ohku-bot-1
sudo docker logs --tail 100 tele-view-app-telegrambot-l0ohku-bgutil-provider-1
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 /app/.venv/bin/yt-dlp --version
sudo docker stats --no-stream
free -h
```

Log mới có `reason=bot_check`, `reason=login_required`, `reason=age_restricted`, `reason=access_denied`, ...
Không chia sẻ BOT_TOKEN, cookie, URL có token, hoặc log chứa dữ liệu riêng tư.
Giữ giới hạn hiện tại: MAX_JOBS=1, bot 1GiB và sidecar 512MiB. CI chạy native ARM64
ngoài VPS; Dokploy vẫn build production image khi deploy. Không tăng RAM/CPU.

## Smoke test tải video trên VPS

Thực hiện khi bot idle để không chạy 2 job cùng lúc, dùng một Shorts công khai
mà mày được phép tải. Không dùng token/cookie của người khác. Lệnh này sử dụng
chính cấu hình trong bot container và tạo file tạm, tự xóa file khi kết thúc.
Không upload Telegram, không mở cổng và không tạo container mới.

```bash
sudo docker ps --filter name=tele-view --format 'table {{.ID}}\t{{.Status}}\t{{.Names}}'
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 \
  /app/.venv/bin/python -m tele_view.video_probe 'DAN_LINK_SHORTS_CONG_KHAI_O_DAY'
```

Kết quả `status=video_ready` cùng video_codec, audio_codec, size_bytes cho biết
đã tải được file thật. `status=video_failed` cùng reason phân biệt lỗi.
Sau đó gửi cùng link qua Telegram để kiểm tra upload end-to-end. Nếu tên
container đã đổi, dùng tên mới từ docker ps. Không công khai log nhạy cảm.

Healthcheck BGUtil chỉ kiểm tra /ping nội bộ, không gọi tạo token, không mở port.
Healthy không có nghĩa là YouTube cho phép tải. CI kiểm tra codec bằng clip tổng hợp
được tạo bằng FFmpeg, không kiểm tra thành công truy cập YouTube từ VPS.


## Không lưu video/cache tại VPS

Video được tải vào TemporaryDirectory, upload Telegram và thư mục tạm được dọn
khi xử lý kết thúc hoặc phát sinh exception thông thường. Nếu container bị kill
đột ngột, file tạm có thể còn trong volume; kiểm tra riêng, không xóa cả volume.
Cache cũ chỉ có URL, file ID Telegram và caption, không có dữ liệu MP4.

Sau khi deploy phiên bản này và xác nhận CACHE_TTL_SECONDS=0, nếu muốn xóa
database cache cũ (chỉ xóa cache TeleView, không xóa database Dokploy/ứng dụng khác):

```bash
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 printenv CACHE_TTL_SECONDS
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 rm -f -- /app/data/cache.sqlite3
```

Chỉ chạy lệnh xóa nếu lệnh đầu trả 0 và container đã deploy bản mới. Video
đã gửi vào Telegram vẫn tồn tại ở Telegram theo chính sách của Telegram.


## Chính sách video hiện tại

Production chỉ giới hạn nội dung ở 900 giây (video dài hơn 15 phút bị từ chối)
và không tải livestream/upcoming. MAX_DOWNLOAD_MB=0 và FFMPEG_TIMEOUT=0 bỏ cap
128 MiB và timeout tổng 180 giây; không còn cutoff thời gian tải 180 giây.
Không tăng RAM/CPU, không lưu video vào database. Socket timeout, giới hạn upload
Telegram và dự trữ ổ đĩa vẫn có hiệu lực. File quá lớn để gửi sẽ được nén;
không bảo đảm mọi video đều nén thành công. Ngay cả một video ngắn cũng có thể
rất nặng hoặc chiếm worker lâu. Guard dung lượng không phải quota cứng.

## Log xử lý video (15 phút)

Mỗi link có `job` ngẫu nhiên để đối chiếu giữa hàng đợi, extractor, FFmpeg và Telegram;
không dùng chat ID, URL nguyên bản, caption hoặc token làm ID log. Log của pipeline
không in lỗi thô từ yt-dlp/Telegram hoặc stderr FFmpeg có thể chứa URL có chữ ký.
Các thư viện ngoài pipeline có logger riêng.

```text
event=bot.ready ... max_duration_s=900 max_jobs=1 cache_ttl_s=0
event=job.start job=abc123 platform=tiktok wait_s=0.00
event=extract.start job=abc123 platform=tiktok max_duration_s=900
event=extract.failed job=abc123 platform=tiktok reason=tiktok_10231 upstream_status=10231 http_status=None elapsed_s=2.10
event=job.failed job=abc123 platform=tiktok reason=tiktok_10231 upstream_status=10231 http_status=None elapsed_s=2.11
```

Mã 10231 được phân biệt với HTTP 403/429 và các lỗi không xác định;
có thể liên quan đến hạn chế theo khu vực, không khẳng định chắc chắn.
Không đổi IP, không retry qua nguồn thay thế cho mã này. Luồng thành công có
`download.complete`, `process.start`, `process.remux` hoặc `process.transcode`,
`video.ready`, `upload.start`, `upload.complete has_video=True`.
`job.handled` chỉ có nghĩa đường xử lý kết thúc (có thể là preview), không phải đã tải video.
Xem log theo job và trạng thái:

```bash
sudo docker logs --since 15m tele-view-app-telegrambot-l0ohku-bot-1 2>&1 | grep 'event='
```

Probe hiện hỗ trợ cả TikTok và YouTube Shorts, không upload và tự dọn file tạm
sau khi kết thúc thông thường. Chạy khi bot idle, chỉ với video được phép tải:

```bash
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 \
  /app/.venv/bin/python -m tele_view.video_probe 'LINK_VIDEO_CONG_KHAI'
```

Kết quả JSON có `max_duration_s`, `reason`, `upstream_status`, `http_status` khi lỗi.
Log vẫn xoay vòng 10m × 3; không thêm database hay lưu file video lâu dài.
