# VPN Manager — cùng Compose app trên Dokploy

[Sơ đồ kiến trúc, luồng tải video và tự phục hồi VPN](ARCHITECTURE.md)

Một app VPN Gateway, hai service. Không clone repo thủ công, không dùng systemd,
không mount Docker socket, không cấp NET_ADMIN hay privileged cho manager.
Chỉ sử dụng cho kết nối được phép và nội dung được phép truy cập. Manager chỉ
phản ứng với sức khỏe tunnel, không phản ứng với lỗi TikTok, đăng nhập, tuổi,
403, 429 hoặc lỗi truy cập nội dung.

## Nâng cấp gateway đang có (Oracle ARM64)

1. Merge PR; mở Dokploy → Projects → Tele View App → VPN Gateway hiện tại
   (ví dụ app `tele-view-app-vpn-getway-xdvsbt`).
2. General: Branch `main`; Compose Path `./compose.vpn-gate.yml`;
   Compose Type Docker Compose, không Stack. Giữ nguyên tên app, proxy network
   `teleview-proxy`, thông tin đăng nhập VPN đã có. Không tạo app mới.
3. Environment (không bắt buộc, đây là mặc định):
   ```dotenv
   VPN_MANAGER_ENABLED=true
   VPN_MANAGER_COUNTRY=VN
   VPN_MANAGER_WEB_FALLBACK=true
   ```
   Có thể đặt `GLUETUN_IMAGE=qmcgaw/gluetun:v3.41.3` nếu đây là phiên bản
   đã kiểm tra tương thích của gateway hiện tại; mặc định giữ image v3 như trước.
4. Save → Deploy. Kiểm tra tab Deployments (hai image build), Containers
   (`vpngate` và `vpn-manager`), Logs. Dừng nếu có lỗi build, seed, TUN hoặc TLS.
   Không bật public port/domain, không restart bot.
5. Log manager `event=seed_initialized` (lần đầu), `event=manager_ready`.
   Gateway có thể chưa healthy nếu relay cũ bị hỏng; đợi ba lần kiểm tra
   unhealthy liên tiếp rồi xem log phục hồi. Khi healthy, gửi nội dung công khai
   được phép vào bot để kiểm tra end-to-end.

**Điều kiện sẵn có:** Docker Engine / Compose, network `teleview-proxy`,
TUN, file seed root-owned `/etc/teleview/vpngate/custom.ovpn` (file đã mount
trong gateway hiện tại). File host chỉ được đọc để khởi tạo volume trống.
Không sửa hay ghi đè file host, không phải thay file thủ công khi relay lỗi.
Nếu chưa có seed trong một VPS mới, tạo bằng phương án cài ban đầu trong
[VPN-GATEWAY.md](VPN-GATEWAY.md); bản này không tự tạo quyền truy cập ngoài
cấu hình VPN đã có. Nếu đã cài timer systemd ở bản cũ, disable và chờ service
cũ hoàn thành trước khi chuyển (không cần thao tác nếu chưa cài):
`sudo systemctl disable --now teleview-vpn-manager.timer`.

### Khởi tạo gateway SG

Compose SG (`compose.vpn-gate.sg.yml`) đặt `VPN_MANAGER_AUTO_BOOTSTRAP=true`
và country SG. Không cần bind mount file seed host. Volume hiện có được giữ
nguyên; volume mới chỉ nhận cấu hình từ catalog đúng country, qua bộ lọc và
sàng lọc TCP như recovery. Khi chưa có relay phù hợp, supervisor chờ config
(không mở proxy), manager thử lại sau cooldown. Nếu tắt manager khi volume
SG trống thì gateway tiếp tục chờ. Chỉ bật Reddit proxy sau khi xác nhận
gateway healthy và IP ở Singapore; không đảm bảo catalog luôn có relay SG.
Gateway VN vẫn dùng seed host như trên.

## Kiến trúc

```text
Telegram Bot --> teleview-proxy --> vpngate (Gluetun + supervisor)
                                      |                  |
                         vpn-config (read-only)   vpn-health (write)
                                      |                  |
                         vpn-manager (separate direct egress network)
                                      |
                         vpn-state (backups + cooldown)
                                      |
                         official HTTPS CSV + web list (VPN Gate)
```

- Manager không kết nối vào network proxy, không nhận token/cookie của bot.
- Gateway chỉ đọc volume config; mỗi lần start copy config sang snapshot
  riêng rồi chạy Gluetun. Supervisor ghi status + SHA-256 snapshot + timestamp
  vào volume health qua thao tác atomic; manager chỉ đọc.
- Supervisor kiểm tra health nội bộ Gluetun mỗi 5 giây, với grace period
  45 giây khi khởi động. Khi config thay đổi, supervisor dừng Gluetun và
  thoát container; Docker restart policy `unless-stopped` khởi động lại
  gateway. Không gọi Docker API; healthcheck gốc của image còn nguyên.
- Manager kiểm tra marker mỗi 15 giây. Chỉ marker mới (<=30 giây) và đúng
  hash snapshot mới được dùng. Ba lần unhealthy liên tiếp mới gọi catalog.
  Marker stale, stopped, starting hoặc sai hash thì không thay config.
- Chỉ chọn public IPv4 trong country được cấu hình, ưu tiên Score/Uptime,
  loại endpoint hiện tại (IP + port + protocol) và endpoint đã thử trong
  15 phút, không loại cả relay khi còn transport khác. Fetch HTTPS trực tiếp có giới
  hạn. Cấu hình từ catalog được tái tạo theo allowlist; TLS server verification
  và TLS >=1.2 bắt buộc. Không chấp nhận script/plugin/đường dẫn tùy ý.
  CA do relay công bố không đảm bảo relay đáng tin cậy.
- Cooldown 90 giây giữa lần thay config thực tế, kể cả khi khởi động lại.
  Tra lại catalog tối thiểu cách nhau 60 giây; catalog rỗng/lỗi không làm
  reset cooldown đổi config. Với relay TCP, thử kết nối trực tiếp tối đa 15
  endpoint mỗi lượt, timeout 3 giây/lần; bỏ qua TCP unreachable 5 phút,
  không ghi config hay restart gateway vì probe thất bại. UDP không thể
  xác nhận bằng TCP probe nên vẫn thử tunnel thông thường. TCP OK không
  bảo đảm TLS hay VPN healthy; không thay đổi yêu cầu xác minh chứng chỉ.
  Candidate có grace tối thiểu 120 giây kể từ lúc áp dụng và đủ ba lỗi mới
  được thay tiếp. Không tự rollback về last-good vì relay đó có thể vừa mất
  kết nối. Giữ nguyên backup last-good; khi thay config, endpoint đang lỗi
  được cập nhật cooldown 15 phút để tránh quay lại quá sớm.
- Khi CSV không có candidate dùng được và web fallback không tìm được relay,
  thử cache CSV tối đa 16 config, TTL 30 phút kể từ lúc nhìn thấy trong CSV.
  Cache lưu atomic trong vpn-state (0600), chỉ dùng cùng country và kiểm tra
  lại allowlist/TLS, endpoint cooldown và TCP preflight. Cache không chứng minh
  relay còn online; không dùng config hết hạn hay sửa giao thức/cổng.
- Nếu Gluetun process thoát ngay vì config lỗi, supervisor vẫn báo unhealthy
  để manager có thể thay candidate; không còn proxy phục vụ. Nếu toàn bộ
  container bị dừng, marker hết hạn và manager không can thiệp.
- Gateway: 0.5 CPU / 256 MiB. Manager: 0.2 CPU / 128 MiB, cap_drop ALL,
  read-only rootfs. Cả hai tiếp tục nằm trong quota Docker chung trên VPS.

VPN Gate là relay tình nguyện, có thể offline, không có SLA 24/7. Nếu không có
relay đáp ứng kiểm tra TLS, manager giữ fail-closed và thử lại sau cooldown.
Seed ban đầu được giữ nguyên theo cấu hình admin đã sử dụng; review TLS của
seed riêng. Không hạ yêu cầu TLS khi tải cấu hình mới.

## Nâng cấp từ bản tạo proto tcp4-client/udp4

Gluetun có thể từ chối `network protocol not supported: tcp4-client` khi parse
file custom trước khi OpenVPN chạy. Bản sửa chỉ xuất `proto tcp` hoặc
`proto udp` (endpoint vẫn là IPv4). Nếu volume đang giữ candidate do manager
cũ tạo và hash trùng state pending, manager mới tự sửa đúng dòng proto,
cập nhật hash và giữ TLS, endpoint, backup, cooldown. Không xóa volume, không
sửa seed host; chỉ Deploy lại app VPN Gateway. Log dự kiến
`event=protocol_migrated proto=tcp` hoặc `proto=udp`. Nếu relay vẫn offline,
manager tiếp tục chính sách failover thông thường; không bỏ xác minh TLS.

## Quan sát và bảo trì trong Dokploy

| Log manager | Ý nghĩa |
|---|---|
| seed_initialized | Đã copy seed vào volume, chỉ một lần |
| manager_ready | Manager đã chạy |
| bootstrap_waiting_for_catalog | SG volume trống, đang chờ cấu hình |
| bootstrap_no_relay | Chưa tìm được relay SG phù hợp, sẽ thử lại |
| bootstrap_candidate | Đã ghi candidate ban đầu, chờ xác nhận healthy |
| wait | Chờ đủ lỗi hoặc cooldown |
| relay_attempt | Đã ghi cấu hình mới; gateway sẽ tự restart |
| recovered | Marker healthy đúng hash config |
| no_eligible_relay | Không có relay đạt yêu cầu |
| tcp_relay_unreachable | TCP connect thất bại; không thay cấu hình |
| no_reachable_relay | Không có candidate qua sàng lọc TCP trong lượt này |
| wait catalog_cooldown | Chờ tra lại catalog (60 giây) |
| wait candidate_grace | Chờ candidate có thời gian kết nối (120 giây) |
| catalog_csv_summary | Tổng số dòng, đúng country, bị từ chối, bị loại, hợp lệ |
| catalog_web_summary | Số dòng có link, đúng country và endpoint parser nhận diện |
| catalog_result source=cache | Số config cache còn hợp lệ / đủ điều kiện |
| defer | Health chưa sẵn sàng, stale hoặc đang restart |
| manager_start_failed / manager_deferred | Kiểm tra quyền seed/volume, kết nối/catalog |

Gateway log `event=config_changed restarting_gateway` là restart dự kiến.
Dokploy có thể hiển thị gateway unhealthy vài phút trong quá trình thử.
Manager không tự kết luận video tải được chỉ vì VPN healthy.

Muốn tạm dừng tự thay config: Environment `VPN_MANAGER_ENABLED=false`,
Save/Deploy. Manager VN vẫn seed nếu volume trống; SG chờ nếu chưa có config. Gateway giữ config hiện tại.
Nếu cần quay về gateway trước đây: đổi Compose Path sang
`./compose.vpn-gate.manual.yml`, Save/Deploy **cùng app**. Cấu hình host cũ
không bị sửa và bản manual đọc lại file đó; kiểm tra file này vẫn phù hợp.
Không xóa named volumes (config/state lưu config và backup). Khi chuyển về
managed, existing named volume tiếp tục được sử dụng; seed cũ không ghi đè nó.
Không cần xóa Docker network hoặc reset Swarm.

Ba named volume do Compose quản lý: `vpn-config`, `vpn-health`, `vpn-state`.
Backup `original.ovpn`, `last-good.ovpn` và state JSON nằm trong vpn-state.
Không đưa các file cấu hình hay backup vào GitHub; nếu cần thay seed thủ công
sau khi đã có volume, dừng manager/gateway, backup trước và xử lý theo runbook,
không xóa volume đang sử dụng. Thay VN chỉ có hiệu lực cho những lần failover
tiếp theo, không ngắt tunnel đang healthy.

Phương án systemd cũ vẫn nằm trong [VPN-MANAGER-SYSTEMD.md](VPN-MANAGER-SYSTEMD.md)
dành riêng cho compose.vpn-gate.manual.yml, không dùng song song.


## Dự phòng danh sách chính thức và OpenVPN TCP/UDP

**Không phải nhà cung cấp thứ hai.** VPN Gate cung cấp CSV và trang web chính
thức; một relay có thể công bố cả TCP và UDP với file riêng, trong khi CSV
chỉ chứa một cấu hình cho một dòng. Nếu CSV lỗi, không có cấu hình đủ điều
kiện hoặc mọi TCP endpoint được kiểm tra đều không kết nối được, manager
có thể tra thêm trang chính thức `https://www.vpngate.net/en/`.

- Mặc định bật với country VN. Để tắt ngay qua Dokploy, đặt
  `VPN_MANAGER_WEB_FALLBACK=false` và Deploy lại VPN Gateway.
- Chỉ đọc các dòng có tên nước Việt Nam rõ ràng, IP public xuất hiện trong
  cùng dòng và link OpenVPN hợp lệ. Chỉ tải từ origin HTTPS cố định của
  VPN Gate; không đi theo redirect hoặc URL nguồn ngoài.
- Mỗi lượt tải tối đa 3 cấu hình công bố, xoay vị trí bắt đầu ở các lượt sau
  để không kẹt mãi ở những file đầu không hợp lệ. Tổng TCP probe giữa hai
  nguồn và cache vẫn tối đa 15. Không đoán cổng và không sửa TCP thành UDP.
- File tải về phải trùng IP, cổng, giao thức đã công bố và vượt qua bộ lọc
  hiện có (TLS server, TLS >= 1.2, không script/plugin). Không dùng thông tin
  đăng nhập khác, không cần gia hạn tài khoản. Không tự chuyển sang nước khác.
- Không xoá volume/đổi seed, không thêm service, không thay CPU/RAM, không
  thay giới hạn VPS. Lịch sử IP cũ có thể thử transport khác sau cooldown;
  các lượt mới lưu theo endpoint.
- HTML không phải API ổn định; khi trang thay đổi cấu trúc, parser bỏ qua
  dữ liệu không nhận diện được. Khi không có relay Việt Nam thật sự hoạt động,
  gateway vẫn không thể phục hồi; không mở trực tiếp ra ngoài VPN.
- Gluetun hiện chỉ hỗ trợ OpenVPN/WireGuard. Chưa tích hợp SoftEther
  hay VPN.lat: chưa xác minh client/config chính thức phù hợp với gateway
  headless và yêu cầu kiểm tra chứng chỉ/kill switch. Không dùng API không
  được công bố, proxy công cộng ngẫu nhiên hoặc VPN miễn phí hết hạn.

### Log kiểm tra

```bash
sudo docker logs --tail 100 tele-view-app-vpn-getway-xdvsbt-vpn-manager-1
sudo docker ps --filter name=tele-view-app-vpn-getway-xdvsbt --format 'table {{.Names}}\t{{.Status}}'
```

- `event=catalog_csv_summary ... total=N matching=M invalid=K`: phân biệt CSV
  không có relay đúng country với config bị bộ lọc loại.
- `event=catalog_result source=csv ... eligible=M valid=N excluded=K`: CSV
  được đọc, số config hợp lệ trước/sau loại endpoint.
- `event=catalog_web_summary ... linked_rows=N matching=M published=K`: số
  dòng parser nhận diện, giúp chẩn đoán khi web không có endpoint.
- `event=catalog_result source=cache ...`: số relay cache còn phù hợp; cache
  chỉ là dữ liệu đã được kiểm tra cú pháp, không phải VPN đã xác minh healthy.
- `event=catalog_fallback source=official_web`: chuyển sang trang chính thức.
- `event=catalog_result source=official_web ... published=N eligible=M`:
  số endpoint công bố và số endpoint đủ điều kiện trước khi tải file.
- `event=web_config_rejected`: file không đúng quy tắc; không ghi vào gateway.
- `event=relay_attempt`, sau đó `event=recovered`: thử cấu hình và tunnel
  healthy theo heartbeats của gateway; vẫn cần xác minh IP đầu ra qua proxy.
- `event=no_reachable_relay`: chưa có cấu hình có thể thử, tiếp tục chờ
  cooldown. Không phải lỗi bot và không nên restart toàn bộ Docker.

Các test offline mô phỏng HTML/link theo định dạng VPN Gate công bố,
không xác nhận relay hiện đang sống hay đảm bảo HTML không đổi.

## Theo dõi lịch sử VPN và lỗi tải theo job

Không cần service mới hoặc biến môi trường mới. Sau khi cập nhật, deploy lại
cả VPN Gateway (gateway + manager) và telegram-bot; giữ nguyên các named volume.

### VPN: thời điểm đổi IP và lý do

```bash
sudo docker logs --timestamps --since 24h tele-view-app-vpn-getway-xdvsbt-vpngate-1 2>&1 | grep -E 'event=(vpn\.ip_observed|vpn\.ip_changed|vpn\.health_changed|config_changed)|TLS Error|Initialization Sequence Completed'
sudo docker logs --timestamps --since 24h tele-view-app-vpn-getway-xdvsbt-vpn-manager-1 2>&1 | grep -E 'event=(relay_attempt|recovered|rollback_to_previous_verified_config|no_reachable_relay|catalog_failed|no_eligible_relay)'
```

- `vpn.ip_observed`: IP IPv4 đầu ra do Gluetun ghi nhận; không có IP trước đó
  hoặc cùng IP với lần ghi nhận trước.
- `vpn.ip_changed old_ip=... new_ip=...`: IP khác lần quan sát trước.
- `vpn.health_changed`: trạng thái VPN thay đổi, kèm lý do healthcheck hoặc
  tiến trình thoát; xem lỗi OpenVPN cùng thời điểm để tìm nguyên nhân sâu hơn.
- `relay_attempt`: lý do đổi relay, số lần unhealthy, endpoint, nguồn CSV/web,
  hash cấu hình trước và sau.
- `recovered`: cấu hình được manager xác nhận healthy, không đảm bảo TikTok
  có thể cung cấp mọi video.

IP được đọc từ file public-IP Gluetun hiện có, chỉ lúc gateway healthy.
Không phát sinh request kiểm tra IP mới. Lưu IPv4 gần nhất trong volume
vpn-health, không lưu video hay nội dung request. Thời điểm log là lúc
quan sát, không phải chính xác lúc IP đổi; không xác nhận IP của từng request.
Nếu Gluetun không cập nhật file hoặc không có IPv4 hợp lệ thì sẽ không có
quan sát mới. Docker timestamps dùng UTC (+7 giờ để ra giờ Việt Nam).

### Video: phân tích theo job ID

```bash
sudo docker logs --since 24h tele-view-app-telegrambot-l0ohku-bot-1 2>&1 | grep -E 'event=(extract\.failed|download\.failed|job\.failed|upload\.complete)'
sudo docker logs --since 24h tele-view-app-telegrambot-l0ohku-bot-1 2>&1 | grep 'job=YOUR_JOB_ID'
```

Ví dụ minh họa (không phải log production): `reason=unsupported
detail=unsupported_url extractor=generic target_kind=tiktok_homepage
warning_detail=generic_fallback` nghĩa là extractor generic không hỗ trợ
trang chủ TikTok mà nó nhận được; đây không phải bằng chứng video gốc không
được hỗ trợ. `detail=timeout`, `connection_failed`, `proxy_connect_failed`,
`challenge_failed`, `upstream_status` hoặc `unclassified` giúp phân biệt các
triệu chứng; không suy diễn mã lỗi thành nguyên nhân chắc chắn.
`input_kind` phân biệt link TikTok dạng short/video/photo/homepage;
`target_kind` là dạng URL xuất hiện trong lỗi unsupported, không ghi URL thật.
Các nhãn là danh sách cố định; không ghi exception gốc, URL, token, cookie hay
ID tài khoản. Không đổi hành vi tải, giới hạn, failover hay quyền truy cập
chỉ vì video báo lỗi.
