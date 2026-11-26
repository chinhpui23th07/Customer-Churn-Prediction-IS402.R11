# KKBox full run trên Azure, 07/11/2026

Các JSON và SVG trong thư mục này được trích nguyên vẹn từ gói bằng chứng `kkbox_full_evidence_2026-11-07.tar.gz` tải từ VM `east` (East Asia). SHA-256 gói: `D75B06D2409E372EF70620D85562E99A6D2B4F16713A55EACC0F9B262F562D2B`. Bản gốc và log terminal lưu riêng trong `docs/evidence_local/azure/` (Git ignore). Đây là báo cáo tổng hợp và biểu đồ, không chứa Parquet nguồn, bản ghi khách hàng, model hoặc secret.

| Chặng | Kết quả đã ghi trong báo cáo |
| --- | --- |
| Nguồn | 32 Parquet, 7.522.254.856 byte; revision `a0f48c28e392e9a60d4d6fc62f1bbf3d848277d3` |
| PySpark ETL | Full cohort, 992.931 snapshot tháng 02 và 970.960 snapshot tháng 03; 645,853 giây; output Parquet 89.867.728 byte |
| Train/test | XGBoost thắng Logistic Regression theo validation PR-AUC (0,559366 so với 0,389956); test tháng 03 PR-AUC 0,563823, ROC-AUC 0,841735, F1 0,564655; MLflow `KKBoxChurn` version 1 |
| Feast | 1.963.891 snapshot keys duy nhất; ghi 1.963.891 dòng online; kiểm tra lookup 12 feature và 1 historical row |
| Drift | So sánh mẫu 100.000 snapshot mỗi tháng; cờ PSI cho `txn_count_30d` (0,512958) và `paid_amount_30d` (0,267032) |

Giới hạn: Spark chạy local mode trên **một VM**, không phải cụm phân tán. Drift là so sánh hai kỳ lịch sử, chưa phải monitor production. Các hình SVG thuộc kết quả full, không dùng kết quả pilot làm kết luận cuối. Chưa có bằng chứng DVC push/pull trên Blob, API/Web cloud, runner hoặc chi phí thực tế trong bộ này.
