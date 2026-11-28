# Theo dõi chi phí Azure sau khi tắt VM — 12/11/2026

Ảnh Cost analysis do chủ dự án cung cấp cho tháng 11/2026 hiển thị **Actual cost 5,62 USD**, forecast **10,06 USD**, nhóm chi phí: **Storage 3,31 USD**, **Virtual Machines 1,73 USD**, **Virtual Network 0,58 USD**, Bandwidth <0,01 USD. Biểu đồ theo ngày cho thấy sau ngày 08/11 mức tăng xấp xỉ **0,76 USD/ngày**. Đây là số Azure đã ghi nhận tại thời điểm chụp, không phải hóa đơn cuối cùng.

Ảnh gốc (Git-ignored): `docs/evidence_local/azure/2026-11-12_cost_daily_private.png`, 73.099 byte, SHA-256 `6D846B6E088164CE714F71490E575C5E2ECCE217D2E8CCDD89FFCAA59FB70F64`.

## Giải thích có giới hạn

- VM ở trạng thái **Stopped (deallocated)** không bị tính compute, nhưng managed disk và tài nguyên mạng vẫn có thể phát sinh phí. Chưa có ảnh trạng thái VM ngày 12/11 nên **chưa xác nhận** đã deallocate đúng.
- VM có OS disk Standard SSD **256 GiB**. Managed disk được tính theo dung lượng **đã cấp phát**, không chỉ theo số byte đang dùng. Tỷ trọng Storage 3,31 USD và các ngày ~0,76 USD phù hợp với giả thuyết disk là nguồn tăng chính, nhưng ảnh đang nhóm theo *service*, chưa tách disk với Blob theo từng ngày.
- Virtual Machines 1,73 USD là số **lũy kế** trong tháng, có thể gồm giờ chạy trước khi tắt hoặc dữ liệu tính phí đến trễ. Không thể suy từ tổng này rằng VM tiếp tục chạy mỗi ngày sau 08/11.
- Ảnh này hiển thị `Budget: None`, nhưng phạm vi Cost analysis ở ảnh bị cắt; [ảnh Budget ngày 08/11](AZURE_EXECUTION_LOG_2026-11-08.md) đã chứng minh Budget 10 USD tại scope `east_group`. Không suy ra Budget đã mất từ nhãn trong view hiện tại. Budget chỉ cảnh báo, không tự dừng resource.

## Kiểm chứng tiếp theo

1. Chụp VM `east` → Overview → Status; cần thấy **Stopped (deallocated)**.
2. Mở Cost analysis ở scope `east_group`, chọn **Cost by resource**, dạng bảng, granularity **Daily**. Ghi riêng OS disk, public IP, Blob, VM cho các ngày sau 08/11 để xác định nguồn 0,76 USD/ngày.
3. Trước khi xóa disk/VM để ngừng phí lưu trữ, kiểm kê dữ liệu chỉ còn trên disk. DVC remote Blob đã đồng bộ các output được chọn, nhưng Feast online SQLite và MLflow DB không được DVC push tự động; cần sao lưu/kiểm tra khả năng phục hồi chúng và chấp nhận web demo ngừng hoạt động.

Nguồn Azure: [VM states and billing](https://learn.microsoft.com/azure/virtual-machines/states-billing), [managed disk billing](https://learn.microsoft.com/en-us/azure/virtual-machines/disks-types), [Cost Management data latency](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/understand-cost-mgt-data).
