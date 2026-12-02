# Ollama trên Render staging

Frontend đang dùng `https://vlu-assistant.onrender.com` và backend `https://rag-chatbot-9t8s.onrender.com`. Xác nhận hai dịch vụ này và nhánh nguồn `develop` trong Render Dashboard trước khi lưu cấu hình. Ghi SHA và deploy ID đang live của từng dịch vụ để có điểm phục hồi. Giữ thay đổi môi trường ở **Save only** nếu cần chuẩn bị trước phiên deploy đã được duyệt. [Cấu hình môi trường Render](https://render.com/docs/configure-environment-variables)

## Kết nối máy GPU

Chạy Ollama ở `127.0.0.1:11434` với `OLLAMA_NO_CLOUD=1` và model `qwen3.5:4b`, `embeddinggemma:latest` đã tải từ phiên local. Dùng hostname HTTPS của một Cloudflare Access application dành riêng cho Ollama. Policy **Service Auth** chỉ cấp cho service token do backend staging giữ. Đặt secret trực tiếp trong Render Environment và giữ nó ngoài frontend, Git và log. [Cloudflare Access service tokens](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)

Dùng route tunnel chỉ khớp hai đường inference, cùng kiểm tra Access JWT trong `cloudflared`. Ví dụ thêm mục dưới đây trước catch-all của tunnel chuyên dụng, điền `teamName` và audience từ Access application đã xác nhận. Hai route app/API hiện có giữ cấu hình riêng. [Cloudflare identity-gated edge](https://developers.cloudflare.com/reference-architecture/design-guides/identity-gated-edge/)

```yaml
- hostname: ollama-staging.example.test
  path: ^/api/(chat|embed)$
  service: http://127.0.0.1:11434
  originRequest:
    access:
      required: true
      teamName: your-team-name
      audTag:
        - your-ollama-access-application-audience
```

Trong phiên thử, xác minh một POST vào `/api/embed` với token hợp lệ trả 200 và vector 768 chiều. Lặp lại cùng yêu cầu khi bỏ hai Access header, kỳ vọng 401/403. Chạy câu hỏi SSE để xác nhận `/api/chat` được phép qua cùng cấu hình. Dừng tunnel/Ollama của phiên thử trên máy GPU khi đã thu xong kết quả. Backend không theo redirect từ GPU host.

## Render Environment

| Biến backend | Giá trị |
| --- | --- |
| `RAG_RUNTIME` | `staging` |
| `RAG_STAGING_DATABASE_URL` | DSN PostgreSQL riêng cho thử nghiệm, có pgvector. Thêm `sslmode=require` hoặc chế độ TLS có kiểm tra chứng chỉ phù hợp cho kết nối từ xa. |
| `OLLAMA_BASE_URL` | HTTPS origin của Access application, không gồm `/api` |
| `OLLAMA_ACCESS_CLIENT_ID` và `OLLAMA_ACCESS_CLIENT_SECRET` | Cặp bí mật Access riêng cho backend staging |
| `RAG_EMBEDDING_PROVIDER` | `ollama` |
| `RAG_QUERY_MODEL` và `RAG_GENERATION_MODEL` | `qwen3.5:4b` |
| `OLLAMA_MAX_COSINE_DISTANCE` | `0.48`. API mặc định top 5. |
| `RAG_SOURCE_FILE_STORAGE` | `supabase` |
| `RAG_SOURCE_FILE_BUCKET` | Tên bucket private đã được phép |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `ADMIN_USER_ID` | Project và tài khoản thử được dùng cho Supabase Auth |
| `SUPABASE_STORAGE_SECRET_KEY` | Secret server của project chứa bucket được phép |
| `RAG_STAGING_STORAGE_WRITE_ENABLED` | Mặc định `false`. Chỉ bật `true` cho bucket PDF thử đã được duyệt quyền ghi để thực hiện upload và thay file. |
| `RAG_TRACE_ENABLED` | `true` trong phiên đo; log SSE và thời gian Ollama theo request ID. |

Frontend dùng các biến công khai `VITE_API_BASE_URL`, `VITE_SUPABASE_URL` và `VITE_SUPABASE_PUBLISHABLE_KEY`. Cặp Access, DSN và Storage secret chỉ có ở backend. `RAG_RUNTIME=local` là mặc định, chọn `DATABASE_URL` và Ollama trên loopback, giữ kho file local. Ở staging backend chọn DSN staging riêng. [Kết nối PostgreSQL Render](https://render.com/docs/postgresql-creating-connecting)

## Dữ liệu và nghiệm thu sau khi được duyệt

1. Trên DB thử riêng, xác nhận database/role, extension `vector` và schema migration. Với PostgreSQL thuần, xem phần schema `extensions`, `auth`, role `authenticated` và hàm `auth.uid()` trong README. Chạy `uv run --locked alembic upgrade head` từ `backend` trên DB thử. Giữ DB/corpus Gemini cũ để phục hồi.
2. Ingest PDF được phép qua admin vào DB thử. Index EmbeddingGemma 768 chiều được ghi với profile `ollama:embeddinggemma:latest:768:l2:retrieval-prompts:v1`. Retriever lọc theo profile trước khi xếp hạng. Đối chiếu các bản ghi active và profile trên DB thử. Khi staging đọc PDF đã lưu, hàng version trong DB cần đúng UUID, tên object và hash của bucket; xem [phiên bản file gốc](source-file-versions.md).
3. Sau khi frontend/backend báo deploy đúng SHA trong Render, kiểm `/health/db`, đăng nhập, SSE với câu thiếu dữ kiện và câu hỏi nối tiếp. Thay PDF thử trong admin rồi hỏi lại trong cùng hội thoại. Kiểm preview, mở tab đúng trang và SHA-256 bản tải ở citation của phiên bản trước và sau.
4. Ghi wall time của lượt chưa nạp model và lượt đã nạp. Với lượt từ 10 giây, dùng request ID để đối chiếu log SSE `elapsed_ms`, thời gian query, embed và generation, cùng các trường `total_duration_ms` và `load_duration_ms` do Ollama trả. Chênh giữa thời gian lời gọi và thời gian provider bao gồm đường truyền và xử lý client. Dùng timestamp sự kiện từ trình duyệt và log Render để xem phần thời gian trước khi backend bắt đầu xử lý.

## Phục hồi staging

Trong Render Dashboard của từng dịch vụ đã thay đổi, chọn deploy thành công đã ghi trước đó và dùng **Rollback**. Nếu artefact hết hạn, deploy lại SHA trước với cấu hình tương ứng. Kiểm tra biến backend và environment group của deploy đã phục hồi, đặc biệt DSN, provider embedding và bucket. Rollback dịch vụ không thay đổi trạng thái DB hoặc object; giữ DB/corpus cũ tách riêng để chuyển lại nếu cần. Kiểm lại `/health/db`, đăng nhập và một citation PDF đã biết. [Rollback trên Render](https://render.com/docs/rollbacks)
