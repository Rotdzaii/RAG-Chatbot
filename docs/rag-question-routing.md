# Nguồn trả lời của chatbot

Khi **Mở rộng tìm kiếm** tắt, chatbot chỉ dùng nội dung PDF/TXT đã tải lên.
Câu hỏi về kiến thức phổ thông cũng có thể được trả lời nếu tệp có bằng chứng phù hợp.
Nếu không đủ bằng chứng cho bất kỳ phần nào, câu trả lời theo ngôn ngữ của lượt hỏi hiện tại là

- Tiếng Việt — Mình chưa tìm thấy đủ thông tin trong tài liệu để trả lời câu hỏi này.
- Tiếng Anh — The available documents do not contain enough information to answer this question.

Câu hỏi nội bộ thiếu đối tượng có thể được hỏi lại để xác định ngành, học phần,
khóa, năm hoặc tài liệu. Với câu hỏi nhiều phần, chatbot có thể trả lời riêng
phần có căn cứ. Lịch sử giúp xác định chủ đề. Khi người dùng yêu cầu trích lại
nguồn, backend đọc lại đoạn văn trong phiên bản tệp hiện hành.

## Điều kiện sử dụng tài liệu

Bộ lọc dùng chung cho tìm kiếm vector, danh mục ngành, bảng học phần và tra lại
trích dẫn. Tài liệu phải đang hoạt động và khớp với phiên bản theo mã tài liệu,
loại tệp, SHA-256 và liên kết của các đoạn văn. Nguồn nhập qua URL, tệp thiếu
phiên bản và tệp có đoạn văn thuộc nhiều phiên bản bị loại khỏi phần trả lời.
Quản trị viên vẫn có thể xem các nguồn này và kiểm tra tình trạng chỉ mục.

Khi dùng Supabase Storage, PostgreSQL và bucket phải thuộc cùng project Supabase.
Tài khoản database của backend cần đọc được metadata của bucket trong
[storage.objects](https://supabase.com/docs/guides/storage/schema/design).
Backend đối chiếu tên bucket và tên object tại thời điểm truy vấn, kể cả tệp cũ
đặt tên theo UUID. Chatbot dùng các đoạn đã lập chỉ mục của tệp đó. Backend
kiểm tra lại bytes và SHA-256 khi mở tệp gốc. Môi trường local dùng kho tệp
riêng và dữ liệu phiên bản trong PostgreSQL local.

## Tìm kiếm web

Khi cả máy chủ và người dùng cho phép, câu hỏi công khai có thể tra web qua
OpenRouter. Câu hỏi về VLU và tài liệu nội bộ luôn ở trong kho. Hệ thống chỉ
gửi phần câu hỏi công khai đã kiểm tra cho công cụ tìm kiếm. Câu trả lời web
có nguồn riêng. Luồng trả lời từ kiến thức sẵn có của mô hình đã được gỡ.
Nhãn cũ trong thống kê và tin nhắn đã lưu được giữ lại.

## Kiểm thử

Từ thư mục `backend`, chạy `uv run --locked python -m unittest discover -s tests`.
Bộ kiểm thử dùng mô hình giả lập, SQLite và dữ liệu lưu trữ tạm thời.
