# PDF OCR fallback

pypdf đọc chữ có sẵn trước. PDFium kiểm tra các trang không có chữ và
những trang có tối đa 240 ký tự kèm tài nguyên XObject. Với trang đã có chữ,
chỉ chạy nhận dạng nếu một ảnh chiếm ít nhất 25% diện tích trang. Hai ngưỡng
này giúp bỏ qua logo nhỏ và trang văn bản dài, nhưng có thể bỏ sót sơ đồ nhỏ,
ảnh ghép hoặc ảnh nằm bên cạnh nhiều chữ.

Nếu chỉ có một ảnh lớn trên trang không xoay, không có lớp đồ họa khác,
PDFium cắt theo phạm vi ảnh và giữ lề 4 điểm. Các bố cục phức tạp được kết
xuất toàn trang. Ảnh xám có độ phân giải mục tiêu 300 DPI, giới hạn xấp xỉ
9 triệu điểm ảnh mỗi trang. Tesseract đọc từng trang với `vie+eng` qua stdin.
Hệ thống giữ chữ gốc, thêm các dòng OCR mới vào cùng trang và bỏ dòng trùng
sau khi chuẩn hóa hoa thường và khoảng trắng. Sơ đồ nhiều cột có thể bị sai
thứ tự hoặc sai ký tự. Kiểm tra trực tiếp PDF khi cần mã học phần chính xác.

## Triển khai trên Render

1. Triển khai backend bằng `backend/Dockerfile` và frontend cùng phiên bản.
   Image cài Tesseract với `vie` và `eng`. Nếu chạy môi trường khác, kiểm tra
   `tesseract --list-langs` và đường dẫn `RAG_TESSERACT_CMD`.
2. Trong **Environment** của backend, nếu đã đặt giá trị cũ, đổi thành
   `RAG_OCR_TIMEOUT_SECONDS=180` và `OMP_THREAD_LIMIT=1`. Nếu chưa đặt, mã
   và Dockerfile đã có giá trị mặc định. Lưu và deploy. Mức 180 giây áp
   dụng cho mỗi lần nhận dạng trang, kiểm tra ngôn ngữ tối đa 15 giây.
   [Tesseract FAQ](https://tesseract-ocr.github.io/tessdoc/FAQ.html) mô tả
   cách giới hạn số luồng trên máy ít CPU.
3. Tải thử một tài liệu có cả trang scan và trang có tiêu đề kèm sơ đồ.
   Trong Logs, tìm `stage=ocr_done`, kiểm tra `page`, `elapsed`, `added_chars`,
   sau đó tìm `stage=uploaded` và HTTP 201. Nếu thấy `stage=ocr_failed`,
   kiểm tra `reason` và số trang. Không gửi lại liên tiếp khi chưa rõ lỗi.
4. Trong Metrics → Application Metrics, xem CPU và Memory trong khoảng tải tệp.
   Log RAM của tiến trình Python không bao gồm toàn bộ RAM của Tesseract.
   Đối chiếu mức dùng của container với giới hạn gói dịch vụ.

Giới hạn chọn 10 tệp, 50 MiB mỗi lượt và 10 MiB mỗi tệp vẫn giữ nguyên.
Mỗi tab gửi một tệp một lần. Giới hạn tổng dung lượng giúp kiểm soát khối
lượng công việc mỗi lượt, không bảo đảm mức RAM đỉnh, số trang hay chi phí.

## Cài đặt

Python >=3.12, tại thư mục repository:

```powershell
uv sync --project backend
```

Dependency Python mới: `pypdfium2` (PDFium binary đi kèm wheel được hỗ trợ),
`Pillow`. Không cần Poppler, Ghostscript hoặc dịch vụ OCR bên ngoài.

Cài Tesseract 5 trên Windows theo liên kết installer UB Mannheim trong
[hướng dẫn chính thức](https://tesseract-ocr.github.io/tessdoc/Installation.html).
Chọn cả Vietnamese (`vie`) và English (`eng`); nếu thiếu, đặt
`vie.traineddata`/`eng.traineddata` từ
[tessdata_fast chính thức](https://github.com/tesseract-ocr/tessdata_fast)
vào thư mục `tessdata` của Tesseract. Không cần cài system engine cho PDF chỉ có
text, nhưng mọi môi trường nhận scan phải có đủ hai bộ ngôn ngữ.

Linux Debian/Ubuntu:

```sh
sudo apt-get install tesseract-ocr tesseract-ocr-vie tesseract-ocr-eng
```

Kiểm tra bằng `tesseract --version` và `tesseract --list-langs` (phải có `vie`,
`eng`). Nếu executable không ở PATH, đặt trong `backend/.env`:

```dotenv
RAG_TESSERACT_CMD=C:/Program Files/Tesseract-OCR/tesseract.exe
RAG_OCR_TIMEOUT_SECONDS=180
OMP_THREAD_LIMIT=1
```

Có thể đặt biến môi trường Tesseract `TESSDATA_PREFIX` tới thư mục traineddata
nếu dùng vị trí tùy chỉnh. Tham khảo
[CLI chính thức](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html).
Timeout áp dụng riêng từng lần gọi engine; không phải timeout toàn tài liệu.
Các tác vụ fallback OCR trong cùng process được tuần tự hóa bằng lock vì
PDFium không an toàn khi gọi đồng thời từ nhiều thread.

## Chạy và hành vi API

Khởi động backend như trước (`cd backend`, `uv run uvicorn main:app --reload`).
Admin upload multipart PDF qua `POST /documents`, hoặc nhập URL PDF hợp lệ qua
`POST /admin/knowledge-sources/url`; cả hai tự dùng fallback này. Các giới hạn
URL/MIME/kích thước hiện có vẫn áp dụng. Thay file cũng dùng cùng extractor.

Thiếu renderer/Pillow/executable hoặc `vie`/`eng`: HTTP 503 với thông báo OCR.
Engine lỗi, timeout hoặc render lỗi: HTTP 503; không trả raw stderr hay đường
dẫn nội bộ. Trang không trắng không có chữ gốc và OCR trả rỗng: HTTP 400 khi upload, 422 khi
nhập URL/cập nhật. PDF trắng hoàn toàn: lỗi `No text could be extracted`.
Không embedding/ghi DB nếu trích xuất thất bại; cập nhật giữ chunk cũ.

Text OCR thay phần text trống tại đúng vị trí trang trước khi tính offsets;
`page_start/page_end`, document ID và URL đi qua pipeline hiện có.
OCR dùng các model Document/Chunk hiện có, không cần migration mới và không có
bảng/chunk/vector riêng. Không tạo TXT trung gian. PNG giữ trong RAM; PDF tạm
của loader vẫn được xóa trong `finally`.

Phiên bản trích xuất PDF là `v5`. Tài liệu cũ vẫn được giữ nguyên. Khi cần
đọc lại phần ảnh bị bỏ sót, dùng Thay file với PDF gốc. Phiên bản cũ sẽ
được xử lý lại dù nội dung tệp không đổi, có thể phát sinh phí embedding.
Không cần chạy migration.

## Kiểm thử

```powershell
cd backend
.venv/Scripts/python.exe -m unittest discover -s tests -p test_ocr.py -v
.venv/Scripts/python.exe -m unittest discover -s tests -p test_extraction.py -v
.venv/Scripts/python.exe -m unittest discover -s tests -p test_document_upload.py -v
.venv/Scripts/python.exe -m unittest discover -s tests -p test_p6_http_contract.py -v
```

Tests OCR render PDF có ảnh thật và mock tiến trình Tesseract để kiểm tra tiếng
Việt/Anh, thứ tự trang, lỗi, cleanup và luồng HTTP upload/URL qua ingestion thật.
Xác thực, embedding và DB session được mock: kiểm tra OCR trước khi lưu một bộ
chunk; khi OCR lỗi thì không tạo document/chunk, không embedding hoặc ghi DB.
Các test không gọi Gemini hay DB thật.
Để xác minh chất lượng engine thật, cần cài Tesseract với `vie+eng` và dùng PDF
scan đại diện. Test mock không chứng minh độ chính xác OCR trên dữ liệu thật.
