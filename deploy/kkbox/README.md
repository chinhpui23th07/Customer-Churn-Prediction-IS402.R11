# KKBox API/Web trên Azure VM

Triển khai FastAPI và `/demo` trên VM `east` (East Asia). Uvicorn chỉ nghe `127.0.0.1:8000`; Caddy nhận HTTP/HTTPS tại hostname `kkboxchurnuit26.eastasia.cloudapp.azure.com` và chuyển tiếp tới Uvicorn. Azure NSG chỉ cần mở TCP 80 và 443 cho Web, không mở port 8000. Caddy cấp HTTPS tự động khi DNS trỏ đúng VM và hai cổng công khai tới Caddy.

## Điều kiện trước khi cài

- Full model/MLflow tại `/home/azureuser/churn/data/kkbox_models` và `/home/azureuser/churn/mlruns`; Feast online store tại `/home/azureuser/churn/data/kkbox_feast`.
- Python venv `/home/azureuser/churn/.venv` đã cài `requirements-kkbox-azure.txt`.
- Azure Public IP `east-ip` có DNS label/FQDN như trong `Caddyfile`.
- Azure NSG `east-nsg` cho phép inbound TCP 80,443; SSH 22 chỉ dành cho quản trị. Không tạo rule cho 8000.
- Dừng Uvicorn chạy thủ công trên port 8000 trước khi bật systemd.

## Cài trên VM

Chép thư mục `deploy/kkbox` từ workspace Windows lên `/home/azureuser/churn/deploy/kkbox` hoặc lấy commit mới bằng Git. Sau khi dừng Uvicorn thủ công, chạy trong SSH Ubuntu:

```bash
bash deploy/kkbox/install_vm.sh
```

Script tạo cả hai khóa ngẫu nhiên trong `/etc/kkbox/api.env` nếu chưa có: `KKBOX_API_KEY` (dùng cho demo dự đoán `/v1/predictions*` và `/v1/features`) và `KKBOX_ADMIN_API_KEY` (chỉ dùng cho quản trị `POST /v1/model/reload`; demo key sẽ nhận `401`). Script cài Caddy từ apt, khởi động lại `kkbox-api` và chờ `/ready` trả `status=ready`. Nó không in key ra terminal và không thay key khi chạy lại. Không đưa `/etc/kkbox/api.env` vào Git, báo cáo, ảnh hoặc chat. Nếu cần nhập mã vào Web demo, xem trực tiếp trên VM bằng `sudo cat /etc/kkbox/api.env`; che mã trong ảnh. Khi thay key, sửa file đó và `sudo systemctl restart kkbox-api`.

## Xác minh

```bash
sudo systemctl status kkbox-api --no-pager
sudo systemctl status caddy --no-pager
curl -fsS http://127.0.0.1:8000/ready
curl -fsS https://kkboxchurnuit26.eastasia.cloudapp.azure.com/ready
```

Health phải trả `status=ready`, `mode=full`, `model_version=1`. Browser mở `https://kkboxchurnuit26.eastasia.cloudapp.azure.com/demo`; Web gọi API cùng origin. Chỉ dùng mã subscriber giả danh để demo lịch sử với cutoff `2017-01-31` hoặc `2017-02-28`; không trình bày như dự đoán khách hàng hiện tại.

VM deallocated sẽ ngắt API/Web; khi start lại, systemd tự khởi động service. Đĩa và một số tài nguyên mạng vẫn có thể tính phí khi VM deallocated. Kiểm tra HTTPS/health sau mỗi lần start.

## Báo cáo drift

Nút **Báo cáo drift** trong web dự đoán mở trang **/demo/drift**. Trang hiển thị thống kê tổng hợp của hai kỳ lịch sử, biểu đồ cho hai đặc trưng giao dịch và kết quả test tháng 3 của model ghi trong báo cáo. Nút **Mở EvidentlyAI** mở báo cáo HTML của Evidently cùng hai mẫu đầu vào.

Workflow deploy tạo báo cáo từ Parquet, audit ETL và báo cáo model full đã có trên VM trước khi cập nhật dịch vụ. Workflow full cũng xuất hai tệp báo cáo trong artifact GitHub Actions.

Để tạo lại báo cáo từ kết quả full có sẵn trên VM, chạy từ checkout chứa mã tạo báo cáo và các đầu ra của pipeline:

```bash
cd ~/churn
.venv/bin/python -m venv .venv-kkbox-drift
.venv-kkbox-drift/bin/python -m pip install -r requirements-kkbox-drift.txt
DO_NOT_TRACK=1 .venv-kkbox-drift/bin/python -m src.kkbox.drift_web_report --require-full
```

FastAPI đọc các tệp đã tạo trong **data/kkbox_processed/drift_web**. Dùng biến môi trường **KKBOX_DRIFT_REPORT_DIR** để chỉ thư mục khác khi chạy thử.
