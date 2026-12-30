# Kiến trúc TeleView App trên Dokploy

Tài liệu này mô tả profile VPN tùy chọn đang sử dụng trên VPS Oracle ARM64:
hai Compose application trong project **Tele View App**, gồm bốn service.
Không phải toàn bộ các container của Dokploy hoặc tất cả project trên VPS.

> Xem sơ đồ Mermaid trực tiếp trên GitHub. Xem hướng dẫn vận hành tại
> [VPN-MANAGER.md](VPN-MANAGER.md), [VPN-GATEWAY.md](VPN-GATEWAY.md)
> và [DEPLOY-DOKPLOY.md](DEPLOY-DOKPLOY.md).

## 1. Sơ đồ kiến trúc và kết nối giữa các service

```mermaid
flowchart TD
    User["Telegram user"] <-->|"Link / kết quả"| TG["Telegram API"]

    subgraph VPS["Oracle VPS ARM64 — Docker / Dokploy"]
        subgraph Project["Project: Tele View App"]
            subgraph BotApp["Compose application: telegram-bot"]
                Bot["bot — Python / Aiogram"]
                Media["yt-dlp / FFmpeg"]
                Provider["bgutil-provider :4416"]
                Data[("teleview-data: dữ liệu và file tạm")]
                Bot -->|"Job xử lý"| Media
                Media -->|"YouTube PO token"| Provider
                Media <-->|"File tạm"| Data
            end

            ProxyNet["Docker network: teleview-proxy"]

            subgraph VPNApp["Compose application: vpn-gateway"]
                Gateway["vpngate — Gluetun / OpenVPN :8888"]
                Manager["vpn-manager"]
                Config[("vpn-config: custom.ovpn")]
                Heartbeat[("vpn-health: status + SHA-256 + timestamp")]
                State[("vpn-state: cooldown / backup / lịch sử")]

                Gateway -->|"Ghi heartbeat"| Heartbeat
                Heartbeat -->|"Đọc trạng thái"| Manager
                Manager -->|"Ghi cấu hình atomic"| Config
                Config -->|"Chỉ đọc; snapshot lúc start"| Gateway
                Manager <-->|"State / last-good"| State
            end

            Media -->|"Video TikTok khi proxy được bật và áp dụng cho chat"| ProxyNet
            ProxyNet -->|"HTTP proxy nội bộ"| Gateway
        end
        DefaultEgress["Internet trực tiếp của VPS"]
        ManagerEgress["Docker network: manager-egress"]
        Other["Dokploy / các project khác"]
        Bot <--> DefaultEgress
        Media -->|"Kết nối mặc định ngoài route VPN"| DefaultEgress
        Manager --> ManagerEgress
        Other <--> DefaultEgress
    end

    DefaultEgress <--> TG
    DefaultEgress <--> Platforms["YouTube / Instagram / nền tảng khác"]
    Gateway <-->|"Tunnel VPN"| Relay["VPN Gate relay tại Việt Nam"]
    Relay <--> TikTok["TikTok"]
    ManagerEgress <-->|"HTTPS trực tiếp"| Catalog["VPN Gate CSV / trang web chính thức"]

    classDef app fill:#DCEBFA,stroke:#31689F,color:#142B43
    classDef vpn fill:#DDF3E3,stroke:#348353,color:#19452A
    classDef storage fill:#F2EAFB,stroke:#8A63B1,color:#3B2554
    class Bot,Media,Provider app
    class Gateway,Manager,ProxyNet vpn
    class Data,Config,Heartbeat,State storage
```

- `bot` tham gia network mặc định của Compose và network dùng chung
  `teleview-proxy`; gateway mặc định của bot vẫn là kết nối trực tiếp.
- `bgutil-provider` nằm trên network mặc định của ứng dụng bot.
- `vpngate` cung cấp HTTP proxy: `http://vpngate:8888` qua network nội bộ;
  không publish proxy ra host hoặc Internet trong Compose.
- `vpn-manager` dùng network egress riêng, không chứa bot token, không tham gia
  network proxy, không mount Docker socket và không có quyền NET_ADMIN.
- `vpn-config` được manager ghi và gateway chỉ đọc; `vpn-health` có hướng ngược
  lại. `vpn-state` chỉ được manager sử dụng.
- Tên Compose application thực tế trên Dokploy có thể có hậu tố tự sinh. Tên
  project/service, IP đầu ra và domain không cần hard-code vào source.

## 2. Luồng xử lý video Telegram

```mermaid
flowchart TD
    Start["Nhận link từ Telegram"] --> Validate{"Link được hỗ trợ và job đủ điều kiện?"}
    Validate -->|"Không"| Stop["Bỏ qua hoặc trả lỗi phù hợp"]
    Validate -->|"Có"| Queue["Hàng đợi: một job active"]
    Queue --> Platform{"Video TikTok có cấu hình proxy áp dụng?"}
    Platform -->|"Có"| ProxyCheck{"VPN proxy sẵn sàng?"}
    ProxyCheck -->|"Không"| Error["Báo VPN chưa sẵn sàng / lỗi mạng"]
    ProxyCheck -->|"Có"| VPN["Dùng vpngate:8888"]
    Platform -->|"Không"| Direct["Luồng tải mặc định"]
    VPN --> Extract["yt-dlp: lấy metadata / format"]
    Direct --> Extract
    Extract --> Allowed{"Video hợp lệ, không livestream, tối đa 900 giây?"}
    Allowed -->|"Không"| Reject["Từ chối hoặc xử lý theo loại nội dung"]
    Allowed -->|"Có"| Download["Tải file vào thư mục tạm"]
    Download --> Process["FFmpeg: remux / chuyển mã khi cần"]
    Process --> Size{"Video đạt giới hạn upload?"}
    Size -->|"Không"| Reject
    Size -->|"Có"| Send["Gửi video qua Telegram API"]
    Send --> Cleanup["Dọn thư mục tạm"]
    Reject --> Cleanup
```

Sơ đồ tập trung vào **video**; bot cũng có nhánh metadata, text, ảnh và album
khác tùy nền tảng. Với route VPN đã chọn, lỗi proxy không phải lý do để
tự chuyển lần tải đó sang IP trực tiếp. Bot không tự yêu cầu đổi IP vì
lỗi nội dung, đăng nhập hay giới hạn truy cập.

## 3. Luồng tự phục hồi VPN

```mermaid
flowchart TD
    Tick["Manager kiểm tra mỗi 15 giây"] --> Fresh{"Heartbeat mới và đúng hash config?"}
    Fresh -->|"Không"| Wait["Không can thiệp / đợi lần kiểm tra sau"]
    Fresh -->|"Có"| Healthy{"Trạng thái gateway?"}
    Healthy -->|"Healthy"| Good["Giữ kết nối; ghi last-good nếu candidate đã xác minh"]
    Healthy -->|"Starting / stopping"| Wait
    Healthy -->|"Unhealthy"| Failures{"Đủ 3 lần lỗi liên tiếp?"}
    Failures -->|"Chưa"| Wait
    Failures -->|"Đủ"| Grace{"Đã hết grace nếu đang thử candidate?"}
    Grace -->|"Chưa"| Wait
    Grace -->|"Rồi"| Cooldown{"Đã hết cooldown?"}
    Cooldown -->|"Chưa"| Wait
    Cooldown -->|"Rồi"| CSV["Đọc VPN Gate CSV; lọc country và endpoint"]
    CSV --> Eligible{"Có candidate hợp lệ / có thể thử?"}
    Eligible -->|"Không"| WebEnabled{"VN và web fallback bật?"}
    WebEnabled -->|"Có"| Website["Đọc VPN Gate website; tải tối đa 3 config công bố"]
    WebEnabled -->|"Không"| Cache["Đọc cache CSV còn hạn, cùng country"]
    Website --> Valid{"Config hợp lệ và có thể thử?"}
    Valid -->|"Không"| Cache
    Cache --> Cached{"Có config hợp lệ / có thể thử?"}
    Cached -->|"Không"| Wait
    Cached -->|"Có"| Recheck
    Eligible -->|"Có"| Recheck
    Valid -->|"Có"| Recheck{"Gateway vẫn unhealthy và config không đổi?"}
    Recheck -->|"Không"| Wait
    Recheck -->|"Có"| Write["Ghi candidate atomically vào vpn-config"]
    Write --> Reload["Supervisor phát hiện đổi SHA-256"]
    Reload --> Restart["Dừng tiến trình Gluetun; Docker restart policy khởi động lại"]
    Restart --> Monitor["Heartbeat theo snapshot mới"]
    Monitor --> Tick
    Wait --> Tick
    Good --> Tick
```

### Các mốc cấu hình đang dùng

| Tham số | Giá trị |
|---|---:|
| Chu kỳ heartbeat Gateway | 5 giây |
| Chu kỳ Manager | 15 giây |
| Tuổi heartbeat tối đa | 30 giây |
| Số lần unhealthy liên tiếp | 3 |
| Grace khởi động Gateway | 45 giây |
| Cooldown đổi config thực tế | 90 giây |
| Grace tối thiểu của candidate | 120 giây |
| Khoảng cách tối thiểu giữa các lần tra catalog | 60 giây |
| Cache CSV | 16 config / TTL 30 phút |
| Tạm loại endpoint đã thử | 900 giây |
| Tạm loại TCP probe thất bại | 300 giây |
| TCP probe timeout / số probe mỗi lượt | 3 giây / tối đa 15 |
| Config web tải mỗi lượt | Tối đa 3 |
| Country mặc định | `VN` |

CSV và website là **hai đường tra cứu của cùng nhà cung cấp VPN Gate**,
không phải hai nhà cung cấp độc lập. UDP được thử tunnel thực tế, vì TCP
preflight không chứng minh kết nối UDP. Candidate từ nguồn công khai phải đi
qua bộ lọc config; không chấp nhận chỉ thị script/plugin và không hạ yêu cầu
xác minh TLS. Nếu không có relay đủ điều kiện, manager đợi và thử lại,
không tự mở route tải VPN trực tiếp. Không tự rollback về last-good;
backup vẫn được giữ và endpoint vừa thất bại được cập nhật cooldown.

`healthy` là trạng thái healthcheck của gateway, không tự chứng minh
IP exit thuộc Việt Nam hoặc video được gửi lên Telegram. Cần kiểm tra riêng
qua proxy và end-to-end. Không có SLA 24/7 cho relay tình nguyện.

### Luồng cập nhật config giữa hai service

```mermaid
sequenceDiagram
    participant G as vpngate (supervisor)
    participant H as vpn-health
    participant M as vpn-manager
    participant C as vpn-config
    participant V as VPN Gate

    loop Theo dõi bình thường
        G->>H: Healthy + hash snapshot + timestamp
        M->>H: Đọc heartbeat
    end
    Note over G: Tunnel gặp sự cố
    G->>H: Unhealthy
    loop Ba lần kiểm tra lỗi liên tiếp
        M->>H: Xác nhận heartbeat
    end
    M->>V: Tra CSV và fallback website nếu cần
    alt Có candidate hợp lệ, còn unhealthy
        V-->>M: Config OpenVPN công bố
        M->>C: Lưu candidate atomically
        G->>C: Phát hiện hash thay đổi
        Note over G: Dừng Gluetun; restart policy khởi động lại container
        G->>C: Copy config mới vào snapshot
        G->>H: Starting / Healthy hoặc Unhealthy
        M->>H: Xác minh hash và trạng thái mới
    else Không có relay phù hợp
        Note over M: Giữ nguyên config; đợi cooldown rồi thử lại
    end
```

## 4. Phân bổ tài nguyên

| Service | CPU limit | Memory limit |
|---|---:|---:|
| `bot` | 1.25 CPU | 1024 MiB |
| `bgutil-provider` | 0.50 CPU | 512 MiB |
| `vpngate` | 0.50 CPU | 256 MiB |
| `vpn-manager` | 0.20 CPU | 128 MiB |
| Tổng hạn mức từng container | 2.45 CPU | 1920 MiB |

Các số này đọc từ Compose, không phải mức tiêu thụ thực tế. VPS Oracle đang
dùng 2 OCPU / khoảng 6 GiB RAM theo cấu hình triển khai của người vận hành;
hạn mức tổng CPU 150% của Docker (nếu đã cấu hình bằng host cgroup) là thiết
lập riêng trên VPS, không được tạo hoặc đảm bảo bởi repo này.

`MAX_JOBS=1`, `MAX_VIDEO_SECONDS=900`, `FFMPEG_THREADS=1`,
`CACHE_TTL_SECONDS=0` trong profile Dokploy. File video dùng thư mục tạm,
không lưu nội dung video trong SQLite.

## 5. Mapping source và cách kiểm tra

| Thành phần | File |
|---|---|
| Bot + bgutil, profile VPN tùy chọn | [compose.dokploy.vpn.yml](../compose.dokploy.vpn.yml) |
| Bot + bgutil, profile direct | [compose.dokploy.yml](../compose.dokploy.yml) |
| VPN Gateway + Manager | [compose.vpn-gate.yml](../compose.vpn-gate.yml) |
| Điều phối / hàng đợi / gửi Telegram | [src/tele_view/__init__.py](../src/tele_view/__init__.py) |
| Tải và xử lý video | [src/tele_view/video.py](../src/tele_view/video.py) |
| Manager recovery | [container_manager.py](../ops/vpn-manager/container_manager.py) |
| CSV / config validation | [manager.py](../ops/vpn-manager/manager.py) |
| Web fallback | [web_catalog.py](../ops/vpn-manager/web_catalog.py) |
| Gateway supervisor | [gateway-supervisor.sh](../ops/vpn-manager/gateway-supervisor.sh) |
| Vận hành / khôi phục | [VPN-MANAGER.md](VPN-MANAGER.md) |

Check-list kiểm thử sự cố trong môi trường có thể chấp nhận gián đoạn:

- [ ] Ghi nhận health, IP exit qua proxy và config hash trước khi test.
- [ ] Mô phỏng lỗi riêng tiến trình VPN trong cửa sổ bảo trì có cách phục hồi.
- [ ] Không dừng toàn bộ Docker hoặc xóa volume. Nếu quản trị viên chủ động stop
  cả gateway container, manager sẽ tôn trọng heartbeat hết hạn.
- [ ] Kiểm tra log `catalog_result`, `catalog_fallback` (khi cần),
  `relay_attempt`, `recovered` hoặc thông báo không có relay.
- [ ] Xác minh lại IP exit Việt Nam qua proxy, sau đó thử gửi video công khai
  được phép truy cập vào Telegram.
- [ ] Nếu không khôi phục, đọc log và theo runbook; không giả định
  `healthy` hay một lần probe thành công là đã kiểm thử xong failover.

Tài liệu dựa trên cấu hình và source trong repository; sơ đồ không phải
kết quả kiểm tra live network hoặc cam kết tunnel luôn phục hồi.
