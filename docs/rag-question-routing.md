# Định tuyến câu hỏi trong thử nghiệm Ollama

Ollama phân loại, viết lại câu hỏi nối tiếp và trả về `QueryDecision` theo
JSON Schema. Pydantic vẫn kiểm tra cấu trúc, trường cần làm rõ và số phần của
câu hỏi. Các câu về VLU và tài liệu trong kho tiếp tục đi qua embedding và
retrieval hiện có. Ollama sinh đáp án và ô so sánh từ các đoạn truy xuất.
Validation citation giữ vị trí trang và ID phiên bản gốc của PDF.
[Ollama Structured Outputs](https://docs.ollama.com/capabilities/structured-outputs)

Phần kiến thức chung có nhãn riêng và cũng dùng Ollama. Khi một phần cần tin
tức cập nhật, nhánh thử nghiệm báo chưa thể xác minh từ web. Phần câu hỏi
nội bộ vẫn có thể được trả lời và trích dẫn. Lịch sử cũ tiếp tục hiển thị
câu trả lời, nguồn nội bộ và thông báo hết hạn của phần tra cứu web.

Backend và frontend giữ các endpoint và sự kiện tiến trình hiện có.
Chạy `uv run --locked python -m unittest discover -s tests -p test_question_routing.py`
từ `backend` để kiểm tra HTTP/SSE bằng fixture và mock.
