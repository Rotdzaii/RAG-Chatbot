Backend giữ `PyPDFLoader`/pypdf để lấy text có sẵn; chỉ trang không có text mới
được render và OCR bằng Tesseract `vie+eng`. Hỗ trợ PDF scan và PDF hỗn hợp,
giữ số trang và dùng chung một bộ chunk/vector. Xem [cài đặt OCR](docs/pdf-ocr.md).

## Thử nghiệm Ollama cục bộ

Nhánh `experiment/local-llm` đọc cấu hình từ môi trường hoặc `backend/.env`.
Tạo cấu hình riêng từ `backend/.env.example` và dùng PostgreSQL thử nghiệm
có pgvector trên loopback. Chế độ local lưu bản gốc trên đĩa.
Với Render, xem [cấu hình Ollama staging](docs/render-ollama-staging.md).

| Biến | Công đoạn | Mặc định khi không override |
|---|---|---|
| `RAG_QUERY_MODEL` | Xử lý/làm rõ/viết lại câu hỏi | `qwen3.5:4b` |
| `RAG_GENERATION_MODEL` | Sinh đáp án RAG, bảng so sánh và kiến thức chung | `qwen3.5:4b` |
| `OLLAMA_BASE_URL` | Địa chỉ Ollama local | `http://127.0.0.1:11434` |
| `OLLAMA_TIMEOUT_SECONDS` | Timeout HTTP Ollama | `120` |
| `OLLAMA_CONTEXT_TOKENS` | Số token ngữ cảnh | `8192` |
| `OLLAMA_THINK` | Bật reasoning của model | `false` |

Có thể đặt model query và generation độc lập theo các model đã tải vào Ollama.
Chạy server Ollama với `OLLAMA_NO_CLOUD=1`, rồi tải model mặc định bằng
`ollama pull qwen3.5:4b`. Biến môi trường có ưu tiên cao hơn `.env`.
[Hướng dẫn Ollama trên Windows](https://docs.ollama.com/windows)

Để nghiệm thu hoàn toàn local, chạy `ollama pull embeddinggemma` và đặt
`RAG_EMBEDDING_PROVIDER=ollama` trong `backend/.env` của worktree. Ingest và
truy vấn dùng vector 768 chiều với profile riêng. PDF được chia theo từng
trang để trích dẫn mở đúng bằng chứng. Với EmbeddingGemma, ngưỡng cosine
distance mặc định là `0.48` và truy xuất mặc định tối đa 5 đoạn. Có thể đổi
ngưỡng qua `OLLAMA_MAX_COSINE_DISTANCE`. Mặc định embedding khi không bật cấu hình
thử nghiệm vẫn là `gemini-embedding-001`.
[EmbeddingGemma trên Ollama](https://ollama.com/library/embeddinggemma)
Với PostgreSQL thuần, DB thử nghiệm cần schema `extensions` và `auth`, role
`authenticated`, hàm `auth.uid()` và search path `public, extensions` để tương
thích migration. Sau khi đặt `DATABASE_URL` trỏ đến DB thử nghiệm, chạy
`uv run --locked alembic upgrade head` từ `backend`.

```powershell
cd backend
uv run --locked python -m unittest discover -s tests
```
