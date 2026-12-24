# Camera + CSI Positioning V2 (local-only)

## Quick start (Ubuntu/Linux)

Chỉ một webcam USB cắm trực tiếp vào host; không RTSP, MediaMTX hay máy gửi camera từ xa. AI + backend chạy cục bộ trên một máy. **Không cần tài khoản camera, login, token người xem, cấu hình IP hoặc deploy Internet.**

Điều kiện: Linux + Docker Compose, Python 3, camera USB, dung lượng build đủ. Model YOLO được cung cấp tại host theo giấy phép phù hợp và không commit model weights. Nếu chưa có model, copy file yolo11n.pt đã được phê duyệt vào models/yolo11n.pt một lần.

Từ thư mục này:

```bash
bash start.sh
```

Script tự tạo cấu hình UID/GID, quyền video group, thư mục dữ liệu và secret nội bộ. Docker build và chạy ba service: `ai`, `csi`, `backend`. Nếu trước đó có chương trình khác đang giữ USB camera, dừng chương trình đó trước. Mặc định chọn /dev/video0, 1920x1080, CPU, port 28766. Nếu phần cứng khác, dùng `bash start.sh --video-device /dev/video1 --port 28766`.

Mở **http://127.0.0.1:28766/tracking** trên host. Giao diện tự kết nối và hiển thị hình ảnh, không có nút login. API cũng không cần token từ localhost.

```bash
python3 check.py
sudo docker compose --env-file runtime/compose.env logs --tail 40 ai csi backend
sudo docker compose --env-file runtime/compose.env ps
# Dừng khi không cần:
sudo docker compose --env-file runtime/compose.env stop
```

Nếu build GPU, chỉ thực hiện sau khi xác nhận NVIDIA Container Toolkit hoạt động:
```bash
python3 setup.py
sudo docker compose --env-file runtime/compose.env -f compose.yml -f compose.gpu.yml up -d --build
```

Đừng build khi mount lưu Docker bị mất hoặc disk không đủ. Không xóa volume, dữ liệu hay dùng docker system prune. Runtime và dữ liệu được giữ lại khi stop.

## Truy cập từ xa bằng SSH (không mở port LAN/Internet)

Nếu người vận hành cấp quyền SSH, có thể dùng mạng riêng/VPN của tổ chức để SSH vào host. Chuyển tiếp cổng từ máy đọc:

```bash
ssh -N -L 38766:127.0.0.1:28766 username@server
```

Thay username@server bằng thông tin được cấp riêng, không commit vào Git. Giữ phiên SSH mở rồi truy cập http://127.0.0.1:38766/tracking trên máy đọc. Tailscale chỉ hỗ trợ đường mạng tới host được cấp quyền; việc đăng nhập Tailscale/SSH là của hệ thống, không phải tài khoản camera.

Backend **chỉ publish 127.0.0.1**; không đổi port mapping thành 0.0.0.0, không forward lên Internet, không dùng reverse proxy công khai. Kiểm tra listen port trên host và firewall khi triển khai. Bất kỳ process/người dùng được phép trên localhost hoặc qua SSH tunnel đều có quyền đọc và sửa calibration. Chỉ cấp SSH theo quy định của nhóm. Host và Origin check giảm nguy cơ truy cập cross-origin từ trình duyệt nhưng không thay thế bảo mật OS/network. AI không publish port ra host và vẫn dùng secret nội bộ tự sinh.

## Kiến trúc
```text
USB /dev/videoN
        ↓
AI :8001 (private, trong Docker network)
Capture → YOLO + ByteTrack → Homography → SQLite
        ↓ HTTP nội bộ                        ESP32 × 2 → UDP :5005 → CSI AI :8002 (private)
Backend :28766 (host localhost) ← trạng thái/XY ───────────────────────────────────┤
Backend :8003 (private) → SQLite ← các lô gói CSI và XY ────────────────────────────┘
        ↓
Tracking web + JSON API + calibration
```
Backend không nạp YOLO/Torch/OpenCV và không mở USB. Đọc camera độc lập với suy luận, chỉ giữ frame mới nhất. /view trả JSON gồm ảnh JPEG và metadata/tọa độ cùng frame. Cơ chế long-poll chờ frame mới, phụ thuộc hiệu năng camera/CPU/GPU; không cam kết 30 FPS. Tự thử mở lại camera khi đọc thất bại. Nếu driver treo vô hạn, trạng thái stale; cần kiểm tra camera hoặc restart AI. Không phát hiện người hợp lệ thì records=[]; không giữ tọa độ cuối. Không lưu ảnh lịch sử.

## Bật dự đoán CSI và hợp nhất

Đặt model ONNX đã huấn luyện cho phòng tại `models/room.onnx` hoặc chọn file
khác bằng `--csi-model`. Model nhận tensor float32 `[1,6,100,47]`, trả một cặp
XY theo mét `[1,2]`, và khai báo `feature_version=lltf47-2board-amp-phase-detrended-v1`.
Không dùng model LoFi smoke. Nếu thiếu model, video và XY camera vẫn chạy;
dashboard báo thiếu model và không tạo tọa độ CSI thay thế.

Hai ESP32 (ID 1 và 2, cùng AP) gửi vào địa chỉ IPv4 LAN của máy thu, cổng đã
cấu hình trên board. Mặc định UDP chỉ bind loopback. Trên Linux, ví dụ:

```bash
bash start.sh --csi-bind-ip 192.168.1.20 --csi-port 5005 --csi-model room.onnx --shared-frame
```

Thay IP bằng địa chỉ LAN thực, giới hạn firewall UDP cho hai board và không
chạy bộ thu `capture` trên cùng IP/cổng.

### Ghi phiên CSI từ dashboard

- Mới khởi động: CSI chưa ghi dữ liệu và chưa dự đoán XY. Camera vẫn hoạt động độc lập.
- **Bắt đầu CSI**: backend mở phiên SQLite. CSI AI nhận UDP trực tiếp từ board, dự đoán từ dữ liệu của phiên mới rồi gửi các lô gói gốc, I/Q và điểm XY mới về backend. Không có model thì vẫn ghi gói thô, không tạo điểm giả.
- **Dừng CSI**: ghi nốt các gói đang chờ, đánh dấu thời điểm kết thúc, xóa kết quả CSI/hợp nhất trên dashboard và không ghi thêm gói. Đóng tab không tự dừng; bấm Dừng trước khi rời dashboard.

Compose lưu tại `results/csi.sqlite3`; launcher native mặc định lưu tại
`results_local/csi.sqlite3`. Bảng `sessions` chứa ID và thời gian bắt đầu/kết
thúc; bảng `packets` lưu gói thô, ID board, IP/cổng nguồn, `received_at_ns`
(lúc CSI AI nhận UDP), `ingested_at_ns` (lúc backend nhận lô) và `subcarrier_iq`
(BLOB cặp `imag,real` int8 theo thứ tự trên dây, NULL nếu không phân tích được).
Bảng `predictions` lưu `timestamp_ms` (cuối cửa sổ CSI), `ingested_at_ns`, `x_m`,
`y_m` theo cùng `session_id`. Dữ liệu phiên cũ được giữ; các cột mới của gói cũ
có thể là NULL. Bộ đếm lúc đang ghi bao
gồm gói đang chờ commit; khi Dừng thành công, các gói đã được commit. Không
có cơ chế tự xóa dữ liệu, nên kiểm tra dung lượng khi thu dài. Service khởi động
lại ở trạng thái dừng; mất điện có thể mất batch đang chờ và để phiên chưa có
`ended_at_ms`.

### Kiểm tra hai board

```bash
curl -fsS http://127.0.0.1:28766/api/csi/boards | python3 -m json.tool
```

`both_online: true` nghĩa là CSI AI đã nhận gói CSI hợp lệ từ cả board 1 và
board 2 trong 2 giây gần nhất. Xem `packets`, `usable_packets` (gói LLTF hợp
lệ từ AP đã kết nối), `last_seen_ms`, `last_usable_ms`, `age_ms`, `peer_ip` cho
từng board. Bộ đếm tính từ lúc service CSI khởi động, chạy cả khi chưa bấm
Bắt đầu và không đảm bảo model đã có đủ cửa sổ để dự đoán.

Chỉ dùng `--shared-frame` sau khi xác nhận hai nguồn cùng gốc A, hướng trục
X/Y, đơn vị mét và cùng người trong vùng theo dõi. Kiểm tra lại sau khi hiệu
chuẩn camera. Nếu chưa xác nhận, dashboard vẫn hiển thị XY riêng nhưng không
ghép hoặc đặt điểm CSI lên bản đồ camera. Backend chọn mẫu CSI gần nhất với
timestamp của frame camera (tối đa 150 ms), yêu cầu đúng một người được phát
hiện có XY hợp lệ trong ROI và cả hai điểm nằm trong vùng hiệu chuẩn. Mẫu hợp
nhất là trung bình 50/50 của hai XY; khoảng cách hiển thị là sai lệch giữa hai
điểm đầu vào, không phải sai số so với ground truth. Điểm CSI riêng là mẫu
mới nhất; mẫu dùng để hợp nhất có thể khác. Mất một nguồn hoặc lệch giờ thì
không xuất điểm hợp nhất. Timestamp CSI là cuối cửa sổ thu, không phải thời
điểm phơi sáng hay thời điểm có kết quả mô hình.

## Calibration và kiểm chứng
1. Treo camera cao và cố định, nhìn rõ mặt sàn và chân. Camera gần thẳng từ trên đầu có thể làm bbox đáy không phù hợp; phải đo sai số.
2. Đánh dấu bốn điểm **cùng mặt phẳng sàn**, đo A–B và A–D bằng mét. A=(0,0), B=(W,0), C=(W,D), D=(0,D); thống nhất với gốc/hướng CSI.
3. Mở web, bấm Vẽ lại ABCD, click đúng thứ tự A B C D, nhập W/D và lưu. Lưu không rebuild/restart; dữ liệu ở runtime/state. Nếu đổi vị trí, góc camera hoặc độ phân giải phải calibration lại.
4. Không calibration thì vẫn có ảnh nhưng không có tọa độ hợp lệ. Sau calibration, trạng thái vẫn là test cho đến khi kiểm chứng vật lý.
5. Đo ít nhất 9 vị trí độc lập trải đều ROI, đối chiếu sai số Euclidean, RMSE, P95 và valid coverage. Đảm bảo người thực hiện CSI là đối tượng trong ROI. Test đi/đứng, che khuất, không có người.
6. Thống nhất ngưỡng sai số, kiểm tra đồng hồ và độ trễ USB so với CSI. Thu một phiên 10 phút, giữ cùng calibration_id, source_epoch, đánh dấu khoảng thời gian UTC. Không gọi dữ liệu là ground truth đã xác minh trước khi đo sai số.

## API cho chương trình chạy trên cùng máy

Base URL: http://127.0.0.1:28766. Không Authorization header. Native local hoặc SSH tunnel thay cổng tương ứng.

| Method | Endpoint | Nội dung |
|---|---|---|
| GET | /health | trạng thái và tuổi frame |
| GET | /latest | tọa độ realtime |
| GET | /data?after_id=0&limit=1000 | lịch sử phiên AI, cursor |
| GET | /view?after_frame_id=-1 | JPEG base64 + records cùng frame |
| GET | /combined?after_frame_id=-1 | Dữ liệu cùng frame như /view, kèm `csi`, `fusion` và `recording` |
| GET | /api/csi/boards | Tín hiệu gần nhất và bộ đếm theo board, độc lập với camera và phiên ghi |
| POST | /recording | JSON `{"action":"start"}` hoặc `{"action":"stop"}`; trả trạng thái phiên ghi |
| GET | /tracking.jpg | JPEG overlay + metadata trong headers |
| GET | /raw.jpg | JPEG camera gốc |
| GET | /raw | JSON ảnh gốc + kích thước và source_epoch |
| GET | /tracking | Web tự kết nối, video + bản đồ |
| POST | /calibration | Lưu calibration từ localhost |

Ví dụ minh họa (không phải dữ liệu đo thật):

```json
{
  "status": "running",
  "camera_id": "usb01",
  "run_id": "20261223T080000_000000Z",
  "calibration_status": "test",
  "calibration_id": "example",
  "source_epoch": 1,
  "coordinate_unit": "meter",
  "frame_id": 120,
  "timestamp_ms": 1798012800000,
  "captured_at": "2026-12-23T08:00:00.000+00:00",
  "records": [
    {
      "sample_id": 18,
      "camera_id": "usb01",
      "frame_id": 120,
      "timestamp_ms": 1798012800000,
      "captured_at": "2026-12-23T08:00:00.000+00:00",
      "recorded_at_ms": 1798012800041,
      "track_id": 2,
      "x_m": 1.25,
      "y_m": 2.45,
      "calibration_id": "example",
      "source_epoch": 1
    }
  ],
  "frame_age_ms": 85
}
```

`captured_at` là ISO 8601 UTC tương thích PostgreSQL timestamptz, lấy từ timestamp_ms. Không dùng thời gian ghi database để nối thời gian. Khi không có người hợp lệ, status running + records=[]; GUI cần xóa điểm cũ. source_lost, starting, stale, model_error, uncalibrated hoặc calibration_mismatch cũng không trả vị trí hiện tại. Backend không kết nối được AI trả HTTP 503 với records=[]. Không dùng tọa độ cũ thay thế. Không dùng /data để hiển thị thay /latest.

Dùng /view để đồng bộ **ảnh và tọa độ trong cùng response**. Nếu unchanged=true, image_jpeg=null nhưng metadata vẫn có. Nếu run_id thay đổi, gửi after_frame_id=-1. Không dùng JPEG và /latest từ hai request độc lập như một cặp đồng bộ. /raw.jpg chỉ để xem nguồn, không cùng timestamp đảm bảo với /latest. V2 không giữ endpoint /tracking.mjpg và bỏ toàn bộ RTSP/HLS; consumer cũ cần chuyển sang /view hoặc /tracking.jpg.

Dùng (run_id,sample_id) làm định danh unique, reset after_id khi run_id đổi. source_epoch và calibration_id giúp tách phiên camera và cấu hình tọa độ. Track ID là ID ngắn hạn, không phải định danh người, có thể thay đổi và dùng lại qua epoch. /data là lịch sử phiên chạy AI hiện tại. DB những phiên cũ còn ở results/<run_id>/coordinates.sqlite3, kèm bảng calibrations để tra cấu hình. DB tăng dần; giám sát dung lượng, lưu trữ theo chính sách lưu trữ dữ liệu của đơn vị vận hành. Không lưu ảnh lịch sử.


## Native local Windows/Linux (không Docker)
Dùng Python venv riêng, cài dependency tương thích. Copy approved model vào models/yolo11n.pt. Không cần token hoặc thiết lập IP.
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r .\ai\requirements.txt
.\.venv\Scripts\python.exe -m pip install onnxruntime
.\.venv\Scripts\python.exe .\start_local.py --camera 0
```
Mở http://127.0.0.1:28766/tracking. Ctrl+C dừng các process. Nếu nhầm webcam, chọn `--camera 1`. Để nhận CSI từ board, thêm `--csi-bind-ip <IP-LAN> --csi-port 5005 --csi-model .\models\room.onnx` và chỉ thêm `--shared-frame` sau khi đã kiểm tra hệ tọa độ. Dùng `--no-csi` nếu chỉ xem camera hoặc cần để trống cổng UDP cho CLI `capture`.

### 3. Cải thiện định vị

Mặc định model detect yolo11n.pt và mode auto chọn đáy bbox, conf 0.45 (thay .25 bản cũ để hạn chế nhầm vật thể, có thể làm giảm recall; điều chỉnh theo test). ByteTrack giữ ID ngắn hạn. Box cắt cạnh ảnh bị loại trong mode bottom/center. Nếu dùng pose weights COCO 17 keypoints, mode auto chọn trung điểm hai mắt cá chân; mắt cá thiếu/độ tin cậy thấp bị loại, không tự fallback sang điểm bịa. Pose mode và center mode chưa được thử camera thật. Mode center là thử nghiệm cho góc overhead, không mặc định vì đầu/người nằm trên mặt phẳng khác sàn tạo sai số. Không có bộ lọc smoothing mặc định vì nó làm trễ dữ liệu so với CSI. Đo sai số trước khi đổi model hoặc smoothing. Config trong .env: MODEL_FILE, POSITION_MODE=auto|bottom|ankles|center, CONFIDENCE, CAMERA_WIDTH, CAMERA_HEIGHT, CAMERA_FPS, MAX_INFERENCE_FPS. Thay config yêu cầu recreate container. Nếu đổi resolution, calibration cũ bị từ chối.


### Kiểm thử source

```bash
PYTHONPATH=../.. python3 -m pytest tests -q
python3 -m compileall -q ai backend csi shared setup.py start_local.py check.py
node --check backend/app.js
bash -n start.sh
```

Các test mô phỏng bao gồm HTTP giữa các service, ảnh/tọa độ cùng frame, đặc trưng CSI, mất nguồn và điều kiện ghép. Kết quả mô phỏng không thay thế cho việc chạy Compose với webcam, hai ESP32 và model đã huấn luyện cho phòng.

Chỉ commit source và tài liệu. Không commit runtime/, results/, runtime_local/, results_local/, file model, calibration thực, .env, secret nội bộ, video hoặc dữ liệu cá nhân. Xác nhận giấy phép Ultralytics và model trước khi phân phối hoặc sử dụng thương mại.
