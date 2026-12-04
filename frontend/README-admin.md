# Giao diện quản trị

Chạy frontend bằng `npm run dev`. Khi mở `/` hoặc `/login` với phiên còn hợp lệ,
admin vào trang tổng quan `/admin`, tài khoản thường vào `/chat`.

Frontend dùng `GET /auth/session` để xác nhận quyền của tài khoản đang đăng nhập.
Backend xác minh Bearer token và trả vai trò của chính tài khoản đó. Trong lúc
chờ xác nhận, ứng dụng hiển thị màn hình tải. Lỗi mạng hoặc 5xx cho phép thử lại.

Mọi đường dẫn dưới `/admin` đều kiểm tra quyền trước khi hiển thị giao diện.
Khách được đưa đến `/login`, tài khoản thường được đưa về `/chat`. Sau đăng nhập,
admin có thể quay lại trang quản trị hợp lệ đã mở trước đó. Đường dẫn cũ
`/admin/notifications` đưa admin về danh sách nguồn.

Backend xác thực Bearer token và quyền trên từng request quản trị. Khi request
trả 401, ứng dụng yêu cầu đăng nhập lại. Khi request trả 403 do mất quyền quản
trị, ứng dụng đưa tài khoản về `/chat` và giữ phiên đăng nhập.

## Đối chiếu tài khoản chưa được nhận là admin

`backend/auth.py:get_authenticated_user()` xác minh token bằng Supabase
`auth.get_claims()`, lấy UUID ở claim `sub`. `require_admin()` so UUID này với
`Settings.admin_user_id`, được cấu hình bởi `ADMIN_USER_ID` phía backend.
Thiếu cấu hình trả 503; UUID khác trả 403. Email như `admin@gmail.com` không
tự cấp quyền quản trị.

Đối chiếu tại máy, không chia sẻ giá trị `.env` hay access token:

1. Trong Supabase Dashboard của project đang dùng, mở Authentication → Users,
   tìm tài khoản đăng nhập và xem User UID.
2. Tự mở cấu hình backend bằng trình soạn thảo, đối chiếu `ADMIN_USER_ID` với
   UID trên. Kiểm tra frontend/backend cùng project Supabase và backend đã
   được khởi động bằng cấu hình mong muốn. Không đưa UUID cấu hình vào frontend.
3. Nếu vẫn 403, đối chiếu User UID đang đăng nhập (thông tin user của phiên
   Supabase trên máy) với tài khoản vừa kiểm tra. Không lấy email hoặc metadata
   do người dùng sửa được làm bằng chứng quyền.

Việc rà soát không đọc/in `.env`, sửa quyền hay thay cấu hình này.

Các API được nối:

- Trong **Quản trị → Tài khoản**, `GET /admin/accounts` nhận `page`, `per_page` và bộ lọc `email`, rồi trả danh sách cùng `has_next`. Backend dùng `SUPABASE_URL` và khóa project `SUPABASE_STORAGE_SECRET_KEY` để đọc Supabase Auth Admin. Trình duyệt chỉ gửi token đăng nhập của admin.
- `GET /admin/knowledge-sources`: trả `{ items, total, limit, offset }`, lọc loại file/URL,
  `is_active`, `category` và `audience`.
- `GET /admin/knowledge-sources/{id}`: thông tin chi tiết nguồn.
- `GET /admin/knowledge-sources/{id}/file`: tải PDF/TXT gốc của bản hiện tại.
- `POST /documents`: thêm PDF/TXT, multipart field `file` và metadata tùy chọn,
  có Bearer token; trình duyệt tự đặt multipart boundary.
- `POST /admin/knowledge-sources/url`: JSON `{ url, category?, audience? }`.
- `PUT /admin/knowledge-sources/{id}/file`: thay file.
- `POST /admin/knowledge-sources/{id}/refresh`: cập nhật URL theo yêu cầu admin.
- `DELETE /admin/knowledge-sources/{id}`: xóa sau xác nhận.
- `PATCH /admin/knowledge-sources/{id}/metadata`: sửa riêng category/audience, không re-index.
- `PATCH /admin/knowledge-sources/{id}/status`: JSON `{ is_active: boolean }`;
  trả `{ id, is_active, updated_at }`.

Upload trả `{ document_id, filename, chunk_count }`; thay file hoặc refresh trả
thêm `status: "updated" | "unchanged"`. Xóa thành công trả 204, không đọc JSON.
Sửa metadata trả `{ id, category, audience, updated_at }`. Các request quản trị
đều có Bearer token và yêu cầu quyền admin.

Menu URL có “Mở URL gốc”. Nút tải tệp trong Admin dùng ID tài liệu và lấy
bản hiện tại. Citation mở tệp gốc theo đúng ID phiên bản qua
`/source-files/{version_id}`.

Trong Thêm nguồn, mục Thông tin bổ sung có “Phân loại” (`category`) và “Đối tượng” (`audience`).
Đây là nhãn tự do, không mặc định đại diện cho ngành học hoặc khóa sinh viên.
Nút “Sửa thông tin” ở từng nguồn chỉ gửi trường đã thay đổi; xóa nội dung trường
sẽ gửi `null` để xóa nhãn. Bộ lọc metadata ở đầu danh sách khớp chính xác giá
trị chuẩn hóa, có phân biệt hoa–thường; “Xóa bộ lọc” trở về mọi nguồn,
gồm nguồn chưa gán nhãn. Thay file và cập nhật URL giữ metadata đang có.

Tắt/bật nguồn cần xác nhận; thay file, refresh URL và sửa metadata vẫn giữ trạng
thái tắt. Bật lại nguồn chỉ áp dụng cho câu hỏi mới; câu trả lời và citation đã
lưu giữ nguyên. Không có tiến trình ingestion theo
giai đoạn từ backend; UI hiển thị trạng thái đang chờ và kết quả request đồng
bộ. URL chỉ được cập nhật khi admin chủ động chọn Cập nhật URL; không còn checker
hoặc thông báo thay đổi nội dung. Không tự retry thao tác ghi khi
có lỗi; nên tải lại danh sách trước khi gửi lại nếu không rõ kết quả request.

## Dùng chung kho tài liệu với staging

Admin trên máy và Admin trên Render dùng chung danh sách, chỉ mục và PDF khi
cả hai gọi cùng API staging. Tạo `frontend/.env.staging.local` từ
`frontend/.env.example`, đặt `VITE_API_BASE_URL=https://rag-chatbot-9t8s.onrender.com`
và điền URL cùng publishable key của project Supabase Auth trên staging.
Chạy `npm run dev -- --mode staging --port 5173 --strictPort` từ `frontend`.
Trang Admin dùng chung API staging với các trang khác trong phiên Vite này.

Hai giao diện đọc cùng bản ghi sau khi bấm **Tải lại danh sách**. Để kiểm cả
hai chiều, đăng mỗi nơi một PDF thử rồi kiểm ID tài liệu, số chunk, trang
trích dẫn và SHA-256 của PDF tải xuống ở giao diện kia. Lỗi tải lên phân
biệt giới hạn embedding, kho chỉ đọc, lỗi lưu tệp và lỗi cơ sở dữ liệu.
Kho thử dùng chung cần quyền ghi và một chỉ mục tương thích với model
embedding của backend đang phục vụ. Xem [cấu hình OpenRouter trên Render](../docs/openrouter-setup.md).

## Kiểm tra bằng fixture

```powershell
cd frontend
npm run test:admin
npm run test:chat
npm run test:source-files
npm run lint
npm run build
```

Playwright dùng Microsoft Edge headless đã cài trên máy. Cấu hình test khởi động
Vite tại `127.0.0.1:5178`, đặt Auth/API thành địa chỉ fixture và chặn các request
ngoài dev server hoặc mock. Không chạy backend, không kết nối DB/provider/URL
VLU thật. Auth session và tài liệu đều là fixture.

Ảnh Admin nằm trong `data/admin-review/`; kết quả test mặc định nằm trong
`data/chat-progress-review/test-results/` (được `data/*` ignore). Có thể dùng
`ADMIN_REVIEW_DIR` và `CHAT_REVIEW_DIR` để chuyển artifact sang thư mục tạm.
GSAP chỉ dùng cho chuyển trang/hộp thoại, tắt theo `prefers-reduced-motion` và
cleanup bằng `matchMedia.revert()` khi unmount. Module admin được tải riêng,
không đưa GSAP vào đường tải ban đầu của chat.
