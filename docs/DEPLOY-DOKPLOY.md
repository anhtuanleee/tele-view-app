# TeleView — triển khai trên Oracle VPS bằng Dokploy

Mục tiêu: Ubuntu 24.04 ARM64, 2 OCPU, RAM 4 GiB, ổ đĩa 200 GB, Docker Engine + Dokploy đã cài. Chạy một Telegram bot bằng Docker Compose, không phải Docker Stack. Không cần PostgreSQL, Redis, domain, webhook hay port public cho bot. Telegram long polling kết nối HTTPS ra ngoài. Dokploy vẫn dùng database riêng của chính Dokploy.

## 1. Kiểm tra host trước khi deploy

SSH vào VPS. Chạy:

```bash
uname -m
free -h
df -h /
sudo docker version
sudo docker compose version
sudo docker info --format '{{.Swarm.LocalNodeState}}'
sudo docker service ls
sudo docker stats --no-stream
sudo systemctl is-active oracle-reviewer ollama
```

Kỳ vọng ARM64 (`aarch64`), Docker server hoạt động, Dokploy có service đang chạy (trang dashboard vào được). Kiểm tra RAM khả dụng; nên có ít nhất khoảng 1.5–2 GiB trống trước khi build, đây là ngưỡng vận hành đề xuất, không phải cam kết. Nếu không cần dùng AI reviewer/Ollama trong lúc thử nghiệm, dừng các service đã biết đúng tên sau khi xác nhận chúng không phục vụ ứng dụng nào khác:

```bash
sudo systemctl stop oracle-reviewer
sudo systemctl stop ollama
```

Nếu đã đổi tên service thì dùng tên thực tế. Không reset Swarm, không cài lại Docker, không xóa volume, không mở port 2377/4416/8080 trên Oracle.

## 2. Chuẩn bị bot và quyền

- Tạo hoặc lấy token bot từ @BotFather. Không ghi token vào GitHub, log, screenshot hoặc chat.
- Nếu bot đang chạy tại máy local/Render/VPS khác, dừng instance cũ trước khi deploy. Mỗi token chỉ có một poller.
- Tùy chọn: đặt `ALLOWED_CHAT_IDS` nếu muốn giới hạn xử lý link (số nguyên, group/supergroup thường là số âm; nhiều chat phân cách dấu phẩy). Nếu bỏ qua hoặc để trống, bot xử lý link từ mọi chat mà nó nhận được, nên người lạ có thể dùng tài nguyên VPS. Lệnh /start vẫn có thể trả hướng dẫn.
- Nếu chưa có ID, nhắn bot từ đúng chat rồi xem ID trong một công cụ quản trị Telegram đáng tin cậy hoặc gọi getUpdates khi bot chưa chạy ở nơi nào. Không gửi token cho dịch vụ lạ.
- Chỉ cần hỗ trợ link trong group thì dùng BotFather /setprivacy → Disable, và kiểm tra bot nhận message trong group thử nghiệm. Không cấp admin nếu không cần.
- Không khai báo dữ liệu cookie hay tài khoản mạng xã hội từ đầu. Chỉ thử các nội dung công khai mà mình có quyền truy cập và sử dụng.

## 3. Tạo project trong Dokploy

1. Projects → tạo project **tele-view** → environment **production** → thêm service **Docker Compose**.
2. Compose Type: **Docker Compose** (không chọn Stack).
3. Provider: **Git** với URL HTTPS `https://github.com/anhtuanleee/tele-view-app.git`. Repository đang public nên không cần tạo GitHub App riêng chỉ để clone.
4. Branch: **deploy/dokploy-vps** để thử bản cấu hình trên PR. Sau khi merge PR, chuyển sang **main**.
5. Compose Path: **./compose.dokploy.yml**. Build context là thư mục gốc repo.
6. Environment → đặt các giá trị thực tế (đừng paste nguyên placeholder).

```dotenv
BOT_TOKEN=TOKEN_THAT_TU_BOTFATHER
TRANSLATE_TO=vi
```

Có thể để `TRANSLATE_TO=` nếu không cần dịch. Compose chỉ yêu cầu BOT_TOKEN không được rỗng và cố định MAX_JOBS=1 cho VPS này. Xem [giới hạn resource và nền tảng mới](RESOURCE-PROFILE.md). ALLOWED_CHAT_IDS không bắt buộc. Không khai báo thêm BOT_API_URL hoặc COOKIES_FILE ở bản deploy đầu tiên; không dùng local Bot API 2GB.
7. Không thêm domain, port mapping hoặc replica thứ hai. Tắt auto deployment ở lần đầu nếu UI có lựa chọn, tránh tự build khi push liên tục.
8. Save → Deploy → xem deployment log cho tới khi build xong và cả hai containers chạy.

Dokploy lưu Environment thành .env cạnh compose file; file compose mới truyền tường minh các biến cần thiết vào bot. Tài liệu: https://docs.dokploy.com/docs/core/docker-compose và https://docs.dokploy.com/docs/core/providers.

## 4. Cấu hình và tài nguyên

| Thành phần | CPU limit | RAM limit | Lưu trữ |
|---|---:|---:|---|
| bot | 1.25 CPU | 1024 MiB | Named volume teleview-data tại /app/data |
| bgutil-provider | 0.5 CPU | 512 MiB | Không cần data riêng |
| Tổng giới hạn runtime | 1.75 CPU | 1536 MiB | Chưa gồm Docker/Dokploy và quá trình build |

Mức trên là giới hạn, không phải RAM sử dụng thực tế. FFmpeg có thể chạm giới hạn khi encode; build Docker không chịu các giới hạn runtime ở bảng. Image sử dụng Python 3.12, uv + uv.lock của repo, FFmpeg, Deno và chạy bằng UID/GID 10001. Sidecar giữ dependency đã có trong source, dùng tag 2.0.2 có ARM64 và chỉ gọi qua network nội bộ. Image mới không tự đăng ký WARP hoặc dùng tunnel; YouTube Shorts có thể bị từ chối khi truy cập trực tiếp. Không đảm bảo mọi nền tảng hoạt động ở mọi thời điểm.

SQLite cache lưu ở /app/data/cache.sqlite3, tái sử dụng video file_id cho cùng bot trong khoảng 1 giờ (mặc định). Thư mục video tạm dùng chung volume và xóa khi job kết thúc bình thường; tiến trình bị kill có thể để lại file tạm. Không cần DB server riêng. Đừng xóa volume khi redeploy; tên volume thực tế thường có prefix project của Compose.

## 5. Xác nhận hoạt động

Trong Dokploy, kiểm tra các container running và log bot có dòng `running as @...` / `health check on :8080/health`. Từ SSH:

```bash
sudo docker ps --filter label=com.docker.compose.service=bot \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'
sudo docker ps --filter label=com.docker.compose.service=bgutil-provider \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'
```

Chọn đúng tên container TeleView từ output, không dùng tên mẫu nguyên xi:

```bash
BOT_CONTAINER='TEN_CONTAINER_BOT_THUC_TE'
sudo docker logs --tail 100 "$BOT_CONTAINER"
sudo docker inspect --format '{{.State.Health.Status}}' "$BOT_CONTAINER"
sudo docker exec "$BOT_CONTAINER" /app/.venv/bin/python -c \
  'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8080/health",timeout=5).read().decode())'
sudo docker stats --no-stream
```

Không chạy `docker inspect` full hoặc `docker compose config` có token rồi gửi output cho người khác. Health endpoint chỉ nội bộ; status healthy cho biết endpoint và kết nối Telegram hoạt động, không chứng minh download tất cả nền tảng đều thành công. Docker restart policy tự restart khi process thoát, không tự restart chỉ vì healthcheck unhealthy.

Test theo thứ tự:
1. /start ở chat đã cho phép.
2. Một link công khai ngắn của TikTok hoặc nguồn khác mày có quyền xem, xác nhận bot trả video/ảnh.
3. Gửi lại cùng link video, kiểm tra cache trả nhanh. Thử YouTube thường, Spotify, Vimeo, SoundCloud và Bluesky công khai; chỉ trả preview/metadata với các nền tảng đó. Gửi URL ngoài danh sách: bot bỏ qua.
4. Nếu đã đặt ALLOWED_CHAT_IDS, thử chat ngoài danh sách: link không được xử lý. Nếu để trống, link từ mọi chat bot nhận được đều có thể được xử lý.
5. Thử lần lượt các nền tảng cần dùng, bao gồm Shorts; không coi lỗi riêng của nền tảng là lỗi Docker.
6. Redeploy khi không có job chạy; kiểm tra cache và trạng thái.

## 6. Khi lỗi

| Triệu chứng | Kiểm tra / xử lý |
|---|---|
| Missing BOT_TOKEN | Environment service; điền token, lưu rồi redeploy. ALLOWED_CHAT_IDS là tùy chọn. |
| Conflict / terminated by other getUpdates | Dừng bot ở nơi cũ hoặc instance trùng token. Kiểm tra webhook cũ nếu cần chuyển từ webhook sang polling. |
| Unauthorized | Token sai/bị revoke, thay token đúng qua Dokploy; không paste token vào log. |
| Bot chạy nhưng không trả lời group | Nếu có allowlist, kiểm tra đúng chat ID; kiểm tra privacy mode và link dạng hỗ trợ. |
| No matching manifest / exec format error | Kiểm tra `uname -m`; image và tag phải có linux/arm64. Không ép amd64 hoặc cài Docker lần nữa. |
| uv sync/dependency build fail | Xem tên package và lỗi network/wheel cụ thể. Giữ lockfile; không xóa hoặc nâng hàng loạt chỉ để thử. |
| Permission denied /app/data | Kiểm tra UID 10001 và quyền volume. Nếu migrate volume cũ, backup trước khi đổi ownership; không chmod 777. |
| OOMKilled | `sudo docker inspect --format '{{.State.OOMKilled}}' "$BOT_CONTAINER"`; xem RAM toàn host. Giữ MAX_JOBS=1, test clip nhỏ; tăng RAM limit chỉ khi host còn dư. |
| Unhealthy nhưng process vẫn chạy | Kiểm tra /health, log Telegram và network. Sau khi xác định nguyên nhân mới restart service. |
| FFmpeg nén chậm hoặc vượt giới hạn 49MB | Dùng video ngắn; 2 CPU hạn chế encode, không tăng concurrency. |
| 403/429 hoặc nội dung không đọc được | Có thể do yêu cầu đăng nhập, giới hạn quyền, rate limit hoặc extractor đổi. Kiểm tra nội dung hợp lệ, phiên bản source và log. Không tự thêm proxy/cookie để lách restriction. |
| Ổ đĩa đầy | `df -h /`, `sudo docker system df`; kiểm tra data và logs. Không chạy prune volumes hoặc xóa cache DB mù quáng. |

## 7. Vận hành, backup, rollback

- Mỗi lần thay đổi source: build/redeploy bằng Dokploy; không chạy đồng thời deploy.sh ngoài Dokploy.
- Named volume tồn tại qua recreate/redeploy thông thường; không chọn **Remove volumes** hoặc xóa project nếu cần giữ dữ liệu.
- Backup SQLite nhất quán khi bot đang hoạt động bằng SQLite backup API, vào file trong chính volume, rồi copy ra thư mục backup hạn chế quyền trên VPS. Ví dụ, sau khi chọn đúng BOT_CONTAINER:

```bash
sudo install -d -m 700 /srv/backups/tele-view
sudo docker exec "$BOT_CONTAINER" /app/.venv/bin/python -c \
  'import sqlite3; s=sqlite3.connect("/app/data/cache.sqlite3"); d=sqlite3.connect("/app/data/cache-backup.sqlite3"); s.backup(d); d.close(); s.close()'
sudo docker cp "$BOT_CONTAINER:/app/data/cache-backup.sqlite3" /srv/backups/tele-view/cache-$(date +%F-%H%M%S).sqlite3
sudo chmod 600 /srv/backups/tele-view/*.sqlite3
sudo docker exec "$BOT_CONTAINER" rm /app/data/cache-backup.sqlite3
```

- Khi rollback, redeploy commit/branch trước đã biết chạy tốt bằng UI hoặc revert thay đổi qua Git; giữ data volume, kiểm tra schema và token cũ nếu cần.
- Hạn mức CPU/RAM ở đây là đề xuất cho máy 4 GiB, không có bảo đảm với mọi video. Nếu RAM/CPU không đủ, ưu tiên video nhỏ và giảm số service đồng thời, không để swap thay thế RAM lâu dài.
- Cấu hình đã tách riêng khỏi Dockerfile, docker-compose.yml và entrypoint.sh gốc. Không chạy Docker Stack cho file có build context. Chưa smoke test trên VPS thật; hoàn thành checklist mục 5 trước khi coi là production-ready.

## Gateway VPN tùy chọn

Xem [VPN-GATEWAY.md](VPN-GATEWAY.md) nếu cần cấu hình tuyến riêng cho video TikTok. Compose mặc định không phụ thuộc vào gateway.
