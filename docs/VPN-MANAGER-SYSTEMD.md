# VPN Manager — phương án systemd cũ (tùy chọn)

Chỉ dùng với `compose.vpn-gate.manual.yml`. Không dùng cùng phương án
[Dokploy hai service](VPN-MANAGER.md); ưu tiên phương án Dokploy cho cài mới.

Chạy ngoài container trên VPS Ubuntu bằng systemd timer. Chỉ quản lý
một gateway Gluetun đã được quản trị viên cấu hình. Không đổi bot, token,
Docker daemon, mạng host, Swarm hay các app khác; không truy cập Docker
socket từ container. Không sử dụng kết quả truy cập TikTok hoặc lỗi nội dung
để chọn endpoint. Chỉ dùng cho kết nối hợp pháp và nội dung được phép truy cập.

## Chính sách phục hồi

- Mỗi phút đọc Docker health của container đã chỉ định; healthy thì không
  gọi catalog, không restart. Container stopped/starting/missing không bị ép chạy.
- Ba lần unhealthy liên tiếp: lấy CSV từ HTTPS chính thức của VPN Gate.
  Chỉ chọn IP public IPv4 thuộc quốc gia cấu hình, ưu tiên Score rồi Uptime,
  loại IP hiện tại và IP đã thử trong 60 phút.
- Không chạy file tải từ Internet nguyên trạng: tạo lại cấu hình từ tập
  tùy chọn cho phép (remote, proto, crypto, inline PEM); bắt buộc kiểm tra
  chứng chỉ server và TLS >= 1.2. Không script, plugin, file path ngoài
  cấu hình hoặc tùy chọn tùy ý. Có thể từ chối relay cũ dù chúng xuất hiện
  trong catalog. CA relay do catalog cung cấp không phải bảo đảm relay
  đáng tin cậy; không chuyển cookie, token, dữ liệu nhạy cảm qua relay.
- Backup root-only, thay file bằng atomic rename, restart đúng container ID,
  chờ tối đa 100 giây cho Docker health và kiểm tra file mount thực tế.
- Nếu hết thời gian và vẫn unhealthy, có thể rollback về file trước đó đã
  được chính manager xác nhận healthy. File ban đầu được lưu cho admin,
  không tự khôi phục file cũ chưa được xác minh. Nếu Docker lỗi hoặc
  container bị thay đổi giữa chừng, manager dừng lần thử, giữ firewall và
  tiếp tục ở chu kỳ sau; không restart container thay thế.
- Tối thiểu 10 phút giữa các lần đổi cấu hình, kể cả catalog lỗi.
  Không có relay phù hợp thì giữ cấu hình và thử lại sau. Không tự
  chuyển sang quốc gia khác, không tắt firewall, không fallback direct.
- Systemd giới hạn CPU 20% của một core, RAM 128 MiB và thời gian 240 giây.
  Gateway hiện tại vẫn chịu giới hạn 0.5 CPU / 256 MiB và quota Docker chung.

VPN Gate là dịch vụ tình nguyện, không có SLA. Manager giúp tự phục hồi,
không bảo đảm kết nối 24/7, IP cố định hay tải thành công tất cả nội dung.

## Cài đặt sau khi merge

Kiểm tra container production và cấu hình:

```bash
sudo docker ps --filter label=com.docker.compose.service=vpngate \
  --format 'table {{.Names}}\t{{.Status}}'
sudo ls -ld /etc/teleview /etc/teleview/vpngate
sudo ls -l /etc/teleview/vpngate/custom.ovpn
```

Hai directory và file phải thuộc root, không cho group/other ghi, không
phải symlink. Gateway phải đang chạy, kể cả unhealthy, dùng Compose
VPN Gateway production từ repo. Không chạy installer từ nguồn chưa review.

Tải source về một directory riêng. Nếu đã clone trước đó, dùng git pull
sau khi kiểm tra đúng repo/branch thay vì clone đè.

```bash
git clone --branch main https://github.com/anhtuanleee/tele-view-app.git ~/teleview-manager-src
cd ~/teleview-manager-src
sudo bash ops/vpn-manager/install.sh tele-view-app-vpn-getway-xdvsbt-vpngate-1 VN
```

Thay tên container nếu Dokploy tạo tên khác. VN là lựa chọn quản trị viên
cho gateway hiện tại, có thể chọn quốc gia được phép khác khi cài.
Repo private: dùng phương thức GitHub đã cấu hình trên VPS, không đặt
token trong URL hoặc gửi token vào terminal log.

Không cần thêm VPN manager vào Dokploy, không redeploy bot, không publish port.
Timer tự bật lại sau reboot. Kiểm tra ngay một lần nếu cần:

```bash
sudo systemctl start teleview-vpn-manager.service
sudo systemctl list-timers teleview-vpn-manager.timer
sudo journalctl -u teleview-vpn-manager --since '15 min ago' --no-pager
sudo docker ps --filter label=com.docker.compose.service=vpngate \
  --format 'table {{.Names}}\t{{.Status}}'
```

Đọc log trực tiếp: `sudo journalctl -u teleview-vpn-manager -f`

| Event | Ý nghĩa |
|---|---|
| wait | Chưa đủ 3 lần lỗi hoặc đang cooldown |
| defer | Gateway chưa sẵn sàng hoặc đã thay đổi |
| relay_attempt | Thử cấu hình relay mới |
| recovered / verified_healthy | Docker healthy và mount đúng |
| relay_unhealthy | Relay mới chưa sẵn sàng trong thời gian kiểm tra |
| no_eligible_relay | Không có cấu hình phù hợp/đạt yêu cầu |
| rollback_to_previous_verified_config | Đã yêu cầu restart với config tốt trước đó (chờ kiểm tra lại) |
| manager_deferred | Lỗi thao tác/HTTPS/guard, xem trạng thái Docker và unit |

Để kiểm tra end-to-end, dùng test direct/VPN ở VPN-GATEWAY.md.
Chỉ xác nhận VPN hoạt động khi gateway healthy và request test đi đúng route.
Không dùng lỗi của nền tảng làm tín hiệu failover.

## Bảo trì / rollback

Trước khi redeploy gateway, sửa file config hoặc đổi tên container:

```bash
sudo systemctl disable --now teleview-vpn-manager.timer
sudo systemctl is-active teleview-vpn-manager.service
```

Nếu service đang activating/active, chờ hoàn thành (tối đa 240 giây);
không ngắt ngang một lần thay file. Sau khi bảo trì xong, nếu container name
hoặc country thay đổi, sửa `/etc/teleview/vpn-manager.env` bằng sudoedit,
kiểm tra lại bằng installer với đúng hai tham số, rồi enable timer.
Khi thay nhà cung cấp/country, lưu state cũ riêng, không dùng backup của
nhà cung cấp trước làm rollback cho kết nối mới.

Backup ban đầu: `/var/lib/teleview-vpn-manager/original.ovpn`.
Backup đã xác minh: `/var/lib/teleview-vpn-manager/last-good.ovpn`
(chỉ tồn tại sau lần phục hồi khỏe đầu tiên). State và backup không đưa lên Git.
Nếu cần khôi phục thủ công, review TLS và endpoint của file backup trước.
Chỉ thay config khi timer disabled và không còn service đang chạy; restart
đúng VPN gateway sau đó. Không dùng file cũ không xác minh.

Lỗi chứng chỉ/TLS liên tục: giữ kiểm tra TLS, chọn relay được xác minh
hoặc nhà cung cấp VPN có SLA. Không hạ yêu cầu TLS hoặc bỏ xác thực.
