# TeleView — VPN Gateway tùy chọn trên Dokploy (ARM64)

Dùng kết nối được quản trị viên cấu hình cho nội dung công khai mà người dùng
được phép tải. Không dùng để mở video riêng tư, vượt giới hạn tuổi, đăng nhập,
giới hạn pháp lý hay chính sách nền tảng. VPN Gate là dịch vụ tình nguyện:
không có SLA 24/7, có thể thay đổi IP và lưu metadata truy cập. Không gửi
cookie tài khoản, dữ liệu nhạy cảm, Telegram token hay traffic của app khác qua VPN.

## 1. Kiến trúc

```text
Telegram API <---- VPS direct ---- bot
                                 |  TikTok / Reddit (opt-in)
                                 v
    default network        teleview-proxy (bridge riêng)
      bgutil-provider          | http://vpngate:8888     -> VN
                               | http://vpngate-sg:8888  -> SG
```

- Tạo các Compose app riêng: bot, gateway VN (`vpngate` và `vpn-manager`),
  gateway SG tùy chọn (`vpngate-sg` và `vpn-manager-sg`). Không thêm public port/domain cho gateway.
- Bot giữ 1 job, 1.25 CPU, 1 GiB RAM; bgutil giữ 0.5 CPU, 512 MiB.
- Mỗi gateway giới hạn 0.5 CPU, 256 MiB RAM; mỗi manager giới hạn 0.2 CPU, 128 MiB RAM. Thêm SG tăng tổng hạn mức 0.7 CPU / 384 MiB, không phải mức sử dụng thực tế.
- Vẫn tối đa 15 phút, không livestream, giới hạn file gửi Telegram 49 MiB,
  không cache video vào DB. File tạm được dọn theo job.
- TikTok sử dụng VN và Reddit sử dụng SG nếu bật proxy tương ứng. Video, metadata và CDN ảnh/video thuộc adapter đó dùng gateway đã chọn; ảnh proxy JPEG/PNG được tải về rồi upload Telegram. Dịch, API Telegram và các nền tảng khác giữ route hiện tại. Không gửi cookie đã cấu hình qua proxy.
- Nếu proxied video bị từ chối hoặc VPN hỏng, bot không chuyển route tự động. Trước mỗi job có truy cập mạng qua gateway, bot kiểm tra GeoIP qua Cloudflare trace; sai quốc gia hoặc không xác minh được sẽ trả lỗi proxy_unavailable, không đi direct. Kiểm tra chỉ tại thời điểm bắt đầu job, không bảo đảm tunnel không đổi giữa chừng. Nếu nguồn là adapter bên thứ ba TikWM, IP phía dịch vụ đó không do bot kiểm soát.
  Gluetun thử khôi phục kết nối cùng cấu hình; [VPN Manager](VPN-MANAGER.md)
  trong cùng Compose app tự phục hồi khi tunnel mất kết nối. Không xoay VPN vì lỗi nội dung.

## 2. Chuẩn bị VPS

Kiểm tra Docker Engine duy nhất (không dùng Docker snap song song), phiên bản
Compose >= 2.33.1, TUN và cấu hình đã test:

```bash
sudo docker compose version
sudo test -c /dev/net/tun && echo "TUN OK"
sudo test -s /etc/teleview/vpngate/custom.ovpn && echo "VPN config OK"
sudo docker network inspect teleview-proxy --format '{{.Driver}} {{.Internal}}'
```

Nếu network chưa tồn tại, tạo một lần:

```bash
sudo docker network create --driver bridge teleview-proxy
```

Kết quả inspect cần là `bridge false`. Không dùng `--internal` ở đây:
gateway cần Internet để kết nối OpenVPN. Bridge không publish port, chỉ
gắn bot và gateway vào; không gắn Traefik, database hoặc container không tin cậy.
Nếu network đã tồn tại nhưng sai driver, subnet bị trùng hoặc có container lạ,
dừng lại và kiểm tra, không xóa network đang được dùng.

File `/etc/teleview/vpngate/custom.ovpn` là cấu hình OpenVPN seed của admin.
Compose managed copy file này một lần vào volume, không sửa file host;
đọc thêm [VPN-MANAGER.md](VPN-MANAGER.md) cho cập nhật gateway đang chạy.
Nếu chưa có, lấy cấu hình hợp lệ từ nhà cung cấp được tin cậy, xem xét nội dung
trước khi dùng, giữ kiểm tra chứng chỉ TLS; không thêm script hoặc tắt xác minh.
Không đưa file này lên GitHub.

```bash
sudo chmod 600 /etc/teleview/vpngate/custom.ovpn
sudo docker ps --format 'table {{.Names}}\t{{.Status}}'
```

Sau khi chuẩn bị xong, nếu còn container thử nghiệm `teleview-vpngate-test`,
dừng nó để tránh giữ hai phiên VPN với cùng máy chủ:
`sudo docker stop teleview-vpngate-test`.
Không dừng hoặc xóa container production khác.

## 3. Deploy gateway

Trong Dokploy tạo project/service Docker Compose riêng tên `teleview-vpn`.
Chọn repository `anhtuanleee/tele-view-app`, branch chứa thay đổi này,
Compose Path `./compose.vpn-gate.yml`, Docker Compose (không Stack).
Không thêm Domains, không publish 8888, tắt auto-deploy cho gateway nếu không cần.

Environment có thể để trống khi dùng VPN Gate với thông tin mặc định công khai
`vpn/vpn`. Nếu nhà cung cấp yêu cầu khác, dùng `OPENVPN_USER`,
`OPENVPN_PASSWORD`. Có thể pin `GLUETUN_IMAGE` bằng tag cụ thể hoặc digest
đã test; mặc định dùng `qmcgaw/gluetun:v3` như test thủ công (tag có thể thay đổi).

Deploy; xem log cả `vpn-manager` và `vpngate`, kiểm tra gateway healthy trước khi đổi bot.
Nếu chỉ nâng cấp gateway đã chạy, giữ nguyên app/path, không redeploy bot.
Không bỏ qua lỗi bind mount, TUN, xác minh TLS hoặc authentication.

```bash
sudo docker ps --filter label=com.docker.compose.service=vpngate \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
sudo docker network inspect teleview-proxy --format '{{range .Containers}}{{println .Name}}{{end}}'
```

### 3b. Thêm gateway Singapore cho Reddit

Giữ nguyên app VN và xác nhận VPN_MANAGER_COUNTRY=VN. App SG là app Compose
**khác**, không đổi country của app VN theo từng link.

Tạo app Compose riêng `teleview-vpn-sg` với path
`./compose.vpn-gate.sg.yml`. Dùng cùng network `teleview-proxy` đã tạo;
không thêm domain/public port. SG manager dùng country SG cố định,
volume và alias riêng. Không cần file seed trên host: manager tự tìm cấu hình
SG từ catalog VPN Gate chính thức khi volume trống. Nếu chưa có relay phù hợp,
gateway chờ, không mở proxy, manager thử lại theo cooldown. Log khởi tạo:
`bootstrap_waiting_for_catalog`, `bootstrap_no_relay` hoặc `bootstrap_candidate`.
Giữ nguyên named volumes khi deploy lại. Kiểm tra log Gluetun và IP Singapore
trước khi bật REDDIT_PROXY_ENABLED. Không fallback sang VN hoặc đường trực tiếp.
Manager tự phục hồi theo catalog SG khi tunnel unhealthy nhưng không tự
đổi relay chỉ vì nội dung bị từ chối hoặc sai GeoIP trong lúc tunnel vẫn healthy.

## 4. Chuyển bot hiện tại sang cấu hình VPN

Không tạo bot thứ hai dùng cùng token. Trong service telegram-bot **hiện tại**,
giữ nguyên project, token, branch chính (sau khi merge), volume, chỉnh Compose Path
từ `./compose.dokploy.yml` thành `./compose.dokploy.vpn.yml`. Thêm vào Environment:

```dotenv
TIKTOK_PROXY_ENABLED=true
TIKTOK_PROXY=http://vpngate:8888
# Bật sau khi SG gateway healthy và egress được kiểm tra:
REDDIT_PROXY_ENABLED=true
REDDIT_PROXY=http://vpngate-sg:8888
PROXY_TIMEOUT_SECONDS=15
# Khuyến nghị giới hạn các chat được dùng VPN (không giới hạn các tính năng khác):
# TIKTOK_PROXY_CHAT_IDS=123456789,-1001234567890
```

Nếu chưa đặt TIKTOK_PROXY_CHAT_IDS, mọi chat đang được bot phục vụ đều dùng VPN
cho TikTok. Reddit không dùng danh sách giới hạn chat riêng của TikTok. Thay ID ví dụ bằng ID thật nếu khai báo. Chat ngoài danh sách
vẫn dùng route direct. Timeout là socket timeout cho request, không phải tổng
thời gian tải video. Deadline riêng MEDIA_JOB_TIMEOUT_SECONDS (mặc định 1800 giây) áp dụng cho mỗi video tải và xử lý trong bot. Save rồi Deploy.

### Phương án SG trực tiếp cho VPS đã ở Singapore

Nếu phép kiểm tra trực tiếp từ container bot trả `loc=SG`, không cần relay
VPN Gate SG. Chọn rõ route này thay vì bật proxy SG:

```dotenv
REDDIT_PROXY_ENABLED=false
REDDIT_DIRECT_SG_ENABLED=true
TIKTOK_PROXY_ENABLED=true
TIKTOK_PROXY=http://vpngate:8888
```

Không bật đồng thời hai chế độ Reddit. Bot xác minh GeoIP trực tiếp SG trước
khi lấy bài Reddit, không dùng proxy môi trường cho yt-dlp, tải ảnh từ bot
thay vì gửi URL cho Telegram. Không tự fallback sang quốc gia khác. Nếu IP
không còn SG hoặc kiểm tra thất bại, bot báo route chưa sẵn sàng. Kiểm tra
GeoIP không đảm bảo Reddit cho phép truy cập: 403, login, private và các giới
hạn nền tảng vẫn được tôn trọng. Phương án này không đổi gateway VN.

### Khi Reddit từ chối tải (không dùng API)

Bot vẫn sử dụng yt-dlp cho nội dung nền tảng cho phép. Lỗi xác thực/403,
giới hạn và nội dung riêng tư không kích hoạt extractor thay thế hay đổi IP.
Với permalink Reddit hợp lệ, reply lỗi giữ lại link bài gốc và nói rõ chưa
tải media; không tính là upload thành công. Preview link Telegram chỉ được
cho phép khi lỗi media kỹ thuật không phải lỗi truy cập/giới hạn. Không
đảm bảo Telegram hiển thị preview. Các query nhạy cảm hoặc link không rõ
dạng không được gửi lại. Link gốc giúp người có quyền tự xem bài Reddit.

## 5. Kiểm tra

Các lệnh dưới đây chạy trên VPS, giả sử vẫn dùng tên container bot hiện tại.
Nếu tên khác, lấy tên bằng `docker ps`.

```bash
BOT=tele-view-app-telegrambot-l0ohku-bot-1
sudo docker exec "$BOT" /app/.venv/bin/python -c '
import urllib.request
url="https://www.cloudflare.com/cdn-cgi/trace"
for route, proxies in [("direct", {}), ("vpn", {"https":"http://vpngate:8888"})]:
    opener=urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    with opener.open(url, timeout=15) as r:
        print(route, " ".join(x for x in r.read().decode().splitlines() if x.startswith(("ip=","loc="))))
'
```

Direct phải vẫn là IP Oracle; VPN là IP của kết nối đã cấu hình.
Nếu cùng IP, dừng kiểm tra cấu hình gateway. Không dùng lệnh này để thử
thông tin tài khoản hay dữ liệu riêng.

Sau đó tải một video công khai do mình có quyền tải bằng probe:

```bash
sudo docker exec "$BOT" /app/.venv/bin/python -m tele_view.video_probe 'PUBLIC_TIKTOK_URL'
sudo docker logs --tail 100 "$BOT"
sudo docker stats --no-stream
```

Thay URL mẫu bằng URL thật. Probe tải/xử lý file tạm, không gửi Telegram.
Kỳ vọng JSON `route=vpn`, `status=video_ready`, size/duration/codec hợp lệ.
Sau đó gửi link vào chat được phép để kiểm tra upload thật. Test thêm một
YouTube Shorts và một nền tảng khác để kiểm tra không ảnh hưởng.
Log có route, stage, reason, upstream_status và thời gian; không log raw
extractor URL, cookie hoặc proxy credential.

## 6. Lỗi và rollback

| Triệu chứng | Xử lý |
|---|---|
| `external network not found` | Tạo network ở bước 2, kiểm tra đúng Docker daemon |
| `bind source path does not exist` | Kiểm tra file .ovpn thật, không tạo directory trùng tên |
| `/dev/net/tun` lỗi | Kiểm tra host TUN, không chạy container privileged |
| Gateway unhealthy / restart | Xem log TLS, OpenVPN, firewall, endpoint; không tắt kill switch |
| `route=direct` ngoài dự kiến | Kiểm tra Environment, chat ID, Compose path và redeploy |
| `proxy_unavailable` / network | Gateway chưa sẵn sàng hoặc mạng chậm; không fallback tự động |
| `tiktok_10231`, private, age, 403, 429 | Nền tảng chưa cung cấp nội dung; dừng request, mở link gốc |
| VPN offline lâu | Xem log manager; chờ cooldown; kiểm tra TLS/candidate, không xoay endpoint liên tục |

Rollback nhanh: đặt `TIKTOK_PROXY_ENABLED=false` và/hoặc `REDDIT_PROXY_ENABLED=false`, redeploy bot (nền tảng tương ứng quay về direct). Rollback hoàn toàn:
đổi compose path về `./compose.dokploy.yml`, redeploy **cùng app**, rồi Stop
gateway trong Dokploy. Không xóa named volume bot; không reset Swarm; không cần
mở TCP 8888 trong Oracle Security List.

Tài liệu: https://github.com/qdm12/gluetun-wiki/blob/main/setup/providers/custom.md ,
https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/http-proxy.md ,
https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/firewall.md ,
https://docs.docker.com/reference/compose-file/services/#gw_priority .

### Kiểm tra định tuyến theo nền tảng

Gửi lần lượt link Reddit công khai và TikTok công khai; log bot phải có:

```text
event=gateway.route_verified ... platform=reddit country=SG
event=gateway.route_verified ... platform=tiktok country=VN
```

Nếu gateway không đúng quốc gia, tìm `event=gateway.country_mismatch`; không
chuyển sang gateway còn lại. Kiểm tra seed, catalog và log IP của đúng app.
