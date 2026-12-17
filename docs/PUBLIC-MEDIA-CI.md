# TeleView — nội dung công khai và CI ARM64

## Phân biệt các tình huống

| Tình huống | Kết quả |
|---|---|
| Shorts / Reels tải được bằng luồng đang có | Video gửi vào Telegram trong ngân sách VPS |
| YouTube báo "not a bot" hoặc yêu cầu đăng nhập | Thử endpoint oEmbed công khai của YouTube; trả tiêu đề, tác giả, thumbnail nếu có. Endpoint từ chối: chỉ trả link gốc |
| Instagram báo đăng nhập hoặc chống bot | Thông báo đúng lý do và link gốc; không đoán video bị giới hạn tuổi |
| Age restriction, private, geo restriction, 403, 429, nội dung bị xoá | Dừng, không thử đường tải thay thế |
| Lỗi extractor không xác định | Thông báo lỗi kỹ thuật; Shorts có thể thử oEmbed nếu không có dấu hiệu từ chối truy cập |
| Quá ngân sách CPU/RAM/disk/duration | Dừng, không tải lại |

Không thêm cookie, tài khoản, proxy, Chromium hoặc dịch vụ thứ ba để vượt kiểm tra truy cập. 
YouTube oEmbed là metadata/preview, không phải API tải MP4. Instagram oEmbed chỉ phục vụ nhúng nội dung 
được phép nhúng, không phải lấy file media; Telegram không render iframe như trang web. 
Không thể bảo đảm mọi Shorts/Reels công khai đều tải được trên IP datacenter.
Nội dung giới hạn tuổi thật vẫn cần người xem đủ điều kiện và có quyền truy cập tại nguồn.
Phân loại lỗi dựa trên thông báo extractor, có thể sai khi nền tảng đổi wording; không phải phép kiểm tra quyền.
Mặc định cache của bot vẫn giữ file ID một giờ; nếu muốn kiểm tra mỗi lần thay vì dùng cache, đặt
`CACHE_TTL_SECONDS=0` trong Dokploy Environment rồi deploy.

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
- Gửi mỗi link lần đầu, hoặc tắt cache nếu cần, chờ xong rồi gửi link tiếp theo.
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
