# Tự thử lại video và kiểm tra Reddit

## Retry tạm thời

Mặc định bot tự thử thêm tối đa 2 lần khi download thất bại do mất kết nối,
timeout, proxy/VPN chưa sẵn sàng hoặc HTTP 500/502/503/504 không kèm hạn chế
truy cập. Lần 1 chờ 5 phút; lần 2 chờ 15 phút từ lần thất bại trước.
Không retry 403, 429, giới hạn tuổi/quyền truy cập, link không hỗ trợ,
video đã xóa, livestream, giới hạn thời lượng/dung lượng, quá deadline xử lý (media_job_timeout), lỗi không rõ
nguyên nhân hay lỗi Telegram (có thể upload đã được nhận nhưng mất ACK).
Không retry lại các album đã gửi một phần hoặc preview đã gửi thành công. Nếu toàn bộ album thất bại do lỗi tạm thời và chưa gửi gì, giữ mã lỗi để xếp lịch retry.

- Hàng đợi retry chỉ giữ tham chiếu message/link trong RAM; không lưu video,
  link retry hoặc job vào database. Restart/redeploy làm mất retry đang chờ.
- Chờ retry không chiếm worker. Khi đến hạn dùng cùng semaphore và
  MAX_PENDING_JOBS / MAX_PER_CHAT_PENDING của luồng tải thông thường.
  Nếu hàng đợi đầy, đợi tối đa 2 phút rồi dừng; không tạo worker mới.
- Số job retry giữ trong RAM tối đa MAX_PENDING_JOBS, riêng mỗi chat
  tối đa MAX_PER_CHAT_PENDING (production: 8 và 2). Link giống nhau trong
  cùng chat khi đã chạy hoặc chờ retry không được xếp thêm.
- Không có tự động chuyển proxy, không sử dụng lại challenge/cookie từ URL.
- Dùng cùng job ID cho các lần thử. Các bộ đếm succeeded/failed hiện tính
  lần xử lý, không phải số video duy nhất; retry_pending là số công việc
  retry chưa kết thúc, bao gồm cả lúc đang thử.
- Upload.complete với has_video=True mới xác nhận Telegram nhận video.
  Không tự gửi lại khi lỗi gửi Telegram chưa xác định kết quả để tránh trùng.
- Các thông báo lỗi vẫn tự xóa sau 30 giây như trước.

```bash
sudo docker logs -f --tail 100 tele-view-app-telegrambot-l0ohku-bot-1 2>&1 | grep --line-buffered -E 'event=(retry\.|job\.failed|upload\.complete)'
```

`retry.scheduled`: đã xếp lịch với delay_s; `retry.start`: đến hạn thử;
`retry.defer`: worker đang bận; `retry.handled`: handler hoàn tất;
`retry.finished`: kết thúc không thành công, kèm reason; `retry.skipped`:
hàng đợi đầy hoặc đã đóng. Không ghi raw URL, chat ID hoặc token.

## Reddit

Chuẩn hóa link bài đăng Reddit dạng /r/<subreddit>/comments/<id>/slug/ với các
query theo dõi/phiên trình duyệt đã biết; bỏ query đó và dùng permalink công khai.
Không thay đổi URL chia sẻ rút gọn, comment riêng, link media có chữ ký hoặc
query chưa biết ý nghĩa. Không giải challenge hoặc bỏ qua quyền truy cập.

Probe tải thử **một video công khai được phép tải**, không upload Telegram,
dọn file tạm sau khi chạy. Thay URL ví dụ bằng permalink của bài cần kiểm tra:

```bash
sudo docker exec tele-view-app-telegrambot-l0ohku-bot-1 /app/.venv/bin/python -m tele_view.video_probe 'https://www.reddit.com/r/EXAMPLE/comments/abc123/'
```

Nếu probe báo video_ready mà bot không gửi được thì kiểm tra upload.failed;
nếu báo video_failed thì xem reason, detail, extractor, HTTP status.
Reddit có thể vẫn yêu cầu đăng nhập hoặc từ chối truy cập; chuẩn hóa link
không bảo đảm mọi video đều tải được.

### Khi Reddit báo HTTP 403

Theo [Developer Platform & Accessing Reddit Data](https://support.reddithelp.com/hc/en-us/articles/14945211791892-Developer-Platform-Accessing-Reddit-Data),
request từ mạng của nhà cung cấp hosting/cloud có thể yêu cầu OAuth hợp lệ hoặc
đăng nhập. Reddit cũng yêu cầu [quyền truy cập và sử dụng được phê duyệt](https://support.reddithelp.com/hc/en-us/articles/42728983564564-Responsible-Builder-Policy).
HTTP 403 một mình không chứng minh IP bị chặn, video bị xóa hay subreddit riêng tư.

- `reddit_access_denied`: Reddit từ chối request, chưa biết lý do cụ thể.
- `reddit_api_denied`: extractor báo rõ IP hiện tại không truy cập được API.
- `reddit_auth_required`: extractor báo cần xác thực.
- `private`, `age_restricted`, `restricted` và `rate_limited` vẫn được ưu tiên
  nếu Reddit báo loại hạn chế cụ thể.

Các lỗi này kết thúc job, không retry hoặc chuyển sang proxy/nguồn thay thế.
Bot vẫn gửi lỗi có hướng dẫn, không đánh dấu video tải thành công.

Nếu đã có quyền API/OAuth được Reddit cấp cho use case, xem
[Data API Wiki](https://support.reddithelp.com/hc/en-us/articles/16160319875092-Reddit-Data-API-Wiki).
Tuy nhiên [lịch chuyển đổi tháng 10/2026](https://support.reddithelp.com/hc/en-us/articles/54353370049684-Changelog-October-8-2026)
thông báo đóng đăng ký API công khai mới ngày 31/10/2026 và chấm dứt phần API
công khai còn lại tháng 3/2027. Kiểm tra hướng dẫn Developer Platform hiện hành;
Devvit có phạm vi truy cập theo cài đặt và không đồng nghĩa với quyền tải mọi
video về dịch vụ bên ngoài. Chỉ tích hợp theo phạm vi được Reddit chấp thuận.
Không đưa cookie, password, client secret hay OAuth token vào chat/GitHub.
Nếu chưa có quyền phù hợp, người dùng xem trực tiếp tại Reddit hoặc gửi file
video mà họ có quyền tải và chia sẻ.
