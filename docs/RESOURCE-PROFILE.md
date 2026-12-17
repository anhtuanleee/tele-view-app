# TeleView — resolver nhẹ và tài nguyên trên Oracle ARM64

## Phạm vi mới

| Nền tảng | Trả kết quả |
|---|---|
| TikTok, Instagram, Threads, Facebook, X, Reddit, Douyin | Giữ extractor hiện tại, có giới hạn tài nguyên mới |
| YouTube Shorts | Giữ luồng video hiện tại; thử metadata công khai khi lỗi kỹ thuật hoặc challenge đăng nhập/chống bot, không chuyển tiếp tải khi bị từ chối rõ ràng |
| YouTube thường / live / embed / youtu.be | Metadata công khai và link nguồn, không tải toàn video |
| Vimeo | Tên, tác giả, mô tả, thời lượng và thumbnail nếu API có |
| Spotify | Metadata track, album, playlist, show, episode và ảnh bìa nếu có; không tải nhạc |
| SoundCloud | Metadata track/playlist và artwork nếu có; hỗ trợ URL chính tắc, không tải audio |
| Bluesky | Text, ảnh công khai (tối đa 4), lượt tương tác, ngày đăng nếu có; video mở ở nguồn. Bài có nhãn nội dung chỉ trả thông báo và link |

Metadata sử dụng endpoint cố định từ nhà cung cấp, không follow redirect, không render HTML và giới hạn response 256 KiB. Không hỗ trợ URL tùy ý hay short link của Spotify/SoundCloud trong bản này. Chỉ nhận nội dung mà nhà cung cấp trả cho truy cập hợp lệ; không đảm bảo lấy được nội dung bị xóa, private, geo-restricted hoặc age-gated. Chính sách nhà cung cấp thay đổi có thể làm adapter ngừng hoạt động.

## Giới hạn vận hành

- Giữ hai container, không thêm Chrome/Playwright/Redis/database. CPU/RAM Docker limit không đổi: bot 1.25 CPU/1024 MiB, sidecar 0.5 CPU/512 MiB. Đây là hạn mức, không phải RAM thực tế được cấp sẵn.
- Khống chế cả fetch, dịch, cache và upload bằng một semaphore; dispatcher giới hạn concurrency, toàn bot tối đa 8 link đang chờ/chạy, 2 mỗi chat; mỗi tin nhắn tối đa 3 link.
- FFmpeg một luồng và timeout 180 giây; ưu tiên remux nếu video đã tương thích. Input dự kiến tối đa 128 MiB, thời lượng 600 giây, từ chối live, kiểm tra dung lượng đĩa trống 512 MiB trước khi tải và trong progress hooks. HLS, video nhiều stream hoặc extraction chưa có metadata có thể vượt ngưỡng tạm trước khi phát hiện, đây không phải filesystem quota hay hard wall-clock timeout cho mọi extractor.
- Album tối đa 10 mục, xử lý nhiều nhất 2 video, thông báo khi bỏ qua.
- Cache video file ID tối đa mặc định 1 giờ và 10000 entry, tự dọn entry hết hạn khi khởi động/ghi. Chưa có revalidation live trên từng cache hit; đặt CACHE_TTL_SECONDS=0 nếu muốn tắt reuse. Cache không đảm bảo video vẫn còn công khai trong khoảng TTL.
- Với lỗi 403/429, private, age/region restriction hoặc deleted rõ ràng, dừng fallback download. Không retry lỗi tùy ý; metadata lỗi có thể trả link gốc hoặc thông báo. Một lỗi mạng Telegram có thể được thử lại một lần; không đảm bảo tránh trùng tuyệt đối.
- ALLOWED_CHAT_IDS vẫn tùy chọn, giới hạn job không thay thế xác thực. Nếu bot công khai, người ngoài có thể gửi request. Không đưa token/cookie hoặc URL có quyền truy cập riêng vào dịch vụ log/third party. Existing legacy extractors chưa qua audit network toàn diện; không coi profile này là sandbox SSRF.

Cấu hình VPS cố định trong compose; có thể điều chỉnh qua PR/thay compose sau khi đo, không nhất thiết nên tăng mọi limit. Với local Bot API muốn xử lý file lớn, cần điều chỉnh các budget riêng (không tự động dùng 2GB trên VPS này).

## Đo RAM thật

```bash
free -h
sudo docker stats --no-stream
ps -eo pid,comm,rss --sort=-rss | head -15
sudo systemctl is-active oracle-reviewer ollama
```

Chú ý cột available của free; page cache có thể được kernel thu hồi. RSS tính theo KiB, cộng nhiều tiến trình có thể trùng trang shared. Docker stats giúp tách bot khỏi Dokploy/database/sidecar; giá trị khác tổng RAM host. Không thể kết luận leak hoặc cam kết mức giảm RAM chỉ từ ảnh dashboard. So sánh idle và trong lúc xử lý cùng clip trước/sau deploy.

Health endpoint /health bên trong container trả processing, active, queued, rejected, max_pending, succeeded và failed. Healthy chỉ xác nhận polling/Telegram; phải test platform riêng.

## Kiểm thử và rollback

1. Build tại môi trường đúng ARM64, không chạy hai instance cùng token.
2. Gửi link test công khai từ từng nền tảng trên, kiểm tra kết quả và snapshot RAM.
3. Thử album nhiều mục và video quá dài: bot thông báo giới hạn, không loop.
4. Gửi nhiều link đồng thời: kiểm tra queued/rejected và RAM; giữ bot healthy.
5. Gửi link sai, private/không có quyền, 404, rate limit: không tự động mở quyền.
6. Chạy mock test: `uv sync --frozen && uv run --no-sync python -m unittest discover -s tests -v`.
7. Rollback bằng commit cũ đã chạy được; giữ named volume. Không prune volumes.

Tài liệu API:
- https://docs.bsky.app/docs/api/app-bsky-feed-get-posts
- https://developer.spotify.com/documentation/embeds/tutorials/using-the-oembed-api
- https://developer.vimeo.com/api/oembed/videos
- https://developers.soundcloud.com/docs/oembed

Chi tiết phân loại lỗi truy cập và CI ARM64: [PUBLIC-MEDIA-CI.md](PUBLIC-MEDIA-CI.md).
