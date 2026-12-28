# Tài liệu fbchat-v2 / fbchat-v2 documentation

[Tiếng Việt](#vi) · [English](#en) · [Lệnh dùng chung / Shared commands](#commands)

<a id="vi"></a>

## Tiếng Việt

Chạy [các lệnh bên dưới](#commands) từ thư mục gốc của repo trong môi trường riêng. Trình dựng dùng `tomllib` nên cần Python 3.11 trở lên. Thư viện fbchat-v2 vẫn hỗ trợ Python 3.10. Dùng Node.js để kiểm tra JavaScript. Cài Bash và PowerShell (`pwsh`) để kiểm tra cú pháp của cả hai loại ví dụ dòng lệnh.

### Sửa một bài

1. Sửa cùng tên tệp trong [content/vi](content/vi) và [content/en](content/en) bằng UTF-8. Thêm bài mới vào [navigation.json](navigation.json) theo thứ tự hiển thị. Nhãn của các thành phần dùng chung nằm trong [labels.json](labels.json), tiếng Việt đứng trước.
2. Bắt đầu bằng một dòng `# Tiêu đề`, một dòng trống và một đoạn giới thiệu. Đặt mục con theo mẫu `## Tên mục {#slug-chu-de}`, với `slug` là tên tệp bỏ đuôi `.md`. Hai bản cần cùng ID, liên kết, bảng, danh sách và mã mẫu.
3. Xem [bài cài đặt](content/vi/install.md) để thêm nhóm tab. Dùng `> [!NOTE]`, `> [!TIP]`, `> [!WARNING]` hoặc `> [!IMPORTANT]` cho ghi chú. Trình dựng vô hiệu hóa HTML trong bài. Sửa khung trang ở [templates](templates) và giao diện ở [assets](assets).
4. Giữ ID đã công bố khi đổi tiêu đề. Nếu di chuyển nội dung, chuyển ID cũ sang `redirects` trong [legacy.json](legacy.json) và trỏ tới ID của phần hoặc tiêu đề mới. Thử mở đường dẫn cũ rồi đổi ngôn ngữ.
5. Dùng `{{version}}`, `{{python}}`, `{{go_version}}`, `{{source}}`, `{{repo}}` và `{{pypi}}` trong bài. Trình dựng đối chiếu phiên bản trong [pyproject.toml](../pyproject.toml), mã Python và Go bridge. Khi phát hành, thêm mục có ngày cho bản mới vào đầu hai bài `changelog.md` và giữ nguyên các mốc cũ.

### Kiểm tra và xem trước

`check_docs.py` đối chiếu hai bản, đích liên kết nội bộ, lệnh cài đặt và cú pháp ví dụ. Bộ test riêng dùng Node.js để kiểm tra lựa chọn ngôn ngữ và chạy một số ví dụ trên gói Python đã cài, dùng dữ liệu giả và không cần tài khoản Facebook. Đừng đưa cookie, khóa, phiên hay JID thật vào bài.

[Trang chủ](http://127.0.0.1:8000/) và `index.html` mở tiếng Anh lần đầu. Nút đổi ngôn ngữ lưu lựa chọn cho lần sau. Để chia sẻ đúng ngôn ngữ, dùng [vi.html](http://127.0.0.1:8000/vi.html) hoặc [en.html](http://127.0.0.1:8000/en.html).

Thử [liên kết đến mục xử lý lỗi](http://127.0.0.1:8000/en.html#errors-ping) ở chiều rộng 390 px và trên desktop. Đổi ngôn ngữ hai lần. Khi trang tải xong, câu hỏi phải mở và nằm ngay dưới thanh điều hướng. Kiểm tra dấu trong “Khắc phục lỗi” và `E2EE sẵn sàng.` khi thay font.

<a id="en"></a>

## English

Run the [shared commands](#commands) from the repository root in a fresh environment. The builder uses `tomllib` and requires Python 3.11 or later. The library still supports Python 3.10. Use Node.js for JavaScript checks. Install Bash and PowerShell (`pwsh`) to check both kinds of shell examples.

### Edit a guide

1. Edit the matching UTF-8 files in [content/vi](content/vi) and [content/en](content/en). Add new guides to [navigation.json](navigation.json) in reading order. Shared interface labels live in [labels.json](labels.json), Vietnamese first.
2. Start with a single `# Title` line, a blank line and an introductory paragraph. Use `## Topic {#slug-topic}` for each subsection, where `slug` is the filename without `.md`. Keep IDs, links, tables, lists and code samples in sync across translations.
3. Follow the [installation guide](content/en/install.md) for tab groups. Callouts accept `> [!NOTE]`, `> [!TIP]`, `> [!WARNING]` and `> [!IMPORTANT]`. The builder disables raw HTML in articles. Edit the page layout in [templates](templates) and shared styles and scripts in [assets](assets).
4. Preserve public IDs when renaming headings. When moving content, move the old ID into `redirects` in [legacy.json](legacy.json) and map it to a section or heading ID. Open the old bookmark and switch languages to verify the destination.
5. Use `{{version}}`, `{{python}}`, `{{go_version}}`, `{{source}}`, `{{repo}}` and `{{pypi}}` in articles. The builder compares [pyproject.toml](../pyproject.toml) with the Python and Go bridge versions. For a release, prepend a dated entry to both `changelog.md` files and preserve the previous entries.

### Check and preview

`check_docs.py` checks translation parity, local destinations, installation commands and example syntax. The separate test suite uses Node.js to check language selection and runs selected examples against the installed Python package using fixtures. No Facebook account is needed. Keep real cookies, keys, sessions and JIDs out of the guides.

The [home page](http://127.0.0.1:8000/) and `index.html` open in English on the first visit. The language switch saves the reader's choice for later visits. Share [vi.html](http://127.0.0.1:8000/vi.html) or [en.html](http://127.0.0.1:8000/en.html) to open a specific language.

Try the [troubleshooting link](http://127.0.0.1:8000/en.html#errors-ping) at 390 px and on desktop. Switch languages twice. Once the page loads, the question should be expanded just below the header. When changing fonts, check the accents in “Khắc phục lỗi” and `E2EE sẵn sàng.` on the Vietnamese page.

<a id="commands"></a>

## Lệnh dùng chung / Shared commands

```bash
python3.11 -m venv .venv-docs
source .venv-docs/bin/activate
python -m pip install -r website/requirements.txt
node --check website/assets/script.js
python -W error website/build_docs.py
python -W error website/check_docs.py
```

**Kiểm thử ví dụ / Test the examples**

```bash
python -m pip install ".[encrypted-storage,redis-storage,webhook,socks]"
python -m pip check
python -W error -m unittest discover -s website -p 'test_*.py' -v
```

**Xem trước / Preview**

```bash
python -m http.server 8000 --bind 127.0.0.1 --directory website/dist
```

## Bản dựng / Build output

`website/dist/` → `index.html`, `en.html`, `vi.html`, `style.css`, `script.js`, `og-cover.png`, `sitemap.xml`, `version.json`.

- URL chuẩn / Canonical URL · [nqminkhuy.com/fbchat/](https://nqminkhuy.com/fbchat/)
- [CI](../.github/workflows/quality-gate.yml) kiểm tra ví dụ bằng wheel vừa dựng và lưu `fbchat-v2-website` khi đẩy lên `main`. Việc triển khai lên máy chủ là bước riêng. Chỉ sửa mã nguồn, vì lần dựng tiếp theo sẽ ghi lại các tệp trong `dist/`.
- CI tests the examples against the newly built wheel and saves `fbchat-v2-website` on pushes to `main`. Publishing to the web server is a separate step. Edit the sources because the next build overwrites the generated files in `dist/`.
