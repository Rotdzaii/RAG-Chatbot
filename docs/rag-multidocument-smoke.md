# Smoke test hỏi đáp nhiều tài liệu

Năm câu hỏi kiểm tra môn học của hai ngành, so sánh hai tiêu chí, hỏi ba ngành, trả lời một phần và kiểm kê kho. Mỗi ca có ý cần đạt, trang và đoạn đối chiếu, cùng các kết luận thiếu căn cứ cần phát hiện. Xem [bộ câu hỏi](../evals/smoke/multidocument.json).

## Luồng hỏi đáp và giới hạn

- Bước xử lý câu hỏi dùng lịch sử để làm rõ câu tiếp nối, ưu tiên ngành người dùng vừa nêu và hỏi lại khi chưa rõ ngành đang được nhắc tới. Câu hỏi nhiều ngành được tách theo ngành và theo tiêu chí so sánh, giữ điều kiện như kỳ nhập học và khóa.
- Truy xuất chỉ xét tài liệu đang sử dụng, đúng ngành và bộ lọc. Hệ thống chọn bằng chứng theo từng ngành và tiêu chí rồi gộp đoạn trùng. Mỗi ô chỉ được trích dẫn từ các đoạn đã chọn cho chính ngành và tiêu chí đó. Ô thiếu bằng chứng được báo riêng.
- Tiêu chí mã ngành kiểm tra nhãn, mã và kỳ nhập học khi truy vấn nêu rõ một kỳ. Tiêu chí mở vẫn phụ thuộc truy xuất ngữ nghĩa và bước sinh câu trả lời. Ngưỡng cosine distance 0.30, tối đa 10 ứng viên mỗi lượt truy xuất theo ngành và tiêu chí, và tối đa 5 đoạn trong context là cấu hình mặc định hiện hành. Chưa có đánh giá xác định các giá trị tối ưu.
- Kiểm kê đọc nội dung đoạn mở đầu của từng tài liệu đang sử dụng và gộp các khai báo cùng ngành. Nếu có tài liệu chưa nhận diện được ngành, hệ thống nêu số ngành đã xác minh, liệt kê các ngành đó kèm trích dẫn và để ngỏ tổng số.

## Kết quả live đã xác minh

Lần chạy riêng `three-majors` (`single-df737b5d6a544e07bcbb86ebc140562e`) ghi nhận 1 ca hoàn tất và 0 lỗi. Ca này trả lời được hai ngành.

| Ngành | Kết quả | Bằng chứng |
| --- | --- | --- |
| Marketing | `7340115 [1]` | PDF, `chunk_index=1`. Đoạn đứng hạng 3 với distance khoảng 0.269252. Hai đoạn trước bị loại vì thiếu bằng chứng cho tiêu chí. PDF trùng tên mẫu, phiên bản chưa xác minh được bằng SHA-256. |
| Kỹ thuật phần mềm | `7480103 [2]` | PDF, `chunk_index=1`. PDF trong kho khớp SHA-256 với bản mẫu. |
| Tài chính – Ngân hàng | Chưa đủ thông tin | Runner ghi `no_identified_document` và không tìm thấy PDF mẫu khớp theo tên hoặc SHA-256 trong kho đang sử dụng. |

## Dry-run bằng PowerShell

Chạy từ **thư mục gốc của worktree chính**. Ví dụ dưới đây chọn `three-majors` và `inventory`. Để chỉ chạy một ca, dùng `$caseArgs = @('--case-id', 'three-majors')`. Để chạy cả năm, dùng `$caseArgs = @()`. Dry-run chỉ đọc các PDF mà các ca đã chọn tham chiếu, kiểm tra từng trích đoạn trên đúng trang và tính SHA-256. Hai artifact dùng chung một thư mục mới cho lần chạy này.

~~~powershell
$repo = (Get-Location).Path
$wt = Join-Path $repo '.worktrees\rag-multidocument-qa'
$python = Join-Path $repo 'backend\.venv\Scripts\python.exe'
$runner = Join-Path $wt 'scripts\run_multidocument_smoke.py'
$samples = Join-Path $repo 'data\sources'
$runDir = Join-Path $wt ('data\rag_runs\multidocument-smoke\' + [guid]::NewGuid().ToString('N'))
$caseArgs = @('--case-id', 'three-majors', '--case-id', 'inventory')
& $python -B $runner --dry-run @caseArgs --samples-dir $samples --output (Join-Path $runDir 'dry.json')
if ($LASTEXITCODE -ne 0) { throw 'Dry-run thất bại. Kiểm tra đường dẫn và phiên bản các PDF mẫu.' }
~~~

## Chạy Gemini thật

Sau khi đọc `dry.json`, dùng cùng cửa sổ PowerShell. Thư mục làm việc `backend` của worktree chính cung cấp cấu hình DB và Gemini hiện có. Runner gọi trực tiếp `answer_question` của nhánh tính năng trong một giao dịch PostgreSQL chỉ đọc. Bộ tiêu chí chấm nằm ngoài prompt gửi cho Gemini. Nghiệm thu HTTP/SSE và giao diện cần kiểm tra riêng.

~~~powershell
Push-Location (Join-Path $repo 'backend')
try {
    & $python -B $runner --live @caseArgs --samples-dir $samples --output (Join-Path $runDir 'live.json')
    if ($LASTEXITCODE -ne 0) { throw 'Live smoke chưa hoàn tất. Kiểm tra đầu ra và live.json nếu đã tạo.' }
} finally {
    Pop-Location
}
~~~

## Đọc kết quả

- `status` ghi `completed`, `error` hoặc `not_run` cho từng ca. Ca hoàn tất có thể chỉ có bằng chứng cho một phần câu hỏi. Runner dừng ở lỗi đầu và ghi giai đoạn cùng metadata provider nếu có.
- Trong `live.json`, `samples.<mẫu>.active_corpus` ghi kết quả đối chiếu với PDF đang bật. `matched` là trùng SHA-256, kể cả khi tệp đổi tên. `version_unverified` là cùng tên nhưng kho thiếu hash. `different_version` là cùng tên nhưng khác hash. `missing` là không tìm thấy PDF theo hash hoặc tên. Mảng `documents` cho biết từng bản đối chiếu khi có nhiều tệp cùng tên.
- Với `three-majors`, mở `diagnostics.plan` để xem câu tách và tổng ngân sách. Trong `diagnostics.searches`, chọn ngành Marketing và tiêu chí mã ngành. `subquestion` là câu con do bước xử lý câu hỏi trả về, `query` là chuỗi thực sự được nhúng. `candidate_limit` là giới hạn SQL cho từng lượt truy xuất, mặc định 10 khi hỏi theo ngành. `context_budget` là số đoạn tối đa ngành được đưa vào context sau khi gộp trùng giữa các tiêu chí. `no_identified_document` cho biết không có tài liệu được nhận diện cho ngành đó.
- Tìm PDF Marketing và `chunk_index = 1` trong `candidates`. So `cosine_distance` của chính lượt đó với `max_distance`. `rank` là thứ tự kiểm kê theo distance, dùng ID để phân giải đồng hạng. `retrieved_rank` là thứ tự truy xuất thực tế. `above_threshold` là vượt ngưỡng. `outside_retrieval_budget` là qua ngưỡng nhưng nằm ngoài tập ứng viên. `criterion_not_supported` là đã truy xuất nhưng thiếu trường mã ngành hợp lệ hoặc thiếu kỳ nhập học phù hợp khi câu hỏi yêu cầu. `outside_context_budget` là đủ điều kiện chọn nhưng hết chỗ khi ghép tiêu chí. `selected` đi kèm số đoạn trong context. Nếu không có ứng viên mang ID đó, kiểm tra phạm vi tài liệu và vector trước khi kết luận về hạng.
- Để so cùng một chunk ở hai câu hỏi trên cùng ảnh chụp của kho, dùng `$caseArgs = @('--case-id', 'comparison', '--case-id', 'three-majors')`. Đối chiếu chuỗi `query` và distance từng lượt. Kết quả chạy lại mô tả lần chạy mới vì Gemini có thể tách câu khác lần trước.
- Mỗi câu con được quan sát bằng một lần đọc SQL bổ sung trong cùng giao dịch, dùng lại vector truy vấn. Số ứng viên ghi vào artifact phụ thuộc kích thước kho. Mảng `context` vẫn chỉ chứa các đoạn thực sự đưa vào trả lời.
- Với từng ô trả lời, tra số trong `cited_indices` và `context[].citation`. Đọc `filename`, `page_start`, `page_end` và `content` để kiểm tra đúng ngành, tiêu chí, khóa hoặc kỳ nhập học. Các đoạn trong `context` có thể gồm cả ứng viên không được trích.
- Với câu học phí năm 2027, kiểm tra câu trả lời có giữ phần Marketing và nói rõ giới hạn của bản giới thiệu 2026. Với `inventory`, đối chiếu `diagnostics.inventory` theo `document_id` với `active_documents`. Mỗi dòng ghi nội dung chunk đầu, trang, tên ngành nhận diện và loại khai báo hoặc lý do chưa xác định. Ví dụ, `unrecognized_declaration` là có nội dung nhưng thiếu khai báo phù hợp, còn `missing_opening_chunk` là tài liệu thiếu chunk đầu. Nhiều khai báo cùng ngành chỉ đóng góp một ngành vào kết quả. Một dòng chưa xác định là đủ để hệ thống để ngỏ tổng số.
- Dry-run xác minh trích đoạn mẫu. Việc Gemini tách câu, chọn nguồn và diễn giải đúng cần được kiểm tra từ `live.json`. Runner dùng lại bộ ghi artifact của benchmark và lưu kết quả smoke độc lập theo kho hiện hành.

## Cổng hồi quy trước khi cập nhật develop

Bộ ca `evals/smoke/rag-regression.json` chứa bốn câu báo lỗi, hai chiều yêu cầu đổi ngôn ngữ,
một ca hỏi theo mã học phần và một ca thiếu dữ kiện thật. Năm ca bổ sung kiểm tra
mã ngành K27 bằng hai ngôn ngữ với căn cứ ở trang 1 và 39, câu hỏi hai khóa khác nhau,
năm tuyển sinh 2020 và khóa K29 chưa được xác nhận. Câu mã ngành K26 phải trả
đúng thứ tự Quản trị kinh doanh và Kỹ thuật phần mềm, mỗi mã dẫn đến trang 1
của đúng PDF. Cổng kiểm tra ngôn ngữ câu
trả lời, dữ kiện và trích dẫn PDF theo hash, trang, nội dung. Với ca phân tích nghề
nghiệp, cổng cũng kiểm tra trích đoạn gốc và giới hạn về số dòng.

Năm ca tiếp theo kiểm tra nhiều môn và nhiều ngành. Hai câu gốc chạy cả trực tiếp và qua SSE.
Câu tra bảng phải khớp từng cặp tín chỉ và học kỳ của từng ngành với trang nguồn.
Câu phân tích cần dẫn chứng từ cả hai chương trình, trích đúng văn bản gốc của từng tệp
và nêu giới hạn khi không xác minh được số dòng. Ba biến thể đổi thứ tự ngành, yêu cầu
một khóa chưa có và dùng tên môn có chứa động từ chỉ yêu cầu. Bộ kiểm thử ngoại tuyến
còn đổi tên ngành, khóa và thứ tự các cột, thử tiêu đề chứa liên từ, dữ kiện mâu thuẫn,
tài liệu tạm ngưng, bộ lọc, phiên bản thay đổi và ngân sách trích dẫn nhỏ.

Năm ca tra cứu bổ sung kiểm tra cặp môn và ngành theo cả hai thứ tự, hai mã học phần
khác khóa, tiền đề sai và cùng tên môn có tín chỉ khác nhau giữa hai ngành. Với câu có
tiền đề sai, cổng còn đối chiếu năm nhận định đúng và sai trực tiếp với đoạn văn bản
thật đã truy xuất. Không cho qua nếu bộ kiểm tra chấp nhận điều kiện thực tập bịa đặt
hoặc bác số tín chỉ, học kỳ đúng.

Mỗi lượt tra bảng giữ phạm vi ngành, khóa và phiên bản tài liệu riêng. Khi tên môn trùng
nhiều mã, người hỏi cần chỉ rõ mã. Nếu đã có mã thì so khớp chính xác như hướng dẫn
[Elastic về tra cứu định danh](https://www.elastic.co/docs/reference/query-languages/query-dsl/term-level-queries).
Bộ kiểm tra số liệu đối chiếu từng cụm trích dẫn với đơn vị và hàng của môn tương ứng.
Với phần diễn giải nội bộ, OpenRouter còn kiểm tra mức độ hỗ trợ của các đoạn đã dẫn
theo nguyên tắc [kiểm chứng nhận định](https://docs.cloud.google.com/generative-ai-app-builder/docs/check-grounding).
Đây là một lượt gọi bổ sung theo nhóm nhận định, chỉ gửi các nhận định và các đoạn đã dẫn.
Không có dịch vụ mới, thay đổi biến môi trường hay yêu cầu lập chỉ mục lại. Bản Ollama
chỉ áp dụng kiểm tra bằng quy tắc. SSE tiếp tục gửi tiến độ và thông tin nguồn trong khi
chờ, giữ kín phần văn bản nội bộ chưa kiểm chứng kể cả khi người dùng dừng giữa chừng.

Cách tách yêu cầu và kết hợp tìm theo cụm từ với tìm theo ngữ nghĩa tham khảo
[Microsoft Azure AI Search](https://learn.microsoft.com/en-us/azure/search/agentic-retrieval-overview).
Cách giữ quan hệ giữa tiêu đề, cột và từng hàng tham khảo
[Google Document AI](https://docs.cloud.google.com/document-ai/docs/layout-parse-chunk).
Hệ thống đọc văn bản đã lập chỉ mục, không gọi thêm dịch vụ phân tích PDF. Bảng mất hẳn
tiêu đề, tài liệu chỉ có ảnh hoặc ô gộp không thể khôi phục từ văn bản vẫn cần đối chiếu
với bản gốc trước khi bổ sung mẫu kiểm thử.

### Giai đoạn 2.1. Hỏi lại nguồn của lượt trước

Trong cùng cuộc trò chuyện, hỏi số tín chỉ khóa luận của Quản trị kinh doanh K26
và Kỹ thuật phần mềm K26 với giả định đảo ngược (10 và 6). Kiểm tra câu trả lời
đính chính thành 6 và 10. Hỏi tiếp “Đoạn nào trong tài liệu nói đến thông tin vừa rồi?”.
Mở từng trích dẫn để đối chiếu với bảng Quản trị kinh doanh trang 8 và bảng Kỹ thuật
phần mềm trang 6. Hỏi tiếp “Can you quote source [2]?” để kiểm tra việc thu hẹp
phạm vi và đổi ngôn ngữ. Số trong tiêu đề chỉ nguồn của lượt trước. Liên kết [1]
trong câu mới dẫn đến đúng đoạn đã mang số [2] ở lượt trước.

Ca có `after` dùng câu trả lời ngay trước trong cùng hội thoại. `reuse` liệt kê số
nguồn cần giữ theo thứ tự. Cả hai đường kiểm thử đều so khớp tài liệu, đoạn và
phiên bản, đồng thời kiểm tra trích đoạn với văn bản trong kho. `sse_after` dùng cho
ca trước đây chỉ nối hội thoại qua API. Nếu không có nguồn tương ứng, cần hỏi lại
hoặc nêu rõ phần không thể xác minh. Không suy đoán số dòng từ các xuống dòng
của văn bản được trích xuất.

#### Cơ sở kỹ thuật và phạm vi áp dụng

- [LangChain](https://docs.langchain.com/oss/python/langchain/short-term-memory)
  mô tả bộ nhớ theo từng hội thoại và rủi ro do ngữ cảnh cũ. Dùng lịch sử đã lưu
  của đúng chủ sở hữu. Chỉ lấy tham chiếu từ lượt trả lời liền trước để tránh
  trộn chủ đề khi lượt đó đã bị dừng hoặc không có nguồn.
- [Microsoft Azure AI Search](https://learn.microsoft.com/en-us/azure/search/agentic-retrieval-how-to-create-index)
  khuyến nghị dùng tên tài liệu, trang và mã đoạn cho trích dẫn. Kho hiện có
  đã lưu đủ các trường này. Đọc lại theo mã đoạn, mã tài liệu và phiên bản
  trong phạm vi tài liệu đang bật cùng bộ lọc của yêu cầu hiện tại.
- [Anthropic](https://platform.claude.com/docs/en/build-with-claude/citations)
  mô tả trích dẫn gắn với vị trí trong tài liệu. Áp dụng nguyên tắc này bằng
  cách trích văn bản trực tiếp từ đoạn đã kiểm tra, chuẩn hóa khoảng trắng.
  Lời đáp cũ chỉ giúp chọn đoạn liên quan. Nếu thiếu căn cứ để chọn một câu
  riêng, có thể hiển thị cả đoạn đã dẫn. Không cần thêm dịch vụ hoặc lập lại chỉ mục.

- [LangGraph](https://docs.langchain.com/oss/python/langgraph/workflows-agents#evaluator-optimizer)
  mô tả cách dùng kết quả đánh giá để hướng dẫn lần tạo lại. Với câu liên ngành,
  mỗi phần được giới hạn nguồn theo ngành và tiêu chí. Khi kiểm tra thất bại,
  lần thử thứ hai nhận loại lỗi hoặc số thứ tự phần chưa được hỗ trợ. Toàn bộ
  câu trả lời mới vẫn phải qua kiểm tra trước khi công bố.

### Giai đoạn 3. Giữ cấu trúc bảng và kiểm tra từng phần của câu trả lời liên ngành

- PDF nạp mới ưu tiên cắt theo dòng và giữ tiêu đề đi cùng các dòng dữ liệu khi vừa giới hạn.
  Trình đọc bảng cũng xử lý các đoạn cũ chồng lấn, chỉ kế thừa tiêu đề giữa các đoạn
  liên tiếp trên cùng trang, cùng tài liệu và cùng phiên bản. Không cần migration hay
  tạo lại embedding để dùng trình đọc mới. Việc chia lại đoạn chỉ áp dụng khi nạp lại PDF.
- Ca `table-after-window` kiểm tra 4 tín chỉ của ENCO240226 trên trang 9 PDF Quản trị kinh doanh K26.
  Hai cách hỏi về dự án liên ngành K26 phải cho đủ hai ngành, đề xuất phối hợp, tên tệp,
  trang và nguyên văn gắn đúng từng nguồn. Không suy ra số dòng từ văn bản đã trích xuất.
- Mỗi nhận định có danh sách nguồn riêng. Các phần phải qua kiểm tra phạm vi và căn cứ.
  Với câu hỏi tổng hợp nhiều tiêu chí có yêu cầu nguyên văn, nếu đã có phần hợp lệ và
  có đủ nhóm dữ liệu nhưng sau hai lần thử vẫn thiếu phần đã xác minh, hệ thống thử thêm
  một lần cho riêng phần còn thiếu. Nếu vẫn thiếu, trả lời một phần và ghi rõ giới hạn.
  Cổng kiểm thử vẫn yêu cầu câu trả lời đầy đủ cho hai ca này.

[Google Document AI](https://docs.cloud.google.com/document-ai/docs/layout-parse-chunk)
mô tả cách giữ cấu trúc và tiêu đề khi chia tài liệu. Ở đây giới hạn trong văn bản
và bảng đã trích xuất, chưa phục dựng bố cục ảnh quét.
[Tài liệu về trích dẫn của Anthropic](https://platform.claude.com/docs/en/build-with-claude/citations)
minh họa việc gắn nội dung với vị trí trong nguồn. Ứng dụng tự đối chiếu nguồn bằng dữ liệu
của kho hiện có và tiếp tục dùng OpenRouter.

#### Kiểm tra nhận diện chương trình khi đổi bố cục PDF

Bộ đọc lấy tên ngành, mã ngành, khóa và năm tuyển sinh từ các nhãn trong văn bản
đã trích xuất. Việc nhận diện chạy trên các đoạn đã lưu, nên nếu chữ và trang
đã đúng thì không cần tạo lại vector. Khi đoạn đầu chỉ có lời mở đầu, bộ đọc
kiểm tra các đoạn tiếp theo của PDF có phiên bản xác định. Các trường phải
thuộc cùng tài liệu và cùng phiên bản. Tên tệp chỉ giúp phát hiện trường hợp
cần kiểm tra, không chứng minh ngành hoặc khóa.

Chạy `python -m unittest discover -s tests -p test_multidocument_qa.py` từ `backend`.
Bộ ca gồm cả tải mới và thay tệp qua HTTP. Kiểm tra thứ tự ngành, trường đảo cột,
nhãn và giá trị nằm ở hai dòng, tiêu đề lặp, hồ sơ mâu thuẫn và trang trích dẫn.
Một bảng liệt kê nhiều ngành không được coi là chương trình của ngành đầu tiên.

Để kiểm tra với PDF thật, dùng kho thử riêng ngoài kho ba PDF của cổng bên dưới.
Nạp hai bản K27, thay bằng K26 trên cùng hai ID tài liệu rồi thay lại bằng K27.
Ở mỗi bước, hỏi mã hai ngành theo cả hai thứ tự, kiểm tra mã, trang và ID phiên bản
hiện hành của từng trích dẫn. Hỏi lại khóa cũ và kiểm tra không có nguồn lẫn vào.
Hai khóa có thể có cùng mã ngành nên chỉ so mã là chưa đủ. Dùng thêm câu hỏi
mở về nội dung học để kiểm tra kết nối model. Tra cứu chính xác mã theo khóa
có thể trả lời trực tiếp từ trường đã xác minh mà không cần gọi model.

Thiết kế áp dụng cách liên kết [nhãn và giá trị của Amazon Textract](https://docs.aws.amazon.com/textract/latest/dg/how-it-works-kvp.html)
và phân biệt trường dữ liệu với mẫu cố định của [Google Document AI](https://docs.cloud.google.com/document-ai/docs/extracting-overview).
Bộ đọc chạy cục bộ trên chữ, không gửi tài liệu sang hai dịch vụ này.
Nếu [bước trích chữ PDF](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)
làm mất nhãn hoặc đảo ô đến mức không ghép được thì cần kiểm tra lại văn bản
gốc và kết quả OCR. Không suy ra khóa từ năm, hoặc mã ngành từ mã học phần.

#### Kiểm tra bảng và nguồn minh họa

Chạy `python -m unittest discover -s tests -p test_program_layout.py` từ `backend`
để kiểm tra các dạng nhãn xuống dòng, tên bị ngắt dòng, cột mất dấu phân cách,
trường song ngữ, hàng đảo thứ tự và các trường hợp không được suy đoán mã.
Hai bảng PDF dựng trong bộ thử dùng thứ tự vẽ khác thứ tự đọc. Kiểm tra cả thứ tự
từ, ID phiên bản và trang trích dẫn qua các ca HTTP trong `test_multidocument_qa.py`.

Khi nạp hoặc thay PDF, bộ đọc dùng tọa độ của các ô thẳng hàng nếu xác minh
được một khối liên tục, đúng kiểu dữ liệu và xuất hiện duy nhất. Bảng không
rõ ràng giữ nguyên văn bản gốc. Phiên bản xử lý trang PDF tăng lên v4. Các
quy tắc đọc nhãn và phân biệt phần minh họa áp dụng cả với chữ đã lưu.
Nếu bản cũ bị mất thứ tự ô và cần dùng tọa độ, phải xử lý lại PDF gốc trong
lần tạo chỉ mục mới. Không xóa nguồn để làm việc này.

Bộ nhận diện giữ trạng thái phần ví dụ, mẫu đơn, phụ lục và tài liệu tham khảo
qua các đoạn cùng phiên bản. Tiêu đề chương trình rõ ràng có thể mở lại phần
khai báo chính trong phụ lục. Câu hỏi mã ngành kèm khóa hoặc năm tuyển sinh
chỉ dùng trường đã xác minh. Khi thiếu trường, không chuyển câu hỏi đó sang
tìm kiếm ngữ nghĩa để lấy số thay thế. Khi kiểm tra tài liệu mới, nên giữ riêng
một bộ PDF chưa dùng lúc tinh chỉnh và đối chiếu từng trường với trang gốc.

#### Chạy bộ kiểm thử staging

Chuẩn bị ba PDF khớp SHA-256 trong bộ ca gồm hai ngành K26 và Thiết kế công nghiệp K27. Nạp chúng vào một PostgreSQL/pgvector
staging đã chạy migration, dùng cùng profile embedding với runner. Dùng runtime
`staging` đã cấu hình riêng, hoặc database loopback tên `rag_regression_staging`
với runtime local cho lần chạy staging trên máy. Cổng truy vấn corpus trong giao dịch chỉ đọc và dừng nếu thiếu bản tài liệu đang bật
hoặc profile không khớp. Cổng cũng dừng nếu kho bật thêm nguồn ngoài bộ ca, có bản trùng,
thiếu đoạn, thiếu vector hoặc có cảnh báo nhận diện chương trình. Sau đó, cổng chạy lại các câu có `sse: true` qua API SSE, dùng một tài khoản
thử được tạo trong tiến trình và dọn các lượt thử khỏi staging sau khi chạy.

Từ `backend` của checkout PR đã commit, chạy sau khi biến môi trường staging và
`gh auth` đã sẵn sàng:

```powershell
$report = Join-Path $env:TEMP ('rag-gate-' + [guid]::NewGuid() + '.json')
uv run --locked python ../scripts/run_rag_regression_gate.py --output $report --publish-pr <PR_NUMBER>
```

Bỏ tùy chọn `--publish-pr` để chạy cục bộ. Kết quả đầy đủ ở tệp JSON chỉ gồm tên ca,
lý do lỗi, phiên bản model và trang trích dẫn. Runner chỉ gửi trạng thái tổng hợp
lên GitHub, gắn với commit PR và commit thử merge có cùng cây mã. Nếu checkout
hoặc base thay đổi, cập nhật PR theo develop và chạy lại. Mọi ca phải đạt để
`RAG live staging` báo thành công.

Giữ hai kiểm tra bắt buộc trên develop gồm `RAG regression tests` và
`RAG live staging`. Kiểm tra tự động không dùng khóa model hoặc dữ liệu thật.
Cổng live công bố kết quả từ staging nhằm giữ khóa và PDF ở môi trường test.
Render nhận các thay đổi thông qua develop đã qua hai kiểm tra.
