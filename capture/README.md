# Thu và xử lý CSI (lấy từ `csi-room-sensing`)

| Thư mục | Nguồn | Ghi chú |
| --- | --- | --- |
| `../firmware/esp32-csi-node/` | Chép nguyên | Firmware ESP32-S3 (ESP-IDF 5.2). Bỏ `build/`, `sdkconfig` và các file `.bin` chứa NVS (có SSID và password thật) |
| `csi_capture/frame.py` | Port từ `src/esp32.rs` | Parser v1/v2 với luật kiểm tra giống bản gốc, chọn 47 tone LLTF, **có thêm phase** |
| `csi_capture/receiver.py` | Thay cho `main.rs::udp_receiver_task` và `radio_probe.rs` | Nhận UDP, gửi probe ngược, ghi `packets.jsonl` (cùng định dạng bản gốc), báo Hz từng board |
| `csi_capture/process.py` | Theo `localization_export.rs` và `ml/csi_localization/data.py` | Lọc gói từ AP, bỏ trùng hoặc đảo thứ tự, ghép 2 board trên cùng lưới thời gian host, cắt cửa sổ |
| `tests/test_frame.py` | Port test Rust | Dùng chung fixture `firmware/.../tests/v2_frame.hex` |

Để thu và lưu vào PostgreSQL bằng Docker, xem [hướng dẫn chính](../README.md).
Các lệnh bên dưới dùng để thu file và kiểm tra offline, không chạy cùng worker trên cùng cổng UDP.

## Dùng

### Thu dữ liệu cho định vị

Chạy từ thư mục gốc với môi trường `HT`. Tắt bộ thu khác nếu đang dùng UDP 5005.
Mỗi lệnh thu một lượt riêng, giữ `packets.jsonl` gốc và tự xuất
`csi_windows.npz` + `csi_windows.json` trong cùng thư mục:

```powershell
conda activate HT
python -m capture.csi_capture.pipeline --collect 120
```

Khi có tọa độ camera, chạy lại trên bản ghi đó (không cần thu CSI lại):

```powershell
python -m capture.csi_capture.pipeline --packets data/raw/csi-YYYYMMDD-HHMMSS/packets.jsonl --labels path/to/camera.csv
```

Camera CSV cần các cột `timestamp_unix_s,x_m,y_m`. Dùng thời điểm chụp trên
cùng đồng hồ với máy thu CSI, không dùng thời điểm chạy xong nhận dạng ảnh.
Với khung không thấy người, giữ timestamp và để trống `x_m,y_m` để không
nội suy xuyên qua đoạn mất dấu. Chỉ ghép nhãn gần cuối cửa sổ và không nội
suy giữa hai khung cách nhau quá 100 ms. Bước này xuất `xy_windows.npz` với
`x` kích thước `(N, 6, 100, 47)` và `y_xy_m` kích thước `(N, 2)`.

Mặc định, lấy một cửa sổ 1 giây mỗi 0,2 giây; mỗi board cần ít nhất 90% mốc
hợp lệ, tuổi mẫu tối đa 50 ms. Những mốc và sóng mang lỗi được điền 0 và có
cờ `sample_valid`, `tone_valid`, kèm `age_ms`. Có thể chạy lại với `--phase raw`
để so pha thô với pha đã khử lệch. Khi chia train/test, giữ nguyên từng lượt
thu ở một tập, không chia ngẫu nhiên các cửa sổ chồng lấn. File LoFi và mô
hình LoFi không dùng trực tiếp với đầu vào hai board này.

```
conda activate HT
set PYTHONPATH=capture

# Thu: in Hz từng board mỗi 5 s, ghi ra data/raw/csi-<time>/packets.jsonl
python -m csi_capture receive --port 5105 --record-dir data/raw

# Đo 60 s với probe 10 ms
python -m csi_capture receive --port 5105 --probe-ms 10 --duration-s 60

# Xem nhanh một bản ghi (cũng đọc được các bản ghi cũ của csi-room-sensing)
python -m csi_capture summarize path/to/packets.jsonl

# Test
python -m pytest capture/tests -q
```

Cổng UDP phải khớp `target_port` đã nạp vào board. Stack Docker hiện dùng 5005 mặc định.
Nếu chạy bộ thu CLI riêng, chỉ định cổng đã cấu hình trên board.

Trong Python:

```python
from csi_capture.process import load_packets, synchronized_grid, windows
streams, dropped = load_packets("packets.jsonl")            # {1: BoardStream, 2: BoardStream}
sync = synchronized_grid(streams, rate_hz=30)               # 2 board, cùng lưới thời gian host
for t_end, x in windows(sync, window_s=1.0, stride_s=0.1, rate_hz=30):
    ...  # x: (6, steps, 47) = mỗi board [log-amplitude, sin phase, cos phase]
```

## Khác bản gốc

### Kiểm tra pha và chất lượng cửa sổ CSI

Từ thư mục gốc, trong môi trường `HT`:

```powershell
python -m capture.csi_capture.diagnose data/raw/csi-20261207-153348/packets.jsonl --tones-csv data/raw/csi-20261207-153348/tone_quality.csv
```

Lệnh đo độ nhảy pha giữa các gói cách nhau tối đa 20 ms, tỷ lệ I/Q bằng 0
theo từng sóng mang con và tỷ lệ cửa sổ 1 giây đủ dữ liệu từ cả hai board
(lưới 100 Hz, bước 0,1 giây). Giới hạn tuổi mẫu là thời gian cho phép dùng lại
gói gần nhất. Tăng giới hạn giữ được nhiều cửa sổ hơn, nhưng không tạo thêm gói mới.
Trên bản ghi này, giới hạn 50 ms giữ được 37% cửa sổ; 100 ms giữ được 78%.
Đây là kiểm tra chất lượng tín hiệu, không phải phép đo sai số tọa độ.

- **Phase được giữ lại.** Bản gốc bỏ phase, chỉ dùng amplitude. Thí nghiệm trên LoFi cho
  thấy amplitude đơn thuần không học được vị trí, còn phase thì học được.
- Phase được làm sạch: bỏ thành phần tuyến tính theo tone ở mỗi gói (độ lệch thời điểm
  lấy mẫu và pha chung), rồi lấy sin/cos. **Chưa kiểm chứng** cách này trên dữ liệu ESP32.
- Tốc độ lấy mẫu lại là tham số. Bản gốc cố định 20 Hz.
