# Benchmark KKBox: đọc file và ETL Spark

Ngày đo: 03/11/2026 (ETL pilot local) và 08/11/2026 (đọc file local/Azure, ETL pilot Azure). Revision nguồn: `a0f48c28e392e9a60d4d6fc62f1bbf3d848277d3`. Số liệu dưới đây lấy từ các JSON trong thư mục này, không tính bằng kích thước dataset công bố.

## Hai phép đo khác nhau

| Phép đo | Dữ liệu | Máy | Các lượt (giây) | Trung vị (giây) | Ý nghĩa |
| --- | ---: | --- | --- | ---: | --- |
| Đọc file tuần tự | 6 Parquet, 885.659.602 byte | Windows local | 0,666778; 0,435070; 0,442770 | 0,442770 | Đọc byte từ filesystem; cache chưa kiểm soát |
| Đọc file tuần tự | Cùng 6 Parquet, 885.659.602 byte | Azure VM East Asia D4as_v4 | 0,155907; 0,145848; 0,144586 | 0,145848 | Cùng script, manifest và revision; cache chưa kiểm soát |
| PySpark ETL, `sample_modulus=1000` | Cùng 6 Parquet, 885.659.602 byte | Local WSL | 124,616 | — | Pilot chạy ngày 03/11 |
| PySpark ETL, `sample_modulus=1000` | Cùng 6 Parquet, 885.659.602 byte | Azure VM East Asia D4as_v4 | 62,423 | — | Benchmark riêng ngày 08/11 |
| Đọc file tuần tự | 32 Parquet, 7.522.254.856 byte | Azure VM East Asia D4as_v4 | 49,078703; 1,695026; 1,644803 | 1,695026 | Chứng minh đọc đủ 32 file; hai lượt sau có thể hưởng lợi từ RAM cache |

Trên **cùng 6 file**, tỉ số thời gian trung vị khi đọc là `0,442770 / 0,145848 = 3,036`. Tỉ số thời gian ETL pilot là `124,616 / 62,423 = 1,996`. ETL trên hai máy đều tạo **1.000 snapshot tháng 02, 967 snapshot tháng 03** và **116.196 byte Parquet**. Đây là thời gian quan sát trong các lần chạy này, không phải cam kết tốc độ cloud.

## Phân biệt với kết quả full

Pipeline **full 32 file / 7,52 GB** đã chạy trên Azure trước đó; audit ETL full ghi **645,853 giây**, 992.931 snapshot tháng 02 và 970.960 snapshot tháng 03. Xem [bằng chứng full run](../../2026-11-07/full_run/README.md). Máy local chỉ có 6 file pilot, nên bảng local–Azure phía trên **không so sánh full ETL**.

Phép đọc file chỉ đo luồng byte qua filesystem. Nó không đo Spark transformation, tốc độ Azure Blob, mạng hay chi phí. Lượt đọc đầu của full data mất 49,079 giây; hai lượt tiếp theo nhanh bất thường vì 7,52 GB có thể nằm trong RAM cache của VM 16 GiB. Cả phép đọc 6 file local/Azure cũng có cache chưa kiểm soát (`cache_state_declared=unknown`). ETL local và Azure diễn ra khác ngày, có thể khác tải máy, cache và phiên mã; chưa ghi được cấu hình phần cứng local. Vì vậy không dùng các tỉ số trên để khẳng định SSD hoặc cloud nói chung nhanh hơn một mức cố định.

## Nguồn và kiểm chứng

- `azure_32_read.json`: 32 file, ba lượt, đã tải từ `~/kkbox-evidence/18_read_benchmark.json`; SHA-256 `0C314E7EF825D42F140A100790DE6083387866C0E30C0BB3C5975DFC024E53FA`.
- `local_6_read.json`: 6 file, ba lượt, chạy bằng `scripts/kkbox_benchmark_read.py` trên Windows; SHA-256 `F794313C5DA4D0556CF1611579D2FB563274A9BC7205C1B1DDDEB46C9357634E`.
- `azure_6_read.json`: cùng manifest 6 file, ba lượt, đã tải từ VM; SHA-256 `4C175D7FCDD49A2C736F772214EE598F14D02A47A4F032925998F20FD72CC424`.
- `local_6_etl_audit.json`: audit pilot local trước đó; `sample_modulus=1000`, `shuffle_partitions=4` theo [runbook](../../../../KKBOX_RUNBOOK.md).
- `azure_6_etl_audit.json`: audit benchmark Azure tách riêng; SHA-256 `BCD279EF475B18C9E15472D3DBD3C7A74D431182316F950D1EC44D34D283B52B`.
- Log ETL Azure gốc có SHA-256 `1353E4B1030EE9FE09E5FCA09E1A67CABE6B4591F440D6E866E17C2421C02EFD`, lưu Git-ignored tại `docs/evidence_local/azure/20_azure_six_etl.log`. Log có cảnh báo Hadoop native và cột `source_version`, nhưng ETL hoàn tất và audit full trong repo VM vẫn là `full_cohort` 32 file.

**Cách trình bày:** “Nhóm xử lý đầy đủ 7,52 GB trên Azure. Để so sánh máy local và cloud, nhóm chạy cùng một workload pilot 6 file; thời gian ETL quan sát là 124,616 so với 62,423 giây. Hai môi trường chưa được chuẩn hóa cache và phần cứng nên đây là kết quả của thí nghiệm cụ thể.”
