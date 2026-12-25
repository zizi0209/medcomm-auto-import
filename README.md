# MedcommAutoImport

<p align="center">
  <strong>Trợ lý đọc ảnh hóa đơn nhập thuốc và xuất file Excel chuẩn Medcomm — không cần API key.</strong>
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white" />
  <img alt="Platform" src="https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6?logo=windows&logoColor=white" />
  <img alt="Keyless" src="https://img.shields.io/badge/API%20Key-Không%20bắt%20buộc-16A34A" />
</p>

---

## Giới thiệu

**MedcommAutoImport** là ứng dụng Web chạy cục bộ trên Windows dành cho nhà thuốc / quầy thuốc, giúp tự động hóa quy trình từ **ảnh chụp hóa đơn nhập hàng** (hỗ trợ kéo thả, chọn nhiều ảnh hoặc dán trực tiếp `Ctrl + V` từ Zalo PC) sang file Excel `MauNhapDanhMucSanPham.xlsx` đạt chuẩn upload lên phần mềm **Mạng Y tế Cộng đồng (Medcomm)**.

### Tính năng nổi bật

- **Đọc hóa đơn không cần API key:** Tích hợp **Windows WinRT OCR** (`Windows.Media.Ocr`) + tiền xử lý ảnh OpenCV (tự xoay thẳng ảnh, cân bằng tương phản CLAHE, tách cột bảng và tự sửa sai lệch số học `SL × Đơn giá × (1 + VAT%) = Thành tiền`).
- **Tự động tra cứu & điền Số đăng ký (`SĐK`) từ Bộ Y tế:** Kết nối trực tiếp cổng công khai `dichvucong.dav.gov.vn` (không cần API key), tự khớp tên thuốc viết tắt + hoạt chất + hàm lượng + hãng sản xuất, đồng thời lưu cache vào SQLite để lần sau tra offline tức thì.
- **Chuẩn hóa đủ 23 cột Medcomm:** Tự chuẩn hóa 46 đơn vị tính theo `Sheet ghi chú`, tính giá vốn theo ĐVT nhỏ nhất, gợi ý `Giá bán (*)` và `Đơn giá quy đổi` theo `% lãi` cấu hình.
- **Kiểm tra thông minh trước khi xuất Excel:** Khi còn ô bắt buộc bị trống, hệ thống tự cuộn và trỏ con trỏ chuột vào đúng ô cần điền kèm thông báo ngắn gọn.
- **Quản lý lịch sử & dọn dẹp dữ liệu:** Xem lại hóa đơn đã quét, xóa từng hóa đơn hoặc xóa toàn bộ lịch sử kèm ảnh trong `data/uploads/`, tối ưu & thu gọn CSDL SQLite (`VACUUM`).
- **Tùy chọn AI nâng cao (không bắt buộc):** Hỗ trợ thêm API key miễn phí (Google Gemini / Groq / OpenRouter) có cơ chế xoay vòng khi hóa đơn chụp quá mờ hoặc viết tắt phức tạp.

### Ảnh hóa đơn đầu vào minh họa

<p align="center">
  <img src="docs/assets/invoice-sample.jpg" alt="Mẫu hóa đơn nhập thuốc thực tế" width="420" />
</p>

---

## Cài đặt & Sử dụng trên máy Windows (Máy quầy thuốc)

### Yêu cầu trước khi cài
- **Windows 10 / 11** (khuyên dùng trình duyệt Google Chrome hoặc Microsoft Edge).
- **Python 3.11 trở lên:** Tải tại [python.org/downloads](https://www.python.org/downloads/).
  > **Quan trọng:** Khi cài Python, nhớ tick vào ô **"Add python.exe to PATH"** ở màn hình đầu tiên trước khi bấm *Install Now*.

### Cách 1: Tải bản đóng gói từ GitHub Releases (Khuyên dùng)

1. Vào mục **[Releases](../../releases)** của repository trên GitHub và tải file **`MedcommAutoImport-v...-windows.zip`** mới nhất.
2. Giải nén vào thư mục dễ nhớ trên máy (ví dụ `D:\MedcommAutoImport`).
3. Mở thư mục vừa giải nén và nhấp đúp **`CaiDat.bat`** (chỉ cần chạy **1 lần duy nhất** để tạo môi trường `.venv`, cài thư viện và tạo biểu tượng ngoài Desktop).
4. Từ những lần sau, chỉ cần nhấp đúp vào biểu tượng **`Mo Tool Nhap Thuoc`** trên Desktop (hoặc file `Mở Tool Nhập Thuốc.vbs`), hệ thống sẽ tự bật server chạy nền và mở Chrome tại `http://localhost:8000`.

### Cách 2: Tải trực tiếp bằng Git

```powershell
git clone https://github.com/zizi0209/medcomm-auto-import.git
cd medcomm-auto-import
.\CaiDat.bat
```

Sau khi cài xong, mở **`Mở Tool Nhập Thuốc.vbs`** hoặc chạy thủ công:

```powershell
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## Quy trình sử dụng nhanh

1. **Tải ảnh hóa đơn:** Kéo thả ảnh, bấm *Chọn ảnh hóa đơn*, hoặc copy ảnh từ Zalo PC rồi nhấn `Ctrl + V` vào trang web → bấm **Đọc hóa đơn**.
2. **Kiểm tra bảng hóa đơn (Tab 1):** Đối chiếu ảnh bên trái và sửa nhanh nếu dòng nào báo lệch tiền.
3. **Chuẩn hóa & Xuất Medcomm (Tab 2):** Kiểm tra các trường, có thể bấm **Tìm** ngay trong ô `Số đăng ký (*)` nếu cần đổi SĐK khác → bấm **Xuất Excel Medcomm**.
4. **Cập nhật danh mục Bộ Y tế (Tab Cài Đặt):** Có thể đồng bộ sẵn danh mục thuốc từ `dichvucong.dav.gov.vn`, xuất ra file `.xlsx`, hoặc xóa danh mục cũ để làm mới CSDL.

---

## Tạo bản Release mới trên GitHub

Workflow [release.yml](.github/workflows/release.yml) tự động chạy `pytest` trên `windows-latest`, đóng gói file `.zip` (loại bỏ `.venv` và dữ liệu local) và phát hành lên **GitHub Releases** khi bạn đẩy tag dạng `v*`:

```powershell
git tag v1.0.0
git push origin v1.0.0
```

Hoặc vào tab **Actions → Release Windows Package → Run workflow** trực tiếp trên GitHub.

---

## Cấu trúc dự án

```text
MedcommAutoImport/
├── .github/workflows/release.yml   # Đóng gói & phát hành bản Windows Release
├── app/
│   ├── main.py                     # FastAPI entrypoint & REST API
│   ├── db.py                       # SQLite persistence, indexing & VACUUM
│   ├── models.py                   # Pydantic schemas
│   ├── config.py                   # Runtime paths
│   └── services/
│       ├── local_ocr.py            # Windows WinRT OCR + OpenCV table parser
│       ├── dav_online.py           # Client tra cứu công khai dichvucong.dav.gov.vn
│       ├── dav_matching.py         # Chấm điểm & khớp thuốc DAV
│       ├── dav_importer.py         # Đọc file Excel/CSV danh mục thuốc
│       ├── enrichment.py           # Làm giàu 3 tầng (Cache -> DAV -> Inference)
│       ├── invoice_inference.py    # Suy luận hoạt chất, hàm lượng, đường dùng, hãng SX
│       ├── medcomm_rules.py        # Quy chuẩn 23 cột & 46 ĐVT Medcomm
│       ├── pricing.py              # Kiểm toán hóa đơn & tính giá bán
│       ├── excel_exporter.py       # Xuất file Excel giữ nguyên 2 sheet mẫu
│       ├── image_processing.py     # Chuẩn hóa & xoay ảnh
│       └── vision_ai.py            # Tùy chọn xoay vòng Gemini / Groq / OpenRouter
├── docs/assets/invoice-sample.jpg  # Ảnh hóa đơn mẫu minh họa
├── static/                         # Giao diện Web (HTML/CSS/JS thuần)
├── templates/MauNhapDanhMucSanPham.xlsx
├── tests/test_end_to_end.py        # Kiểm thử tích hợp
├── CaiDat.bat                      # Cài đặt 1-click trên máy Windows mới
├── Mở Tool Nhập Thuốc.bat          # Khởi động server & mở trình duyệt
├── Mở Tool Nhập Thuốc.vbs          # Chạy ẩn không hiện cửa sổ CMD
└── requirements.txt
```

---

## Author

**Zyth** — Creator & Maintainer

[![GitHub](https://img.shields.io/badge/GitHub-%40zizi0209-181717?style=flat-square&logo=github)](https://github.com/zizi0209)
[![Releases](https://img.shields.io/badge/Releases-Download%20.zip-0078D4?style=flat-square)](https://github.com/zizi0209/medcomm-auto-import/releases)
[![Feedback](https://img.shields.io/badge/Feedback-Open%20Issue-16A34A?style=flat-square&logo=github)](https://github.com/zizi0209/medcomm-auto-import/issues)
[![License](https://img.shields.io/badge/License-MIT-EAB308?style=flat-square)](LICENSE)

Nếu bạn thấy `medcomm-auto-import` hữu ích cho việc nhập hàng tại nhà thuốc, hãy bấm Star repository hoặc mở issue để báo lỗi và đề xuất tính năng mới.

## License

Licensed under the [MIT License](LICENSE).
