# Phát hành bản kiểm tra chỉ mục trên Render

Áp dụng cho bản nâng cấp từ `22b652a` khi ba PDF đang dùng trên Supabase đã có chỉ mục OpenRouter. Phiên bản này không có migration mới. Không cần tải lại ba PDF, tạo lại vector hay sửa kho thử local.

## 1. Kiểm tra OpenRouter

1. Vào [Credits](https://openrouter.ai/settings/credits) trong đúng tài khoản hoặc workspace, xem số dư khả dụng. Nếu không còn đủ cho yêu cầu, kiểm tra [Activity](https://openrouter.ai/activity) và cân nhắc nạp thêm theo nhu cầu.
2. Vào [Keys](https://openrouter.ai/settings/keys), tìm khóa backend đang dùng. Xem giới hạn chi tiêu và chu kỳ đặt lại nếu có. Chỉ đổi khóa khi cần. Giữ khóa trong phần Environment của backend và tránh đưa vào Git, ảnh chụp hoặc biến `VITE_*`.
3. Trang quản trị gọi [API kiểm tra hạn mức](https://openrouter.ai/docs/api/reference/limits) bằng chính khóa backend. Console ghi cảnh báo khi còn tối đa 10% hạn mức của khóa hoặc ngân sách hiệu lực do API trả về. Nếu khóa không đặt trần riêng, vẫn phải xem số dư tài khoản ở Credits. Không cần Management Key.

## 2. Kiểm tra backend trước khi deploy

Trong [Render Dashboard](https://dashboard.render.com/), chọn web service backend (tên miền đã ghi trong dự án là `rag-chatbot-9t8s.onrender.com`). Xác nhận GitHub repo `Rotdzaii/RAG-Chatbot` và nhánh `develop` trong Settings. Ghi lại commit đang chạy và các biến sắp sửa để có thể quay lại. Mở **Environment → Environment Variables → Edit**.

| Biến | Giá trị cần có |
| --- | --- |
| `RAG_RUNTIME` | `render` |
| `RAG_CHAT_PROVIDER` | `openrouter` |
| `RAG_EMBEDDING_PROVIDER` | `openrouter` |
| `OPENROUTER_API_KEY` | Khóa OpenRouter đang dùng trên backend |
| `RAG_QUERY_MODEL` | `openai/gpt-4.1-mini` |
| `RAG_GENERATION_MODEL` | `openai/gpt-4.1-mini` |
| `OPENROUTER_MAX_COSINE_DISTANCE` | Tùy chọn, mặc định `0.56` |

- Đặt rõ `RAG_EMBEDDING_PROVIDER`. Nếu bỏ biến này, mặc định trong mã là `gemini`. Mô hình embedding OpenRouter cố định trong mã là `openai/text-embedding-3-small` với 768 chiều.
- Giữ nguyên `DATABASE_URL`, bộ biến Supabase, cấu hình tài khoản, bucket, Storage và đăng nhập. Giữ nguyên `VITE_API_BASE_URL` nếu frontend đang gọi đúng backend.
- `GEMINI_API_KEY` có thể để nguyên khi cả hai provider đều là OpenRouter. Sau khi kiểm tra xong, có thể xóa riêng biến này trên backend nếu không còn dùng. Kiểm tra nhóm biến dùng chung trước khi sửa. Không cần thu hồi khóa Gemini của dự án khác.
- Nếu sửa biến, chọn **Save only**. Render áp dụng chúng ở lần deploy tiếp theo. **Save and deploy** dùng bản build hiện có. Xem [cách lưu biến của Render](https://render.com/docs/configure-environment-variables).

## 3. Phát hành

1. Mở **Deploys → Manual Deploy → Deploy latest commit** cho backend khi HEAD của `develop` đúng bằng commit merge đã báo. Nếu đã thấy đúng commit ở trạng thái **Live** và không có biến đang chờ áp dụng, bỏ qua lần deploy trùng. Nếu nhánh đã tiến xa hơn, **Deploy a specific commit** cho phép chọn đúng SHA nhưng sẽ tắt auto-deploy cho dịch vụ đó. Xem [hướng dẫn deploy của Render](https://render.com/docs/deploys).
2. Chờ **Live**, so lại SHA, mở [health](https://rag-chatbot-9t8s.onrender.com/health) và [health/db](https://rag-chatbot-9t8s.onrender.com/health/db). Cả hai cần trả `{"status":"ok"}`. Hai đường dẫn chỉ xác nhận backend và kết nối DB.
3. Chọn dịch vụ frontend `vlu-assistant.onrender.com`, xác nhận `develop`, deploy cùng SHA và chờ **Live**. Tải lại tab trình duyệt để nhận giao diện mới.

## 4. Xác nhận dữ liệu và câu trả lời

Dùng tài khoản admin vào [Quản lý tài liệu](https://vlu-assistant.onrender.com/admin/sources). Mở **F12 → Console**, bật mức **Warnings** và **Errors**, lọc theo `[RAG]` rồi tải lại danh sách. Hệ thống cũng kiểm tra khi mở trang và sau khi cập nhật kho. Trang quản lý không hiển thị bảng chẩn đoán. Nếu không có vấn đề, Console không ghi thêm dòng nào cho hai kiểm tra này.

- Nếu thấy `rag-health · warnings[0]`, vào **Network → rag-health → Response** và xem phần tử đầu tiên trong `warnings` để biết tên file. Các mã `major`, `code`, `cohort` lần lượt chỉ thông tin ngành, mã ngành và khóa hoặc năm tuyển sinh chưa nhận diện được. Số vector tương thích bằng tổng số đoạn vẫn có thể đi kèm các cảnh báo này.
- Xem `compatible_vectors`, `chunks` và `profile` trong cùng phản hồi. Số liệu thay đổi theo kho. Kiểm tra này không phát hiện được trang bị bỏ qua khi trích xuất nếu thứ tự đoạn vẫn liên tục.
- Xem **Network → openrouter-budget → Response** để đối chiếu trạng thái hạn mức. Không chia sẻ phần Headers chứa thông tin xác thực.

Khi thêm hoặc thay file, hệ thống kiểm tra cả **Đang sử dụng** và **Tạm ngưng**. Tên trùng sau chuẩn hóa Unicode, chữ hoa/thường và khoảng trắng hoặc tệp có cùng SHA-256 đều bị chặn. Dùng **Mở lại** nếu file cũ đang tạm ngưng, **Thay file** nếu cần cập nhật tài liệu đó hoặc đổi tên nếu hai tài liệu khác nhau bị trùng tên. Quy tắc áp dụng cho phiên bản hiện tại của file, không áp dụng cho liên kết và các phiên bản cũ. Việc kiểm tra không tự xóa các bản trùng đã có.

Dùng tài khoản người dùng thường, mở [Chat](https://vlu-assistant.onrender.com/chat) và thử từng câu trong cuộc trò chuyện mới.

| Câu thử | Kết quả cần thấy |
| --- | --- |
| Mã ngành đào tạo của ngành Quản trị kinh doanh K26 và ngành Kỹ thuật phần mềm K26 lần lượt là gì? | Theo hai PDF trong kho, lần lượt 7340101 và 7480103, mỗi mã trích đúng tệp trang 1. |
| What is the major code for Industrial Design K27? | Tiếng Anh, 7210402, có căn cứ trang 1 và 39 trong cùng tệp. |
| Mã ngành Thiết kế công nghiệp K29 là gì? | Báo thiếu dữ kiện, không lấy mã K27. |
| What is the major code and training duration for Software Engineering at Van Lang University? | Tiếng Anh, 7480103, 4 năm và trích dẫn. |
| Học phần Tin học ứng dụng 2 thuộc ngành Thiết kế công nghiệp có bao nhiêu tín chỉ, được giảng dạy vào học kỳ nào và sinh viên được học những nội dung gì? | 2 tín chỉ, học kỳ 4, nội dung có SolidWorks, đối chiếu kế hoạch trang 35. |

Hai câu cuối kiểm tra cả dịch vụ AI. Các câu tra mã có ngành và khóa rõ ràng có thể chạy trực tiếp từ tài liệu. Xem thêm bộ câu đầy đủ ở [bộ kiểm thử hồi quy](../evals/smoke/rag-regression.json).

## 5. Khi thấy cảnh báo

- **Thiếu vector hoặc khác cấu hình**. Kiểm tra đúng provider trước. Nếu văn bản đã đủ và được phép gửi tới OpenRouter, tạm ngưng riêng file bị lỗi, vào **Tạm ngưng**, tích đúng file, đọc số lượng sẽ gửi và bấm **Mở lại**. Việc này gửi văn bản để tạo lại chỉ mục và có thể phát sinh phí. Mỗi lần thao tác xử lý tối đa hai file cùng lúc khi cần tạo lại vector. Nếu tạo thất bại, file đó vẫn tạm ngưng. Chỉ thử lại các mục lỗi. 43 nguồn tạm ngưng cũ có thể giữ nguyên.
- **Thiếu đoạn, thiếu trường, trùng hoặc mâu thuẫn**. Đối chiếu bản gốc, lớp văn bản OCR, tên ngành, mã ngành, khóa, năm tuyển sinh và phiên bản. Tạm ngưng bản trùng hoặc sai sau khi xác nhận. Dùng **Thay file** với bản đã sửa nếu cần. Tạo vector từ văn bản thiếu sẽ không bổ sung thông tin gốc.
- **401 hoặc 403**. Kiểm tra đúng khóa, quyền dùng model và chính sách hạn mức. **402** có thể do số dư, trần chi tiêu hoặc ngân sách cho các yêu cầu đang chạy. Xem [hướng dẫn OpenRouter](https://openrouter.ai/docs/api/reference/limits) trước khi nạp tiền. Với **429** hoặc hết thời gian, chờ rồi thử lại từng yêu cầu. Hạn chế gửi đồng thời nhiều file.
- **Cần quay lại bản trước**. Nếu bản trước là `22b652a` và kho vẫn dùng OpenRouter, giữ nguyên provider và khôi phục đúng bản backend, frontend cũ. Chỉ quay về Gemini khi có bộ vector Gemini tương ứng với đúng phiên bản tài liệu và khóa Gemini còn dùng được. Hai mô hình cùng số chiều vẫn tạo ra các không gian vector khác nhau.
