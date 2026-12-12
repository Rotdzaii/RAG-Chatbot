# Dùng OpenRouter cho VLU

Xem [các bước phát hành và kiểm tra chỉ mục trên Render](render-openrouter-checklist.md) cho kho đã chuyển sang OpenRouter.

Bản Windows thử dùng `openai/gpt-4.1-mini` cho xử lý câu hỏi và sinh đáp án,
cùng `openai/text-embedding-3-small` ở 768 chiều. Trên Render, đặt cả hai
provider là OpenRouter khi kho Supabase đã có chỉ mục OpenRouter tương ứng.

## 1. Đăng ký, nạp credit và tạo key

1. Mở [OpenRouter](https://openrouter.ai), chọn **Sign up** rồi chọn cách đăng nhập. Nếu chỉ dùng cá nhân, bắt đầu trong workspace mặc định. [Hướng dẫn đăng ký](https://learn.openrouter.ai/courses/what-is-openrouter/create-an-account)
2. Mở [Credits](https://openrouter.ai/settings/credits) và chọn nạp credit. OpenRouter công bố mức nạp từ 5 USD. Với thẻ trên Standard, phí tối thiểu 0,80 USD, nên 5 USD credit khoảng 5,80 USD trước thuế. Kiểm tra số tiền hiện trên màn hình xác nhận. Có thể giữ Auto Recharge ở trạng thái tắt trong đợt thử. [Điều khoản nạp credit](https://openrouter.ai/terms) · [Phí nạp](https://openrouter.ai/blog/simplifying-our-platform-fee/)
3. Mở [API Keys](https://openrouter.ai/settings/keys), chọn workspace rồi bấm **Create**. Đặt tên `vlu-local-test`, đặt **Credit limit** khoảng 1 USD cho lần thử đầu, rồi tạo key. OpenRouter chỉ hiện đầy đủ key một lần. Lưu vào trình quản lý mật khẩu hoặc điền trực tiếp vào `backend/.env` trên máy. Dùng key riêng `vlu-render-staging` khi kiểm trên Render. [Tạo và giới hạn key](https://learn.openrouter.ai/courses/first-request/create-an-api-key)

## 2. Cài trên máy Windows

Bấm `start-dev.bat` trong thư mục gốc của checkout `develop`. Launcher cập
nhật mã bằng `git pull --ff-only origin develop` rồi mở cửa sổ CMD riêng
với commit đang chạy trên tiêu đề. Mở `http://127.0.0.1:5173` sau khi Vite
báo sẵn sàng. Giao diện dùng backend Render cho lịch sử chat và kho tài liệu.
Cửa sổ CMD hiển thị trực tiếp log frontend và lỗi khởi động.

Để kiểm thử bằng backend và kho dữ liệu riêng trên máy, tạo `backend/.env` từ `backend/.env.example` nếu chưa có. Nếu đã có, sửa các dòng sau trong VS Code.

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

Sau khi cài dependencies và nâng cấp schema cho DB thử, mở PowerShell tại thư mục gốc rồi chạy lệnh dưới đây. Nếu giao diện dùng chung Render đang chạy, dừng nó trước để giải phóng cổng 5173.

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\start-dev.ps1
```

Mở `http://127.0.0.1:5173`. Backend local lắng nghe tại cổng 8000. Frontend và backend hiển thị log trực tiếp trong hai cửa sổ CMD riêng. Nhấn Ctrl+C trong cửa sổ tương ứng để dừng từng dịch vụ.

Với PostgreSQL portable, đặt `data/start-dev-postgres.json` trên máy cần tự khởi động cluster. Hai đường dẫn dưới đây tính từ root và cổng phải khớp `DATABASE_URL`. Launcher gọi `pg_ctl` với địa chỉ loopback và chờ `pg_isready`. Với PostgreSQL chạy bằng Windows Service, bỏ qua tệp này.

```json
{
  "bin": "data/postgres/bin",
  "cluster": "data/postgres/cluster",
  "port": 15439
}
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

Để chỉnh độ đa dạng, đặt `RAG_GENERATION_TEMPERATURE` trong `backend/.env`
rồi khởi động lại tiến trình backend. Mặc định là `0`; có thể thử `0.2` và
`0.4`. Riêng lượt hoặc hội thoại đã lưu `diverse_answers=true` dùng
`RAG_DIVERSE_GENERATION_TEMPERATURE` (mặc định `0.5`, phải lớn hơn mức
thông thường và tối đa `2`). Bước phân tích câu hỏi luôn dùng `0`.
Công tắc tìm kiếm lưu `web_search_enabled` và cấp quyền gọi công cụ web.

Hỏi một câu cần nguồn công khai, thử lượt bổ sung địa điểm hoặc thời gian, rồi
kiểm link nguồn sau khi tải lại. OpenRouter tính phí theo lượt dùng công cụ và
token. Chỉ dùng câu hỏi công khai trong smoke test.
[Tài liệu OpenRouter Web Search](https://openrouter.ai/docs/guides/features/server-tools/web-search)

Kiểm `/health/db`. Nạp PDF giả lập V2 trước, hỏi một câu có dẫn chứng và kiểm cả câu thiếu dữ kiện. Đối chiếu token và chi phí thực tế trong [Activity](https://openrouter.ai/activity). Khi thử thay PDF, nạp hai bản qua admin để kiểm câu trả lời, số trang, phiên bản và SHA-256 bản tải.

OpenRouter có profile embedding riêng `openrouter:openai/text-embedding-3-small:768:l2:v1`. Tạo chỉ mục từ PDF trên DB thử. Mặc định `OPENROUTER_MAX_COSINE_DISTANCE=0.56` và tối đa 5 đoạn mỗi lượt truy xuất. Trong bộ PDF giả lập, đoạn ghi định dạng nộp bài ở VL-08 có khoảng cách 0,518 và bị loại ở ngưỡng 0,48. Chạy lại 20 ca chính, 7 ca mới và V2 nếu chỉnh ngưỡng. Kiểm cả các ca chatbot phải báo thiếu dữ kiện.

Lần thử đầu dùng tài liệu giả lập. Khi chạy với tài liệu thật, thao tác embedding gửi văn bản đã tách từ tài liệu, còn phần sinh câu trả lời gửi câu hỏi, ngữ cảnh hội thoại phù hợp và các đoạn đã truy xuất. Dùng dữ liệu được phép gửi tới dịch vụ cloud.

## 4. Cấu hình Render sau khi duyệt

### Biên bản local trên Windows, 04/12/2026

Root chạy nhánh `feature/windows-chat-integration`, tích hợp từ `c75f0af`.
Nhánh `develop` ở `af1fc91`. Công việc OpenAI trước đó được giữ trong
`wip/preserve-root-openai@5108b96`. Thống kê admin đã có từ `d448f4b`;
phần tên file dễ đọc đã có từ `9b2756f`. Bản phát hành tên file riêng ở
`8263755`. Các worktree còn chứa công việc và dữ liệu local, gồm PostgreSQL
portable tại `.worktrees/experiment-local-llm`.

| Cấu hình trên máy nghiệm thu | Kết quả |
|---|---|
| `DATABASE_URL`, `RAG_RUNTIME`, `RAG_SOURCE_FILE_STORAGE` | Root dùng DB OpenRouter trên loopback và lưu tệp trong root. Đã khôi phục bản gốc của PDF trong DB thử theo SHA-256. Cấu hình root cũ có DB từ xa, bản sao ở `backend/.env.pre-openrouter.local` ngoài Git. |
| `RAG_CHAT_PROVIDER`, `RAG_EMBEDDING_PROVIDER`, `RAG_QUERY_MODEL`, `RAG_GENERATION_MODEL`, `OPENROUTER_API_KEY`, `RAG_WEB_SEARCH_ENABLED` | Backend đọc từ `backend/.env`. Hai provider đều là OpenRouter; quyền web cấp hệ thống đã bật. |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `ADMIN_USER_ID`, `SUPABASE_STORAGE_SECRET_KEY` | Backend và frontend trỏ cùng project. Đã đối chiếu ID tài khoản admin qua Auth Admin, đọc thử danh sách và kiểm bucket private. Secret chỉ ở backend. |
| `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` | `frontend/.env` cho local, `frontend/.env.staging.local` cho chế độ staging. Kiểm tra ở cấp tiến trình, user và machine không thấy biến Windows ghi đè các tên trong dotenv đang dùng. |

- Mở launcher hai lần đã dùng lại đúng hai tiến trình ở root; frontend, `/health` và `/health/db` đều trả 200.
- Đã nâng DB thử từ từng revision `8d9636d1c45e`, `3fb38ea85c14`, `4e1c2a9f71d0`, `71cb85df093e` và `bc75e83d4210` tới `872af61ce104`, so schema và thử hạ về `8d9636d1c45e`. DB chạy local ở `872af61ce104`, có RLS cho bảng nháp. Cloud được kiểm trong transaction chỉ đọc ở `8d9636d1c45e`; một PDF cũ dùng tên UUID trả 200, khớp độ dài và SHA-256.
- 422 test backend và 95 test Edge/Playwright đạt, gồm test preview admin có sẵn trên máy. Build và lint frontend đạt. Hai giá trị temperature `0.2` và `0.4` đến đúng payload sinh đáp án trong test HTTP. Mức đa dạng mặc định `0.5`.
- Ca live dùng danh tính giả lập trên loopback, PostgreSQL riêng và OpenRouter thật. Stream của OpenAI đóng trước tín hiệu hoàn tất, một ký tự đã nhận được giữ lại. Bấm ngưng lần hai và replay trả cùng kết quả; lịch sử có hai tin nhắn. Lượt tra thời tiết trả hai nguồn. Lượt thử trước hỏi phiên bản Python mới nhất kết thúc ở bước xác minh và không gọi web. Phí cuối cùng của lượt ngưng chưa xác nhận được từ metadata.
- Log và kết quả máy này nằm tại `data/windows-acceptance/`. Cần hoàn tất phiên đăng nhập trình duyệt với tài khoản thử, đối chiếu cấu hình Render (nhánh, Auto-Deploy, root, instance, lệnh migration/start và log), rồi duyệt trước khi phát hành. Khi có staging riêng đã duyệt ghi, kiểm tra upload PDF tên mới và tải lại so SHA-256.

### Kiểm tra trước khi đưa nhánh lên GitHub

- Hai cách hỏi lại tin nhắn đều được thử qua SSE và PostgreSQL riêng với danh tính giả lập. Ca phản hồi hoàn tất và ca bấm Ngưng trả nguyên văn `xin chào?`. Ca hỏi ở đầu hội thoại báo chưa có tin nhắn trước đó. Playwright kiểm tra hiển thị nguyên văn cả ký tự Markdown và xuống dòng.
- Kiểm thử tra web xác nhận phần trích dẫn xuất hiện giữa luồng vẫn vào câu trả lời cuối, và các trang công cụ tìm được đứng riêng. Khi chạy OpenRouter thật, câu thời tiết có ngày 04/12/2026 trả một trích dẫn. Câu gốc thiếu ngày đã gọi công cụ tìm kiếm và trả `web_citations_missing` vì provider không gửi trích dẫn. T06 ở `0.2` và `0.4` đều trả đúng học kỳ, môn tiên quyết và dẫn trang 1–2, với tìm web tắt.

### Backend Render dùng Supabase hiện tại

`RAG_RUNTIME=render` dùng `DATABASE_URL` hiện có. Backend giữ nguyên host, port,
tên DB và thông tin đăng nhập. Runtime dùng `sslmode=require` khi DSN chưa
chỉ định SSL mode, giữ `verify-ca` hoặc `verify-full` nếu đã cấu hình, và từ
chối các chế độ cho phép kết nối không mã hóa. DSN Supabase đã kiểm tra dùng
pooler chế độ session ở cổng 5432 và có TLS từ client tới pooler.
`RAG_RUNTIME=local` dùng PostgreSQL loopback.
`RAG_RUNTIME=staging` dùng `RAG_STAGING_DATABASE_URL` và bucket thử riêng.

Sau khi xác minh chỉ mục OpenRouter, cấu hình **Environment của backend Render**.
Nếu chat đã dùng OpenRouter, chỉ cần đổi `RAG_EMBEDDING_PROVIDER`. Dùng
[Save only](https://render.com/docs/configure-environment-variables) để áp dụng ở lần deploy kế tiếp.

```dotenv
RAG_RUNTIME=render
RAG_CHAT_PROVIDER=openrouter
RAG_EMBEDDING_PROVIDER=openrouter
RAG_QUERY_MODEL=openai/gpt-4.1-mini
RAG_GENERATION_MODEL=openai/gpt-4.1-mini
RAG_SOURCE_FILE_STORAGE=supabase
```

- `OPENROUTER_API_KEY` cần có trên backend. Cấu hình này chạy được khi thiếu `GEMINI_API_KEY`.
- `OPENROUTER_MAX_COSINE_DISTANCE` mặc định là `0.56`.
- Giữ `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`,
  `SUPABASE_STORAGE_SECRET_KEY` và `ADMIN_USER_ID` của project hiện tại.
  `RAG_SOURCE_FILE_BUCKET` mặc định là `rag-source-files`; giữ giá trị bucket
  đã cấu hình nếu có.
- Đặt `RAG_WEB_SEARCH_ENABLED=true` nếu muốn bật quyền tra web như trên Windows.
  Người dùng vẫn bật quyền cho từng hội thoại.
- Đặt `SUPABASE_AUTH_INVITE_REDIRECT_URL` và đăng ký URL đó trong Supabase Auth
  để gửi lời mời tài khoản. [Cấu hình URL nhận lời mời](../frontend/README-admin.md)

Kiểm tra trước khi chuyển provider và sau khi deploy bằng truy vấn chỉ đọc sau.

```sql
SELECT d.embedding_profile, count(distinct d.id) AS documents,
       count(c.id) AS chunks, count(c.embedding) AS vectors
FROM documents d LEFT JOIN chunks c ON c.document_id = d.id
WHERE d.is_active
GROUP BY d.embedding_profile;
```

Các nguồn đang bật cần đủ vector có profile `openrouter:openai/text-embedding-3-small:768:l2:v1`.
Gemini cũng dùng 768 chiều nhưng vector thuộc không gian khác. Khi chuyển đổi, tạo
vector mới từ văn bản từng đoạn đã duyệt, xác minh ID và nội dung chưa thay đổi,
rồi ghi vector cùng profile trong một giao dịch. Giữ nguyên phiên bản tệp và trang.
Để quay về Gemini cần khôi phục đồng thời vector cũ và biến môi trường.

Trong tab **Tạm ngưng**, khi chọn nguồn có chỉ mục cũ, giao diện báo số tài liệu cần gửi
tới OpenRouter. Bấm **Mở lại** để tạo chỉ mục cho các nguồn đã chọn. Nguồn vẫn
tạm ngưng nếu tạo chỉ mục thất bại. Nguồn đã có chỉ mục phù hợp được bật trực tiếp.

[Kết nối Supabase PostgreSQL](https://supabase.com/docs/guides/database/connecting-to-postgres#ssl)

#### Schema cần duyệt trước khi phát hành

Bản phát hành có quản lý tài khoản dùng Alembic head `c92e5b614f38`.
DB đã chạy phiên bản có luồng Ngưng trả lời ở `872af61ce104` sẽ áp dụng
revision quản lý tài khoản. Bảng dưới ghi lại đường nâng cấp cho các DB
còn ở `8d9636d1c45e`.

| Revision | Thay đổi cần duyệt |
|---|---|
| `3fb38ea85c14` | Thêm `conversations.diverse_answers`, mặc định tắt. |
| `bc75e83d4210`, `4e1c2a9f71d0`, `a7216c09ef35` | Thêm `source_file_versions.storage_object_key` nullable và hợp nhất hai lịch sử migration. |
| `71cb85df093e` | Thêm `conversations.web_search_enabled` mặc định tắt và `messages.web_answer`, `messages.pending_web_question`. |
| `872af61ce104` | Thêm `messages.stop_details` và bảng `question_drafts` có RLS. |
| `c92e5b614f38` | Với DB có `auth.users`, thêm schema/hàm kiểm trạng thái tài khoản và RLS hạn chế truy cập vào `conversations`, `messages`. |

### Phát hành staging với DB thử riêng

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
