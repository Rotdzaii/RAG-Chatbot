# VLU Guide

VLU Guide là chatbot giúp sinh viên Trường Đại học Văn Lang tra cứu chương trình đào tạo theo ngành và khóa học. Sinh viên có thể hỏi về học phần, số tín chỉ hay học kỳ, rồi mở đúng trang PDF được trích dẫn để kiểm tra câu trả lời.

Ví dụ, *“Khóa luận tốt nghiệp ngành Quản trị kinh doanh K27 có bao nhiêu tín chỉ?”*

Với câu hỏi về tài liệu, hệ thống dùng **RAG** để tìm các đoạn liên quan trong kho tài liệu mà người hỏi được phép truy cập. Chatbot dùng những đoạn này làm căn cứ trả lời và báo khi chưa tìm thấy đủ thông tin.

## AI và quyền kiểm soát dữ liệu

**Mục tiêu chính của nhóm là vận hành toàn bộ hệ thống trên hạ tầng do nhóm quản lý**, để tài liệu, câu hỏi và lịch sử hội thoại chỉ được xử lý và lưu trữ trong phạm vi nhóm kiểm soát.

### Hệ thống hiện tại

Bản triển khai thử nghiệm dùng dịch vụ AI của bên thứ ba qua **OpenRouter**. Khi lập chỉ mục, backend gửi văn bản trích từ tài liệu để tạo vector tìm kiếm (embedding). Khi hỏi đáp, câu hỏi, phần lịch sử liên quan và các đoạn tài liệu được chọn có thể được gửi đến mô hình để xử lý và sinh câu trả lời.

Ứng dụng thử nghiệm chạy trên Render và dùng Supabase để lưu dữ liệu và tệp PDF. **Ở giai đoạn này, dữ liệu vẫn có thể đi ra ngoài hạ tầng của nhóm.** Chỉ nên dùng tài liệu được phép xử lý qua các dịch vụ này.

## Định hướng phát triển

Nhóm hướng đến ba mục tiêu chính là tự vận hành AI, phục vụ nhiều sinh viên cùng lúc và trả lời đáng tin cậy qua nhiều lượt hội thoại. Các phần dưới đây mô tả kế hoạch và thử nghiệm của nhóm.

| Hạng mục | Mục tiêu |
|---|---|
| Local AI | Tự vận hành LLM và embedding, kiểm soát dữ liệu nội bộ |
| PDF Normalization | Chuẩn hóa tài liệu, bảo toàn bảng biểu và cấu trúc dữ liệu |
| Hybrid Search | Kết hợp BM25 và pgvector |
| Relevance Filtering | Lọc bằng chứng và hạn chế trả lời sai |
| Contextual Retrieval | Nghiên cứu [phương pháp truy xuất theo ngữ cảnh của Anthropic](https://www.anthropic.com/engineering/contextual-retrieval) |
| Deterministic Calculation | Thực hiện phép tính bằng Python để tăng độ chính xác |
| Multi-document QA | Cải thiện khả năng tổng hợp nhiều tài liệu |
| Langfuse | Giám sát và đánh giá chất lượng RAG |
| Automated Evaluation | Tự động kiểm thử và đánh giá hồi quy |
| [`RAG live staging`](#kiểm-thử-trước-khi-merge) | Kiểm tra câu trả lời và trích dẫn trên môi trường staging trước khi merge vào `develop` |

### 1. Phát triển AI nội bộ

- **Tự vận hành mô hình.** Nhóm đã [thử nghiệm Ollama cục bộ](#thử-nghiệm-ollama-cục-bộ). Bước tiếp theo là chọn mô hình tạo embedding và mô hình ngôn ngữ phù hợp với tiếng Việt, chất lượng trích dẫn và phần cứng của nhóm.
- **Kiểm soát toàn bộ dữ liệu.** Đưa ứng dụng, xác thực, cơ sở dữ liệu, PDF gốc, lịch sử hội thoại, nhật ký và bản sao lưu về hạ tầng nội bộ.
- **Kiểm tra kết nối ra ngoài.** Tắt tìm kiếm web, chặn kết nối ra ngoài và theo dõi lưu lượng khi tải PDF, lập chỉ mục và hỏi đáp. Kiểm tra cả trường hợp mô hình nội bộ gặp lỗi để bảo đảm hệ thống không tự gửi dữ liệu sang dịch vụ khác.

### 2. Nâng cao khả năng chịu tải

- **Mô phỏng giờ cao điểm.** Tăng dần số sinh viên tra cứu đồng thời trong kịch bản đăng ký học phần. Đo số yêu cầu xử lý mỗi phút, tỷ lệ lỗi, thời gian đến khi hiển thị phần trả lời đầu tiên và tổng thời gian xử lý.
- **Tách xử lý tài liệu khỏi hỏi đáp.** Thử đưa OCR, tạo embedding và lập chỉ mục vào hàng đợi xử lý nền. Đo thời gian phản hồi của chatbot khi quản trị viên tải lên nhiều PDF.
- **Xử lý quá tải.** Giới hạn số yêu cầu đồng thời theo năng lực của mô hình và cơ sở dữ liệu. Báo cho người dùng khi cần chờ, cho phép hủy và tránh tạo tin nhắn trùng khi thử lại.

### 3. Làm khôn AI

> **Sinh viên** — Ngành Thiết kế công nghiệp K27 có những vị trí việc làm nào sau tốt nghiệp?
>
> **Hỏi tiếp** — Còn K28 thì sao?

Ở lượt thứ hai, chatbot cần giữ đúng ngành và chủ đề việc làm, đổi khóa sang K28 rồi tra lại tài liệu của khóa đó. Sinh viên có thể hỏi tiếp mà không phải nhập lại toàn bộ câu hỏi.

- **Hiểu đúng ý định.** Xử lý câu viết tắt, lỗi gõ và câu hỏi nhiều ý. Khi có nhiều cách hiểu dẫn đến đáp án khác nhau, chỉ hỏi lại thông tin còn thiếu.
- **Tổng hợp nhiều tài liệu.** Tra riêng từng ngành và khóa rồi trình bày kết quả so sánh trong một bảng có nguồn cho từng dòng. Nếu chỉ tìm được dữ liệu của một ngành, trả lời phần đó và chỉ rõ phần còn thiếu.
- **Kiểm tra phép tính.** Khi cộng giờ học hoặc tín chỉ, xác định đúng cột và đơn vị, kiểm tra các dòng trùng theo mã học phần rồi tính bằng Python. Hiển thị phép tính kèm trang chứa số liệu.
- **Phân biệt thiếu bằng chứng với lỗi kỹ thuật.** Nếu tài liệu chưa đủ, nêu rõ điều chưa xác minh được. Nếu hệ thống gặp lỗi khi xử lý câu hỏi, thông báo để sinh viên có thể thử lại.

### 4. Cải thiện chất lượng tài liệu và tìm kiếm

- **Chuẩn hóa PDF.** Giữ đúng quan hệ giữa mã môn, tên môn, học kỳ và số tín chỉ khi bảng bị ngắt trang. Thử bổ sung tiêu đề mục, ngành và khóa vào từng đoạn để giữ ngữ cảnh khi tìm kiếm.
- **Kết hợp từ khóa và ngữ nghĩa.** Nhóm đang thử nghiệm BM25 kết hợp pgvector trên nhánh riêng để tìm chính xác mã học phần và chuẩn đầu ra ngay cả khi nhiều mục có tên gần giống nhau.
- **Lọc bằng chứng.** Kiểm tra xem đoạn tìm được có thông tin sinh viên cần hay không. Ví dụ, một dòng ghi mã môn và số tín chỉ chưa đủ căn cứ để kết luận học phí của môn đó.

### 5. Kiểm thử và giám sát chất lượng

- **Kiểm thử sau mỗi thay đổi.** Dùng bộ câu hỏi có đáp án và trang tham chiếu, bổ sung hội thoại nhiều lượt và các câu thiếu dữ liệu. Đo riêng khả năng tìm đúng đoạn, trả lời đúng, trích dẫn đúng và từ chối đúng.
- **Theo dõi từng bước xử lý.** Đo thời gian và lỗi ở từng bước để tìm nguyên nhân khi câu trả lời chậm hoặc sai. Về lâu dài, nhóm sẽ cân nhắc tự vận hành Langfuse và giới hạn dữ liệu ghi vào nhật ký.

## Kiểm thử trước khi merge

**Chỉ merge vào `develop` khi cả hai kiểm tra dưới đây đều đạt trên phiên bản mới nhất của pull request (PR), kể cả khi PR chỉ sửa tài liệu.**

| Kiểm tra bắt buộc | Cách chạy | Nội dung kiểm tra |
|---|---|---|
| `RAG regression tests` | [GitHub Actions](.github/workflows/rag-regression.yml) tự chạy khi mở hoặc cập nhật PR vào `develop` | Chạy bộ kiểm thử backend, không cần khóa mô hình hay dữ liệu thật |
| `RAG live staging` | Nhóm chạy [script kiểm thử](scripts/run_rag_regression_gate.py) trên môi trường staging riêng và công bố kết quả lên PR | Đối chiếu câu trả lời, trích dẫn và cách xử lý câu hỏi tiếp nối với [bộ ca chuẩn](evals/smoke/rag-regression.json) |

### Chạy `RAG live staging`

1. Làm theo [hướng dẫn chuẩn bị staging](docs/rag-multidocument-smoke.md#chạy-bộ-kiểm-thử-staging). Dùng cơ sở dữ liệu thử riêng, đúng bộ PDF và cấu hình embedding. Chỉ dùng dữ liệu được phép xử lý với nhà cung cấp AI đã chọn.
2. Đăng nhập GitHub CLI bằng `gh auth login` nếu cần. Mở đúng commit mới nhất của PR trong một thư mục làm việc riêng. Xác nhận `git status --porcelain` trả về kết quả trống.
3. Từ thư mục `backend`, chạy PowerShell và nhập số PR khi được hỏi.

```powershell
$pr = Read-Host 'Nhập số PR'
$report = Join-Path $env:TEMP ('rag-gate-' + [guid]::NewGuid() + '.json')
uv run --locked python ../scripts/run_rag_regression_gate.py --output $report --publish-pr $pr
```

Bỏ `--publish-pr $pr` nếu chỉ muốn chạy thử và lưu báo cáo trên máy. Lượt này vẫn gọi mô hình nhưng không cập nhật trạng thái trên GitHub. Nếu có ca thất bại, xem báo cáo tại `$report` và kiểm tra lại nguồn trước khi chạy lại. Khi PR hoặc nhánh đích thay đổi, cập nhật mã và kiểm thử lại.

**Khi thay đổi luồng hỏi đáp**, hãy thử cả câu có và thiếu dữ liệu, câu hỏi tiếp nối, phép cộng giờ học và câu so sánh hai ngành. Đối chiếu từng con số với đúng trang PDF. Ghi riêng trường hợp chatbot tìm đúng tài liệu nhưng trả lời sai, từ chối nhầm hoặc gặp lỗi kỹ thuật.

## Đọc tài liệu PDF

Backend dùng pypdf để lấy chữ có sẵn và Tesseract `vie+eng` để đọc trang
scan hoặc ảnh lớn trên trang ít chữ. Nội dung được lập chỉ mục theo trang.
Xem [cài đặt và kiểm tra OCR trên Render](docs/pdf-ocr.md).

## Chạy VLU với OpenRouter

OpenRouter phục vụ xử lý câu hỏi, sinh đáp án và embedding. Xem [đăng ký, lấy key và chạy thử](docs/openrouter-setup.md).
Render vẫn chạy ứng dụng, còn Supabase lưu dữ liệu thử và PDF.

## Cấu hình `temperature`

Đặt hai mức sinh câu trả lời trong `backend/.env`, rồi khởi động lại backend.
Các giá trị mặc định có trong [cấu hình mẫu](backend/.env.example).

```dotenv
RAG_GENERATION_TEMPERATURE=0
RAG_DIVERSE_GENERATION_TEMPERATURE=0.5
```

Backend dùng mức thường mặc định và chuyển sang mức đa dạng khi lượt chat có
`diverse_answers=true`. Mức thường nhận giá trị từ `0` đến dưới `2`. Mức đa
dạng phải cao hơn mức thường và tối đa là `2`.

Ở mỗi bước sinh, mô hình chấm điểm các token tiếp theo dựa trên câu hỏi,
ngữ cảnh và phần đã viết. Mức `0` thường chọn token có điểm cao nhất. Cùng
một bộ điểm, mức `0.1` tập trung xác suất vào các token đứng đầu hơn `0.2`.
Mức `1` giữ phân bố xác suất gốc ở bước điều chỉnh `temperature`.
[Cơ chế lấy mẫu theo temperature](https://web.stanford.edu/~jurafsky/slp3/ed3book_Jan25.pdf#page=217)

Trong luồng RAG nội bộ, hệ thống truy xuất các đoạn tài liệu liên quan. Prompt
yêu cầu trả lời dựa trên các đoạn đó, trích dẫn và báo khi thiếu căn cứ. Backend
kiểm tra số trích dẫn có trỏ tới nguồn đã truy xuất hay không. Mô hình vẫn
có thể sinh chi tiết thiếu căn cứ ở mức `0`.

Công tắc **Mở rộng tìm kiếm** lưu `web_search_enabled`, cho phép hội thoại
tra web khi tính năng này được bật ở backend.

## Thử nghiệm Ollama cục bộ

Worktree Ollama đọc cấu hình từ môi trường hoặc `backend/.env`.
Khi dùng OpenRouter làm cấu hình chính, giữ một `.env` riêng cho lần thử Ollama.
Dùng PostgreSQL thử nghiệm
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
`RAG_CHAT_PROVIDER=ollama` cùng `RAG_EMBEDDING_PROVIDER=ollama` trong `backend/.env` của worktree. Ingest và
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
