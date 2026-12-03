# Dùng OpenRouter cho VLU

OpenRouter chạy cả model trả lời và embedding. Cặp thử nghiệm ban đầu dùng `openai/gpt-4.1-mini` cho xử lý câu hỏi và sinh đáp án, cùng `openai/text-embedding-3-small` ở 768 chiều. Render chạy backend và frontend. Supabase giữ dữ liệu và PDF.

## 1. Đăng ký, nạp credit và tạo key

1. Mở [OpenRouter](https://openrouter.ai), chọn **Sign up** rồi chọn cách đăng nhập. Nếu chỉ dùng cá nhân, bắt đầu trong workspace mặc định. [Hướng dẫn đăng ký](https://learn.openrouter.ai/courses/what-is-openrouter/create-an-account)
2. Mở [Credits](https://openrouter.ai/settings/credits) và chọn nạp credit. OpenRouter công bố mức nạp từ 5 USD. Với thẻ trên Standard, phí tối thiểu 0,80 USD, nên 5 USD credit khoảng 5,80 USD trước thuế. Kiểm tra số tiền hiện trên màn hình xác nhận. Có thể giữ Auto Recharge ở trạng thái tắt trong đợt thử. [Điều khoản nạp credit](https://openrouter.ai/terms) · [Phí nạp](https://openrouter.ai/blog/simplifying-our-platform-fee/)
3. Mở [API Keys](https://openrouter.ai/settings/keys), chọn workspace rồi bấm **Create**. Đặt tên `vlu-local-test`, đặt **Credit limit** khoảng 1 USD cho lần thử đầu, rồi tạo key. OpenRouter chỉ hiện đầy đủ key một lần. Lưu vào trình quản lý mật khẩu hoặc điền trực tiếp vào `backend/.env` trên máy. Dùng key riêng `vlu-render-staging` khi kiểm trên Render. [Tạo và giới hạn key](https://learn.openrouter.ai/courses/first-request/create-an-api-key)

## 2. Cài trên máy Windows

Làm việc trong worktree của `feature/openrouter`. Tạo `backend/.env` từ `backend/.env.example` nếu chưa có. Nếu đã có, sửa các dòng sau trong VS Code.

```dotenv
RAG_RUNTIME=local
RAG_CHAT_PROVIDER=openrouter
RAG_EMBEDDING_PROVIDER=openrouter
RAG_QUERY_MODEL=openai/gpt-4.1-mini
RAG_GENERATION_MODEL=openai/gpt-4.1-mini
OPENROUTER_MAX_COSINE_DISTANCE=0.56
OPENROUTER_API_KEY=<key vừa tạo>
DATABASE_URL=<DSN PostgreSQL thử riêng trên loopback>
RAG_SOURCE_FILE_STORAGE=local
```

Điền DSN của DB thử mới trên PostgreSQL có pgvector. Có thể dùng cùng máy chủ PostgreSQL đã dùng để thử Ollama với tên DB riêng, ví dụ `rag_openrouter_test`. Xem [README](../README.md) để chuẩn bị schema và role cho PostgreSQL thuần. Nếu kiểm giao diện đăng nhập, điền biến Supabase Auth phía backend và frontend theo hai tệp `.env.example` và dùng tài khoản thử.

Mở PowerShell tại worktree và chạy:

```powershell
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked uvicorn main:app --host 127.0.0.1 --port 8000
```

Nếu cần giao diện, mở PowerShell khác tại worktree, chạy `cd frontend`, `npm ci` và `npm run dev`. Mở URL do Vite in ra. Backend mặc định dùng localhost cổng 8000 cho cấu hình frontend mẫu.

## 3. Nghiệm thu trước Render

Đặt `RAG_WEB_SEARCH_ENABLED=true` trong môi trường backend thử nếu cần nghiệm thu tra web.
Người dùng bật **Tài khoản → Cài đặt → Mở rộng tìm kiếm** cho từng cuộc trò chuyện.
Hỏi một câu cần nguồn công khai, thử lượt bổ sung địa điểm hoặc thời gian, rồi
kiểm link nguồn sau khi tải lại. OpenRouter tính phí theo lượt dùng công cụ và
token. Chỉ dùng câu hỏi công khai trong smoke test.
[Tài liệu OpenRouter Web Search](https://openrouter.ai/docs/guides/features/server-tools/web-search)

Kiểm `/health/db`. Nạp PDF giả lập V2 trước, hỏi một câu có dẫn chứng và kiểm cả câu thiếu dữ kiện. Đối chiếu token và chi phí thực tế trong [Activity](https://openrouter.ai/activity). Khi thử thay PDF, nạp hai bản qua admin để kiểm câu trả lời, số trang, phiên bản và SHA-256 bản tải.

OpenRouter có profile embedding riêng `openrouter:openai/text-embedding-3-small:768:l2:v1`. Tạo chỉ mục từ PDF trên DB thử. Mặc định `OPENROUTER_MAX_COSINE_DISTANCE=0.56` và tối đa 5 đoạn mỗi lượt truy xuất. Trong bộ PDF giả lập, đoạn ghi định dạng nộp bài ở VL-08 có khoảng cách 0,518 và bị loại ở ngưỡng 0,48. Chạy lại 20 ca chính, 7 ca mới và V2 nếu chỉnh ngưỡng. Kiểm cả các ca chatbot phải báo thiếu dữ kiện.

Lần thử đầu dùng tài liệu giả lập. Khi chạy với tài liệu thật, thao tác embedding gửi văn bản đã tách từ tài liệu, còn phần sinh câu trả lời gửi câu hỏi, ngữ cảnh hội thoại phù hợp và các đoạn đã truy xuất. Dùng dữ liệu được phép gửi tới dịch vụ cloud.

## 4. Cấu hình Render sau khi duyệt

Giữ PR có base `develop` ở draft trong giai đoạn kiểm local. Ghi SHA và deploy ID frontend/backend đang live, cùng cấu hình DB và bucket cần phục hồi. Sau khi được duyệt, nhập các biến sau ở **Environment của backend**.

| Biến | Giá trị |
| --- | --- |
| `RAG_RUNTIME` | `staging` |
| `RAG_CHAT_PROVIDER`, `RAG_EMBEDDING_PROVIDER` | `openrouter` cho cả hai |
| `OPENROUTER_API_KEY` | Key riêng cho backend staging |
| `RAG_QUERY_MODEL`, `RAG_GENERATION_MODEL` | `openai/gpt-4.1-mini` |
| `OPENROUTER_MAX_COSINE_DISTANCE` | `0.56` mặc định |
| `RAG_STAGING_DATABASE_URL` | PostgreSQL thử riêng, pgvector, TLS nếu kết nối từ xa |
| `RAG_SOURCE_FILE_STORAGE`, `RAG_SOURCE_FILE_BUCKET` | `supabase` và bucket private thử đã được phép |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_STORAGE_SECRET_KEY`, `ADMIN_USER_ID` | Project và tài khoản thử, secret Storage dành cho backend |
| `RAG_STAGING_STORAGE_WRITE_ENABLED` | Mặc định `false`. Chỉ bật cho bucket PDF thử được phép ghi. |

Giữ `OPENROUTER_API_KEY` trong backend. Các biến `VITE_*` dùng cho frontend có thể xuất hiện trong bản build công khai. Ở chế độ OpenRouter, backend gọi thẳng dịch vụ HTTPS OpenRouter. Các giá trị `OLLAMA_BASE_URL` và Cloudflare Access chỉ dùng ở chế độ Ollama. Kiểm lại login, SSE, thay PDF, mở đúng trang và SHA-256 trên staging trước khi quay demo.
