# Tiến trình chat qua SSE

Chat dùng `POST /questions/stream`, cùng body với `POST /questions` và thêm
`request_id` UUID. Xác thực Bearer, quyền hội thoại, model từ Settings, prompt,
retrieval và citation validation dùng luồng đã có trên develop. Endpoint JSON cũ
vẫn được giữ. Không thêm cuộc gọi model để ước lượng tiến trình.

Endpoint stream trả `text/event-stream`. Mỗi sự kiện mang cùng `request_id`.

```text
event: progress
data: {"request_id":"…","stage":"query"}

event: partial
data: {"request_id":"…","answer":"Nội dung đang soạn","retrieved_sources":[],"retrieved_web_sources":[]}

event: result
data: {"request_id":"…","response":{"answer":"…","sources":[],"conversation_id":"…"}}

event: error
data: {"request_id":"…","status":503,"detail":"Question answering is unavailable"}
```

Stage là `query`, `retrieval`, `generation`, `web_search` hoặc `validation`.
`partial` chứa toàn bộ phần trả lời công khai đã nhận và danh sách nguồn đã tìm.
Client thay nội dung nháp bằng snapshot mới nhất. Sau khi kiểm citation và commit,
`result` trả câu trả lời đã lưu cùng các trích dẫn đã xác minh.
Keep-alive là comment SSE. Proxy cần tôn trọng các header
`Cache-Control: no-store, no-cache, no-transform` và `X-Accel-Buffering: no`.

## Retry và hủy

Mỗi lượt giữ nguyên UUID khi thử lại. UUID5 của message được tạo từ user,
request và role. Fingerprint của payload nằm trong citations của message user.
Migration `872af61ce104` bổ sung bảng `question_drafts` và cột
`messages.stop_details` cho lượt ngưng.

Khóa trong process và PostgreSQL advisory transaction lock tuần tự hóa retry
cùng user/request. Retry sau commit đọc kết quả cũ; cùng request ID nhưng payload
khác trả 409. Quyền sở hữu được kiểm tra trước khi phát lại kết quả.

Nút **Ngưng trả lời** gọi `POST /questions/{request_id}/stop` bằng phiên của
chủ lượt. Nếu người dùng bấm ngay sau khi gửi, client chuyển lệnh khi nhận sự
kiện tiến độ đầu tiên. Hai đường lưu hoàn tất và ngưng cùng tranh quyền kết thúc
lượt trong giao dịch DB. Bên ngưng thắng thì lưu câu hỏi, chữ đã nhận, nguồn đã
tìm và bước đang chạy, kể cả khi câu trả lời còn trống. Lịch sử hiển thị
**Đã ngưng**. Yêu cầu lặp lại trả kết quả đã lưu. Khi trả lời đã hoàn tất,
nút Ngưng trả lại kết quả hoàn tất.

Chuyển hội thoại vẫn cho phép gửi và ngưng từng lượt độc lập. Rời màn chat
đóng kết nối SSE. Với OpenRouter, khả năng ngưng xử lý và tính phí phía model
phụ thuộc provider thực tế đã định tuyến. [OpenRouter streaming](https://openrouter.ai/docs/api/reference/streaming)

## Trạng thái chờ

Chữ “Đang…” đổi theo event thực tế; chấm pulse giữ nguyên khi đổi nhãn. Vệt sáng
CSS đi từ trái sang phải trên một lớp trang trí `aria-hidden`, còn chữ nền luôn
hiện đầy đủ. Màu chữ đậm giữ tương phản ngay ở đỉnh sáng. Thành công/lỗi gỡ cả hai
hiệu ứng chờ. `prefers-reduced-motion: reduce` tắt pulse, shimmer và fade; giữ
nhãn tĩnh. Chỉ câu trả lời vừa hoàn thành ở hội thoại đang mở được fade một lần.
Progress/answer không giành focus hoặc kéo xuống khi người dùng đang đọc phía trên.

## Kiểm tra offline

```powershell
cd backend
python -m unittest discover -s tests -p test_question_progress.py -v
cd ../frontend
npm ci
npm run test:chat
npm run build
npm run lint
```

Backend dùng SQLite tạm, model/retrieval giả và persistence thật. Browser test
dùng Playwright/Edge, Auth/API mock và SSE server HTTP cục bộ; chặn các địa chỉ
ngoài fixture. Ảnh kiểm tra mặc định ở `data/chat-progress-review/`, hoặc đặt
`CHAT_REVIEW_DIR`. Đây là kiểm thử offline; chưa kiểm chứng proxy hay advisory
lock PostgreSQL qua nhiều process, provider thật hoặc browser nối backend thật.

## Phạm vi tách từ working tree chính

Bản gốc tham chiếu các phần chưa merge: metadata filters, citation retry,
phiên bản file gốc và fixture/điều hướng Admin. Nhánh này chỉ lấy SSE, các hook
progress vào luồng QA hiện có và frontend/test chat độc lập. Những tính năng
trên không phải phụ thuộc của nhánh này và không nằm trong diff.
