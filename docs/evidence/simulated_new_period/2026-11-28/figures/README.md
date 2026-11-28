# Ảnh minh chứng: vòng vận hành với kỳ giả lập (28/11/2026)

Nguồn: lần chạy `scripts/kkbox_simulate_new_period.py`. Ảnh 01–03 vẽ bằng `scripts/kkbox_demo_figures.py` từ chính các file JSON trong thư mục cha. Ảnh 04–05 là ảnh chụp MLflow UI mở trên `mlflow.db` của lần chạy đó.

| Ảnh | Chứng minh |
|---|---|
| `01_drift_psi_by_feature.png` | Lưu lượng tháng 4 giả lập (967 lượt) lệch so với kỳ mốc 2017-02: 5/12 đặc trưng vượt ngưỡng PSI 0,2 |
| `02_monitor_alert.png` | `monitor.py` trả `alerts` drift, `retrain_recommended: true`, thoát mã 1, nên job GitHub Actions thất bại và GitHub gửi email |
| `03_gate_champion_vs_candidate.png` | Gate chấm champion v1 (0,724) và ứng viên (0,860) trên cùng validation 2017-04-sim, ứng viên thắng |
| `04_mlflow_registry_versions.png` | MLflow registry: Version 2 mang alias `champion`, tag `promotion_reason` của v1 và v2 |
| `05_mlflow_version2_promotion_tags.png` | Chi tiết Version 2: alias `champion`, `promotion: promoted`, `promotion_reason: candidate_meets_champion`, ngưỡng đi kèm model |

Giới hạn cần nói khi trình bày: 2017-04-sim và 2017-05-sim được tạo từ snapshot tháng 3 thật (mẫu 1/1000) với hành vi và nhãn giả lập theo quy tắc. Ảnh chứng minh cơ chế drift, báo động, gate, MLflow, không phải chất lượng model thật. Số trên slide kết quả model vẫn lấy từ lần chạy full.

Bản dành cho slide (không có tiêu đề lớn và chú thích, vì slide đã có): `slide_01_drift.png`, `slide_02_monitor.png`, `slide_03_gate.png`, và `slide_04_mlflow_versions.png` (ảnh 04 cắt riêng bảng version cho dễ đọc khi chiếu). Đang dùng ở trang Canva 35 và 36.
