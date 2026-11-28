# Quyết định kiến trúc cloud cho pipeline KKBox

Ngày: 05/11/2026. Trạng thái: **đề xuất kỹ thuật để chủ dự án xem xét; chưa duyệt triển khai trả phí**. Xem [nhật ký bằng chứng](AZURE_EXECUTION_LOG_2026-11-05.md) và [rubric/demo plan](RUBRIC_DEMO_PLAN_2026-11-04.md).

## Mục tiêu phải chứng minh

1. Xử lý **thực tế** đủ 32 Parquet/7.522.254.856 byte nguồn trên Azure để tạo feature và dự đoán churn; lưu audit số file, byte, dòng, thời gian và output.
2. Có pipeline ETL, DVC remote, train/test full, MLflow, API/Web, đo đọc ghi, so local/cloud, chi phí và bằng chứng GitHub Actions. Đo độ trễ hai region nếu đủ quyền, thời gian và ngân sách; không thay bằng phép đo sai mục tiêu.
3. Duy trì phạm vi nhánh **Phân tích dữ liệu** của rubric; không đưa website bán hàng hoặc dashboard SaaS của hai nhánh khác vào phạm vi bắt buộc.

## Phương án ưu tiên

**Một Linux VM trên Azure chạy PySpark local mode + train + self-hosted runner + API demo ngắn hạn; Azure Blob là DVC remote.** Downloader hiện lấy dữ liệu từ Hugging Face vào disk VM; Spark đọc dữ liệu trên disk đó. Sau khi full run và xác minh, đẩy artifact cần version sang Blob bằng `dvc push`. Runner và workflow full đã có trong repo, nhưng chưa chạy trên Azure.

Lý do: tận dụng pipeline đã qua pilot, ít chuyển đổi nhất để lấy được bằng chứng full run và metrics đúng nhãn KKBox. VM là IaaS cloud thực, nhưng **một VM không phải Spark cluster phân tán**. Báo cáo phải mô tả chính xác điều đó. Không khẳng định hiệu năng cloud tốt hơn local trước khi đo cùng workload.

**Ứng viên cấu hình, chưa triển khai:** `D4as_v4`, 4 vCPU/16 GiB, 256 GiB Standard SSD LRS. Policy cho phép `malaysiawest`, `eastasia`, `indonesiacentral`, `uaenorth`, `japaneast`; **East Asia** có quota tổng 0/6, quota DASv4 0/4 và Portal hiển thị `D4as_v4` **0,264 USD/giờ VM**. Chưa chọn/validate SKU hoặc xác nhận capacity. East US từng hiển thị 0,192 USD/giờ nhưng bị `RequestDisallowedByAzure` chặn, nên không phải region khả thi. Ổ local tạm thời của SKU không thay cho managed disk lưu raw/feature; workflow yêu cầu ít nhất 30 GiB trống tại nơi checkout.

## Vì sao chưa chọn Azure Databricks làm pipeline chính

Databricks **vẫn dùng Apache Spark**, không phải thuật toán thay thế Spark. Classic compute cung cấp cụm compute trong cloud account và cần dự toán thêm phí dịch vụ, compute/storage/network; serverless không đòi người dùng tự cấp phát VM nhưng có giới hạn dịch vụ. Chuyển đổi lúc này cần thử lại đường ingest, DVC remote, Feast, MLflow, runner và API; chưa có bằng chứng rằng 32 file và full pipeline sẽ chạy được dưới hạn mức gói định dùng. Databricks là phương án tốt nếu rubric hoặc giảng viên yêu cầu **cluster phân tán/managed analytics**, hoặc nếu VM SKU phù hợp không khả dụng. Khi đó phải lập pilot, dự toán và bằng chứng riêng; không gọi code hiện tại là đã chạy Databricks.

Nguồn kỹ thuật: [Spark trong Azure Databricks](https://learn.microsoft.com/en-us/azure/databricks/spark/index), [classic compute](https://learn.microsoft.com/en-us/azure/databricks/compute/use-compute), [serverless compute](https://learn.microsoft.com/en-us/azure/databricks/compute/serverless), [giới hạn Free Edition](https://learn.microsoft.com/en-us/azure/databricks/getting-started/free-edition-limitations).

## Điều kiện trước khi triển khai

- Credit do chủ dự án báo: **73 USD**. Điều kiện đã chốt trước đây là ít nhất **75 USD** trước khi tạo resource trả phí, trần chi 50 USD, giữ 25 USD. Chưa đủ điều kiện hiện hành. Nếu chủ dự án sửa điều kiện, mức trần toán học để vẫn giữ 25 USD là **không quá 48 USD** từ số dư 73 USD, và vẫn phải có dự toán theo SKU/giờ thực tế.
- Kiểm tra **cùng một region** cho policy allowlist, quota tổng, quota family, SKU khả dụng và giá. Ảnh hiện có: Southeast Asia 0/6 nhưng B1ls bị chặn cho subscription; East US bị policy chặn dù DASv4 0/4. Chưa có region/VM được xác nhận đủ điều kiện.
- Trước full run, chốt kế hoạch disk (raw 7.52 GB cộng cache, shuffle, feature và model), số giờ bật VM, cách tắt/deallocate và lưu log/ảnh. Chi phí thực tế được đọc sau mỗi phiên.

## Bước chỉ đọc kế tiếp

Tại **East Asia** kiểm tra quota tổng và quota family `DASv4`, SKU `D4as_v4` có selectable không và giá disk/Blob. Nếu không khả thi, kiểm tra các region khác trong allowlist. Nếu không có region/SKU phù hợp, đánh giá lại compute serverless. Sau đó lập dự toán và mới trình quyết định tạo resource.
