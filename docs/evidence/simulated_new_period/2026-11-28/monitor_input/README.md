# Dữ liệu cho workflow báo động tháng 4 giả lập

- `april_sim_events.jsonl`: 967 dòng dự đoán giả lập, sinh bởi `scripts/kkbox_simulate_new_period.py` từ snapshot tháng 3 (mẫu 1/1000). Đã bỏ các dòng request vì độ trễ trong đó là giá trị đặt sẵn, không phải số đo.
- `features/`: 1.000 snapshot tháng 2 (mẫu 1/1000), chỉ giữ 12 feature. Không có mã thuê bao; `snapshot_key` là số thứ tự ngẫu nhiên.

Dữ liệu này chứng minh cơ chế báo động, không phải drift của khách hàng thật. Job đỏ là kết quả mong đợi.
