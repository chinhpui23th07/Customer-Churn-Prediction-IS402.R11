# Chạy pipeline KKBox public-m12

## Trạng thái đã kiểm chứng ngày 03/11/2026

- Manifest `docs/experiments/kkbox_parquet_manifest.json` đọc footer của **32/32 file**, 7,522,254,856 byte, 442,211,685 dòng; revision nguồn `a0f48c28e392e9a60d4d6fc62f1bbf3d848277d3`.
- Nhãn chính thức: tháng 02 có 992,931 khách hàng (63,471 churn); tháng 03 có 970,960 khách hàng (87,330 churn). Không trùng khóa trong từng kỳ.
- Pilot tải **6/32 file, 885,659,602 byte**. PySpark chạy 1/1000 cohort: 1,000 snapshot tháng 02, 967 tháng 03; 12 feature, không trùng snapshot. Model/MLflow, Feast online SQLite, API và `/demo` đã được thử trên pilot. Đây chưa là kết quả xử lý >4 GB thực tế.
- `az account show` thấy subscription **Azure for Students** đang Enabled. Ngày 04/11 đã có ảnh số dư credit và tra giá niêm yết Southeast Asia; quota Compute/SKU chưa xác nhận. Chưa tạo tài nguyên trả phí. Xem [kịch bản rubric và bằng chứng](RUBRIC_DEMO_PLAN_2026-11-04.md).

## Chạy pilot lại

Trong repo, dùng Python 3.11 và môi trường riêng. Trên Ubuntu/Linux, đặt `PYTHONPATH=.` và Java 17 hoặc 21 cho Spark. Khi Python hệ thống khác phiên bản venv (VM Azure Ubuntu 24.04 có hệ thống 3.12, venv 3.11), **activate venv và trỏ Spark worker cùng phiên bản với driver** trước test hoặc `dvc repro`:

```sh
cd ~/churn
source .venv/bin/activate
export PYSPARK_PYTHON="$(command -v python)"
export PYSPARK_DRIVER_PYTHON="$(command -v python)"
export SPARK_LOCAL_IP=127.0.0.1 PYTHONPATH=.
python --version
```

Môi trường Windows cần Hadoop native để đọc cây Parquet bằng Spark; pilot ở đây đã chạy trên Ubuntu WSL.

```sh
python scripts/inspect_kkbox_source.py
python scripts/download_kkbox.py --scope pilot --report docs/experiments/kkbox_pilot_download_report.json
python scripts/validate_kkbox_labels.py
PYTHONPATH=. python -m src.kkbox.run_etl --sample-modulus 1000 --shuffle-partitions 4 --output data/kkbox_processed/pilot_features --audit docs/experiments/kkbox_pilot_etl_audit.json
PYTHONPATH=. python -m src.kkbox.train --features data/kkbox_processed/pilot_features --etl-audit docs/experiments/kkbox_pilot_etl_audit.json --mode pilot --report docs/experiments/kkbox_pilot_model_report.json
PYTHONPATH=. python -m src.kkbox.prepare_feast --features data/kkbox_processed/pilot_features --report docs/experiments/kkbox_feast_pilot_report.json

PYTHONPATH=. python -m src.kkbox.drift --features data/kkbox_processed/pilot_features --audit docs/experiments/kkbox_pilot_etl_audit.json --report docs/experiments/kkbox_pilot_drift_report.json
```

Pilot model **không** được đăng ký alias `champion`. Để thử API cục bộ, đặt `KKBOX_ALLOW_PILOT=1` và `KKBOX_API_KEY` bằng secret riêng, sau đó chạy `uvicorn src.kkbox.api:app --host 127.0.0.1 --port 8000`. Trang demo ở `/demo`; không ghi API key vào source hoặc screenshot.

Trên Windows, chạy `powershell -File scripts/run_kkbox_tests.ps1` để kiểm tra KKBox. Script tự dùng JDK từ `java.exe` đang chạy (tránh `JAVA_HOME` cũ trỏ tới thư mục không tồn tại), đặt Python venv và loopback cho Spark. `-SkipSpark` chỉ chạy API, integrity, figure và Web. Nếu sandbox chặn socket loopback, test Spark cần chạy trong terminal Windows có quyền cho Python/JVM giao tiếp nội bộ; pilot ETL đọc Parquet thực vẫn nên chạy trên Linux/WSL.

Giao diện KKBox mới là `/demo` của `src.kkbox.api`, tải CSS/JS từ `/demo/assets/`. Giao diện ChurnGuard ở `src/web/` và Dockerfile gốc thuộc pipeline Kaggle cũ, không dùng làm ảnh/chứng cứ KKBox. Trang demo có ô nhập API key chỉ dành cho demo nội bộ; trước khi mở công khai cần chốt cơ chế xác thực phù hợp, không đưa khóa cố định vào JavaScript.

Ba chế độ mới trong mã local (chưa coi là đã triển khai cloud cho đến khi kiểm tra HTTPS): **Nhập feature** gọi `POST /v1/predictions/manual` với đúng 12 feature KKBox, đây là kịch bản giả định và không tra cứu khách hàng; **CSV hàng loạt** gọi `POST /v1/predictions/batch` với tối đa 100 dòng `subscriber_key,as_of_date`, từng dòng tra snapshot và dự đoán; **Tra Feature Store** gọi `POST /v1/features` rồi `POST /v1/predictions` để hiện giá trị feature và kết quả. Các endpoint yêu cầu `x-api-key`, giữ `subscriber_key` dạng chuỗi. Không dùng các ô Age/Gender/Support Calls của mẫu churn viễn thông vì model KKBox không được train trên các trường đó.

Để tìm một ID có snapshot cho demo local, chạy `python scripts/kkbox_pick_demo_key.py --cutoff 2017-02-28` trên máy giữ dữ liệu pilot. Khi đã có full feature, thêm `--features data/kkbox_processed/features`. Chỉ dùng kết quả trong demo riêng, không commit khóa hoặc ảnh chụp hiển thị khóa. Để xem thử bố cục các hình báo cáo từ pilot, chạy `python scripts/kkbox_make_figures.py --etl-audit docs/experiments/kkbox_pilot_etl_audit.json --model-report docs/experiments/kkbox_pilot_model_report.json --drift-report docs/experiments/kkbox_pilot_drift_report.json --output-dir scratch/kkbox_figures_preview --allow-pilot`; hình có watermark và không phải bằng chứng cuối. Full train mới sẽ ghi điểm PR curve vào model report.

## Chạy toàn bộ trên Azure sau khi xác nhận chi phí

Giữ trần chi 50 USD và dự phòng 25 USD **chỉ khi số dư credit thực tế còn ít nhất 75 USD**. Ảnh ngày 04/11 cho thấy điều kiện này chưa đạt; dừng trước khi tạo tài nguyên trả phí cho tới khi chủ dự án quyết định lại hoặc số dư tăng. Trước khi chạy, kiểm tra quota, giá VM/Blob/egress theo region, ghi thời gian dự kiến và đặt cảnh báo chi phí. Tắt/deallocate VM ngay sau phiên xử lý. Azure Budget chỉ cảnh báo, không phải khóa cứng.

```sh
python scripts/download_kkbox.py --scope full
PYTHONPATH=. python -m src.kkbox.run_etl --sample-modulus 1 --master 'local[4]' --driver-memory 4g --shuffle-partitions 32
PYTHONPATH=. python -m src.kkbox.train --mode full
PYTHONPATH=. python -m src.kkbox.prepare_feast

PYTHONPATH=. python -m src.kkbox.drift --require-full
```

Lệnh ETL full từ chối chạy nếu thiếu file hoặc đường dẫn/byte/số dòng/schema không khớp manifest. Chỉ `--mode full` mới đăng ký model MLflow và gán alias `champion`. Các stage DVC tương ứng là `kkbox_download_full`, `kkbox_etl_full`, `kkbox_train_full`, `kkbox_feast_full`, `kkbox_drift_full`; pipeline Kaggle legacy vẫn còn trong cùng `dvc.yaml`, vì vậy gọi stage KKBox cụ thể khi chạy.

### Xem Spark Web UI trên VM

Lệnh ETL chạy trong terminal/tmux nhưng Spark 3.5.7 mặc định vẫn mở Web UI ở port **4040** trong lúc ứng dụng còn chạy. Cấu hình `spark.ui.showConsoleProgress=false` chỉ tắt progress bar của terminal, không tắt Web UI. Trên Windows mở **PowerShell thứ hai** (giữ SSH/tmux ETL đang chạy), tạo SSH tunnel `ssh -N -i "C:\Users\Admin\Downloads\east_key.pem" -L 4040:127.0.0.1:4040 azureuser@<VM_PUBLIC_IP>`, rồi mở `http://127.0.0.1:4040` trên trình duyệt local. Nếu không mở được, trên VM kiểm tra port thực tế bằng `ss -ltn | grep ':404'` (Spark có thể chọn 4041). Không mở NSG inbound port 4040 ra Internet. Chụp các tab **Jobs, Stages, SQL, Executors** khi job còn chạy; UI mặc định biến mất khi ứng dụng kết thúc nếu chưa bật Spark event log/History Server. [Spark 3.5.7 monitoring](https://spark.apache.org/docs/3.5.7/monitoring.html).

API full lấy model từ alias MLflow `KKBoxChurn@champion`, cùng ngưỡng dự đoán/rủi ro được gắn vào model version. Sau khi đổi alias để rollback, gọi `POST /v1/model/reload` với `x-api-key` bằng **mã admin riêng** `KKBOX_ADMIN_API_KEY` (thêm vào `/etc/kkbox/api.env`, không dùng mã demo) để nạp phiên bản mới; thiếu biến này thì endpoint trả 503 và chỉ còn cách `sudo systemctl restart kkbox-api`. Endpoint này không xuất hiện trong Swagger công khai.

### Vòng vận hành sau deploy (gate, log, giám sát, retrain, rollback)

1. **Gate champion/challenger** (`src/kkbox/train.py`). Ở `--mode full`, model `champion` hiện tại được chấm lại trên cùng tập validation tháng 02 với ứng viên. Tập này chia theo hash `subscriber_key` nên cả hai model đều chưa thấy. Ứng viên chỉ nhận alias khi PR-AUC ≥ PR-AUC champion + `--min-gain` (mặc định 0). Nếu champion hiện tại dùng `feature_version` khác thì ứng viên được nhận luôn, vì API không phục vụ được champion đó. Ứng viên luôn được đăng ký version, có tag `promotion` = `promoted`/`rejected` kèm `promotion_reason`. Khi bị từ chối, `champion_model.joblib`, `model_metadata.json` và report vẫn mô tả model đang phục vụ; khối `promotion` trong `kkbox_model_report.json` ghi điểm của cả hai model.
2. **Log sự kiện API** (`src/kkbox/api.py`). Mỗi request `/v1/*` ghi một dòng JSON: path, status, latency_ms, model_version. Mỗi dự đoán ghi thêm xác suất, nhãn dự đoán; với lookup lịch sử còn ghi `subscriber_key`, `as_of_date` và 12 feature để sau này ghép nhãn thật và đo drift. File mặc định là `data/kkbox_logs/api_events.jsonl`, đổi bằng `KKBOX_EVENT_LOG`. Chưa có xoay vòng log; khi lưu lượng tăng thì thêm logrotate trên VM.
3. **Giám sát** (`src/kkbox/monitor.py`, workflow `kkbox_monitor.yml` chạy mỗi giờ trên runner `kkbox`). Đọc log 24 giờ gần nhất, tính p50/p95 latency, tỷ lệ 5xx, số dự đoán theo version. So feature đã phục vụ với kỳ mà model đang phục vụ đã học (`train_period` trong `model_metadata.json`) bằng PSI/tỷ lệ thiếu (dùng lại `drift.compare_feature`) khi có ít nhất 200 lookup. Job thất bại (GitHub gửi email) khi p95 > 1000 ms, 5xx > 2% hoặc ≥ 3 feature bị cờ drift.
4. **Drift → báo động → người kiểm tra → chạy lại.** Khi ≥ 3 feature bị cờ drift, job monitor thất bại (email) và đặt `retrain_recommended=true`. Người nhận email mở artifact `kkbox-monitor-report`: feature nào bị cờ, tỷ lệ thiếu, số lookup. Nếu là lỗi dữ liệu/pipeline thì sửa nguồn, không train lại. Nếu hành vi khách thật sự đổi và đã có nhãn kỳ mới thì đăng ký kỳ đó (mục dưới) rồi chạy `kkbox_full_runner.yml` bằng tay; gate quyết định giữ hay thay model. Workflow chỉ tự chạy `kkbox_full_runner.yml` khi biến repository `KKBOX_AUTO_RETRAIN=true`, và bỏ qua nếu đã có full run trong 24 giờ.
5. **Smoke test và rollback** (`src/kkbox/rollout.py`, bước mới trong `kkbox_full_runner.yml`). Nếu gate đã nhận ứng viên: gọi reload, kiểm tra `/health` và một dự đoán manual đều trả đúng version mới. Lỗi thì trả alias về champion cũ, gắn tag `promotion=rolled_back`, reload lại và đánh dấu job thất bại. Cần secret `KKBOX_API_KEY` và `KKBOX_ADMIN_API_KEY` trong repository.

### Thêm một kỳ nhãn mới (không sửa code)

Danh sách kỳ nằm ở `src/kkbox/periods.json` (cạnh code vì deploy VM chỉ chép `src/kkbox`, API cần ngày chốt). Mỗi kỳ một dòng: `"YYYY-MM": {"source": <tên tập nhãn>, "cutoff": <ngày chốt>, "label_rows": <số dòng nhãn chính thức>}`. Vai trò được tính tự động trong `contract.period_roles`: kỳ mới nhất là test theo thời gian, kỳ liền trước được chia hash train/validation, gate chấm champion và ứng viên trên validation đó, drift report so kỳ train với kỳ mới nhất. File này là dependency của các stage DVC `kkbox_etl_full`, `kkbox_train_full`, `kkbox_drift_full`, nên `dvc repro` tự chạy lại đúng các bước cần. Với hai kỳ thật hiện có, vai trò vẫn là train 2017-02 / test 2017-03 (test `test_real_config_keeps_february_train_and_march_test`). Vòng "kỳ mới về" được kiểm chứng trên dữ liệu giả 3 kỳ trong `tests/test_kkbox_periods.py`. Giới hạn: bộ KKBox công khai không có nhãn sau 2017-03; model triển khai được train trên kỳ liền trước, chưa refit trên toàn bộ kỳ có nhãn.

### Demo vòng vận hành với kỳ giả lập (chạy trên máy)

`python scripts/kkbox_simulate_new_period.py` (cần `PYTHONPATH` là thư mục repo, JDK không cần). Dùng snapshot thật trong `data/kkbox_processed/pilot_features` (mẫu 1/1000 của tháng 02 và 03), tạo **2017-04-sim** và **2017-05-sim** từ snapshot tháng 03 thật bằng cách giảm giờ nghe, tăng hủy, tắt tự gia hạn, nhãn theo quy tắc tự đặt. Kịch bản: vòng 1 train tháng 02 → champion v1; lưu lượng tháng 04 giả lập đi qua log phục vụ → `monitor.py` thoát mã 1 (5 feature drift); thêm hai dòng vào file kỳ → chạy lại đúng lệnh `train.py --mode full` → gate chấm v1 và ứng viên trên validation 2017-04-sim, ứng viên tốt hơn nên nhận alias. Mọi thứ nằm trong `scratch/kkbox_new_period_demo` (không đụng `periods.json` thật). Kết quả lần chạy 28/11/2026 lưu ở `docs/evidence/simulated_new_period/2026-11-28/`. Nhãn giả nên chỉ chứng minh cơ chế, không phải chất lượng model.

Lưu ý: workflow có `schedule` chỉ chạy khi file nằm trên nhánh mặc định. Bước rollout chỉ có tác dụng khi train trên runner và API trên VM dùng chung một MLflow DB (`MLFLOW_TRACKING_URI`); nếu không, smoke test sẽ báo version không khớp và rollback trên DB của runner.

Sau full run cần lưu: DVC lock/remote Azure Blob, SHA/byte của 32 file, số dòng trước/sau ETL, thời gian và cấu hình máy, metrics test tháng 03, phiên bản model, Feast online lookup, URL API/Web trên Azure, latency/đọc ghi, so sánh với local và chi phí thực tế. Không đưa Parquet nguồn hay bản ghi khách hàng vào GitHub.

## Kiểm tra mã tại máy ngày 04/11/2026

- `verify_source` so từng đường dẫn, byte, số dòng và schema footer Parquet với manifest trước khi tạo Spark session; pilot 6 file hiện khớp. `download_kkbox.py` ghi SHA-256 cho cả file mới tải và file đã có.
- `src/kkbox/drift.py` so sánh 12 feature ở tháng 02 và 03 bằng PSI, KS và tỷ lệ thiếu. Báo cáo pilot ở `docs/experiments/kkbox_pilot_drift_report.json` chỉ kiểm tra đường chạy; không suy ra drift production hay chất lượng model.
- `.github/workflows/kkbox_ci.yml` chạy test KKBox và kiểm tra DAG DVC trên GitHub Actions khi push nhánh feature hoặc mở PR. Workflow này dùng dữ liệu tổng hợp trong test, không tải dataset.
- `.github/workflows/kkbox_full_runner.yml` chỉ chạy khi chủ dự án chọn `execute_full=true` bằng tay và có runner Linux mang label `kkbox`; mặc định không chạy. Runner cần ít nhất 30 GiB trống. Workflow dùng `requirements-kkbox-azure.txt`, chạy DVC full và chỉ upload báo cáo tổng hợp cùng `dvc.lock`; chưa tự `dvc push`, chưa có runner thật hoặc bằng chứng chạy full.
- Test Spark trên Windows cần Java 17 và socket loopback Python ↔ JVM. Sandbox của phiên làm việc chặn socket với `WinError 10013`; chạy test với quyền phù hợp đã pass trong 36,83 giây. Windows Spark vẫn cần Hadoop native để đọc cây Parquet thực; ETL pilot đã chạy trên Ubuntu WSL.
- Trước mọi thay đổi Azure, dừng để chủ dự án quyết định. Credit đã có ảnh do chủ dự án cung cấp; giá niêm yết Southeast Asia đã tra; quota Compute/SKU và self-hosted runner Azure chưa xác minh trong ngày 04/11.
