# P5 — vòng đời nguồn tri thức

Các thao tác sau dùng JWT admin hiện có. Mọi đường dẫn đều bắt đầu bằng
`/admin/knowledge-sources`.

| Thao tác | Đường dẫn | Kết quả |
| --- | --- | --- |
| Thay file đã nạp | `PUT /{source_id}/file` (`multipart/form-data`, field `file`) | Giữ document ID, thay file/chunks khi cần; chỉ PDF/TXT, tối đa 10 MiB. |
| Tạm ngưng nguồn | `PATCH /{source_id}/status` với `{"is_active":false}` | Loại nguồn khỏi truy xuất mới, giữ index và phiên bản tệp. |
| Xóa nguồn | `DELETE /{source_id}` | `204`; document và chunks được xóa trong cùng transaction. |

API thay file trả `document_id`, `filename`, `chunk_count`, `status`
(`updated` hoặc `unchanged`). `404` là ID không có; `409` là sai loại nguồn,
hoặc cập nhật cạnh tranh; `422` là text/chunk không hợp lệ. Nạp URL mới vẫn
dùng `POST /url` và xử lý lỗi kích thước, loại nội dung và kết nối. Lỗi
index/database trả `503` và không công bố thông tin kết nối/provider.

## Quy tắc cập nhật

1. Đọc nguồn và xác nhận đây là nguồn file.
2. So SHA-256 **bytes nguồn**, MIME, embedding profile và chunking profile.
   Nếu tất cả khớp và còn chunks, bỏ qua extraction/embedding. Đổi tên file
   cập nhật `filename`.
3. Nếu cần re-index, giải mã/chia chunk/tạo embeddings trước khi sửa dữ liệu.
   Không giữ khóa hàng trong thời gian gọi provider. Sau đó khóa lại hàng,
   kiểm tra nguồn có bị thay đổi trong lúc xử lý hay không. Nếu có, trả `409`.
4. Trong cùng transaction, xóa chunks cũ, thêm chunks/vector mới, cập nhật
   content hash, index profile, metadata rồi commit. Lỗi trước commit rollback;
   truy vấn không thấy một tập chunks đã xóa dở. Không sinh document ID mới.

Xóa dùng cascade `documents` → `chunks`. Nội dung câu trả lời và citation JSON
trong **lịch sử hội thoại đã lưu** vẫn là bản ghi lịch sử; không tự xóa hoặc
cập nhật chúng khi một nguồn bị thay thế/xóa. Các link đến nguồn đó trong lịch
sử có thể không còn mở được sau khi xóa nguồn.

## Kiểm chứng và giới hạn

- Test offline bao phủ bỏ qua embed khi không đổi, thay chunks đúng thứ tự,
  rollback khi embed/commit lỗi, từ chối cập nhật cạnh tranh, quyền admin,
  giới hạn file, kiểm tra URL và xóa. Test không gọi PostgreSQL/Gemini thật.
- Trước khi thử thay file trên nguồn chính, xác minh trên một file thử nghiệm:
  `document_id` giữ nguyên, hash/profile đúng, số vector 768 chiều đủ, retrieval
  trả chunks mới và không còn chunks cũ. Thử lỗi index để xác nhận chunks cũ
  vẫn dùng được. Chỉ sau đó mới thực hiện vòng đời trên corpus chính.
- Lệnh embed chạy ngoài transaction thay file. Nếu cập nhật cạnh tranh, chi phí
  embed có thể đã phát sinh trước khi trả `409`.
