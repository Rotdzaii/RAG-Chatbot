# Kiểm tra RAM khi tải hoặc thay PDF trên Render

Trong **Logs** của backend, lọc theo `[RAG] pdf`. Đối chiếu thời điểm và luồng xử lý (`thread`) với **Metrics → Application Metrics → Memory** của cùng instance. Các yêu cầu có thể dùng lại một luồng vào thời điểm khác. Xem [hướng dẫn chỉ số của Render](https://render.com/docs/service-metrics).

| Mốc trong log | Thao tác |
| --- | --- |
| `parse` | Bắt đầu đọc PDF đã ghi vào tệp tạm |
| `ocr` | Có ít nhất một trang trích xuất ra chuỗi rỗng. Trang trắng có thể được bỏ qua mà không gọi Tesseract |
| `parsed` | Đã đọc xong các trang |
| `embedding`, `embedded` | Trước và sau khi tạo vector |
| `storage`, `commit` | Trước khi lưu tệp gốc và trước khi ghi giao dịch |
| `uploaded`, `replaced` | Đã thêm hoặc thay tài liệu thành công |

Các chỉ số dùng KiB. Chia cho 1024 để đổi sang MiB. `rss_kib` đo tiến trình Python tại thời điểm ghi. `process_peak_kib` là đỉnh kể từ khi tiến trình khởi động. `container_kib` đọc từ cgroup v2 nếu có, bao gồm cả tiến trình con thuộc cgroup. Số đo ở đầu và cuối một bước có thể bỏ sót đỉnh ngắn trong bước đó. Mốc cuối trước khi restart chỉ giúp thu hẹp phạm vi điều tra. Nếu thiếu log, kiểm tra cả lúc nhận yêu cầu HTTP, giới hạn bộ nhớ và sự kiện của instance.

## Phạm vi thay đổi

- Mỗi tiến trình backend chỉ trích xuất một PDF tại một thời điểm. Khi tạo vector, xử lý tối đa 64 đoạn mỗi lượt để giảm dung lượng phản hồi tạm trong bộ nhớ. Các vector vẫn được lưu cùng một giao dịch sau khi tất cả các lượt thành công.
- [pypdf](https://pypdf.readthedocs.io/en/stable/user/extract-text.html) cần phân tích dữ liệu giải nén của trang. Dung lượng tệp tải lên không đủ để dự đoán RAM đỉnh. Bộ đọc được đóng trước bước OCR.
- Với trang không có chữ trích xuất được, [PDFium](https://pypdfium2.readthedocs.io/en/stable/python_api.html) dựng ảnh xám, nhắm tới 300 DPI và khoảng 9 triệu điểm ảnh tối đa. Trang lớn có thể giảm độ phân giải. Bitmap được giải phóng trước khi chạy Tesseract.
- Bản này không cần migration hay tạo lại vector cho kho hiện tại. Thay đổi cách dựng ảnh chỉ tác động tới lượt OCR mới.

## Kiểm tra sau triển khai

1. Thử trong kho thử nghiệm riêng với hai PDF có chữ, thay đồng thời rồi đối chiếu số trang, nội dung trích dẫn và các mốc log. Thử cả tệp đổi tên nhưng giữ nguyên nội dung để kiểm tra việc từ chối bản trùng trước khi tạo vector.
2. Dùng thêm PDF scan có chữ Việt và Anh. Đối chiếu mã số, dấu tiếng Việt và số trang với bản gốc. Kiểm tra cả trang trắng giữa các trang có chữ.
3. Nếu dịch vụ khởi động lại, ghi thời gian kèm múi giờ, SHA, các mốc RAM và số yêu cầu cùng lúc. Khi chia sẻ log, loại bỏ token, nội dung tài liệu và đường dẫn có chữ ký.

## Giới hạn cho bước đọc bố cục

Bộ đọc dùng [visitor_text của pypdf](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)
ngay trong lượt đọc chữ hiện có. Tọa độ chỉ tồn tại theo từng trang. Tối đa
384 đoạn chữ và 12.000 ký tự được giữ cho bước sắp ô. Khi vượt giới hạn,
bộ đọc bỏ bộ đệm tọa độ và tiếp tục với văn bản gốc. Các trang xoay hoặc
có biến đổi tọa độ không được hỗ trợ cũng dùng văn bản gốc. Bước này không
tạo ảnh trang hay khởi chạy OCR bổ sung.

Giới hạn này chỉ áp dụng cho phần phân tích tọa độ. Bộ nhớ của pypdf khi giải
nén, bộ nhớ OCR và các yêu cầu khác vẫn tính vào tổng của container. Đối chiếu
các mốc log và biểu đồ Memory khi chạy trên Render, nhất là với PDF scan.
