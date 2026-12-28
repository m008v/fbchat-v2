# Cài bridge E2EE

Python khởi chạy `fbchat-bridge-e2ee` thành một tiến trình Go cục bộ và trao đổi JSON-RPC qua stdin và stdout. Dùng gói Python và bridge cùng bản `v{{version}}` để hai bên thống nhất phiên bản và tính năng khi bắt tay.

## Cài bằng CLI hoặc chọn bản dựng sẵn {#e2ee-setup-method-1-auto-install-cli-or-pre-built-binaries}

Trong môi trường Python đã [kích hoạt](#install), cài gói từ PyPI và kiểm tra phiên bản CLI. Tùy chọn `encrypted-storage` hỗ trợ lưu phiên đăng nhập được mã hóa.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
fbchat --version
fbchat bridge install
```

Khi chưa đặt `FBCHAT_E2EE_BIN`, CLI dùng lại tệp trong cache nếu SHA-256 khớp. Khi tải mới, CLI kiểm tra cả `SHA256SUMS` và tệp thực thi với checksum tin cậy. Có thể kiểm tra tên tệp trong [GitHub Release v{{version}}]({{repo}}/releases/tag/v{{version}}).

| Nền tảng | Tệp phát hành |
| --- | --- |
| Windows x64 | `fbchat-bridge-e2ee-windows-amd64.exe` |
| Linux x64 | `fbchat-bridge-e2ee-linux-amd64` |
| Linux ARM64 | `fbchat-bridge-e2ee-linux-arm64` |
| macOS Intel | `fbchat-bridge-e2ee-darwin-amd64` |
| macOS Apple Silicon | `fbchat-bridge-e2ee-darwin-arm64` |

Nếu tải thủ công, xác minh SHA-256 bằng nguồn tin cậy độc lập, cấp quyền thực thi trên Linux hoặc macOS rồi đặt `FBCHAT_E2EE_BIN` thành đường dẫn tuyệt đối. Với Windows ARM64, hãy tự biên dịch.

## Biên dịch từ mã nguồn {#e2ee-setup-method-2-compile-from-source}

Chạy từ thư mục gốc của bản mã nguồn tin cậy ở tag `v{{version}}`. Cần Git, Python và Go `{{go_version}}` trở lên theo [go.mod]({{source}}/bridge-e2ee/go.mod). Bài kiểm tra RPC bên dưới chạy cục bộ, không cần cookie.

<!-- tab:build-win | Windows PowerShell -->

```powershell
git submodule update --init --recursive bridge-e2ee/meta
if ($LASTEXITCODE -ne 0) { throw "Submodule setup failed" }
New-Item -ItemType Directory -Force build | Out-Null
go -C bridge-e2ee build -trimpath -o ../build/fbchat-bridge-e2ee.exe .
if ($LASTEXITCODE -ne 0) { throw "Bridge build failed" }
$binary = (Resolve-Path build/fbchat-bridge-e2ee.exe).Path
python scripts/smoke_bridge_rpc.py $binary --expected-version "{{version}}"
if ($LASTEXITCODE -ne 0) { throw "Bridge RPC check failed" }
$env:FBCHAT_E2EE_BIN = $binary
$env:FBCHAT_E2EE_SHA256 = (Get-FileHash $binary -Algorithm SHA256).Hash.ToLowerInvariant()
```

<!-- tab:build-unix | Linux / macOS -->

```bash
git submodule update --init --recursive bridge-e2ee/meta &&
mkdir -p build &&
go -C bridge-e2ee build -trimpath -o ../build/fbchat-bridge-e2ee . &&
binary="$PWD/build/fbchat-bridge-e2ee" &&
python scripts/smoke_bridge_rpc.py "$binary" --expected-version "{{version}}" &&
digest=$(python -c '
import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())
' "$binary") &&
export FBCHAT_E2EE_BIN="$binary" FBCHAT_E2EE_SHA256="$digest"
```

<!-- /tabs -->

Các lệnh cuối lưu đường dẫn và SHA-256 của **bản vừa tự biên dịch** trong phiên terminal hiện tại. Giá trị băm do chính bạn tính trên một tệp tải về chưa xác minh không chứng minh nguồn gốc của tệp đó.

## Thứ tự tìm tệp thực thi {#e2ee-setup-binary-resolution-order}

1. `binary_path=` chỉ định tệp cho riêng instance đang tạo.
2. `FBCHAT_E2EE_BIN` áp dụng cho tiến trình khi không truyền đường dẫn riêng.
3. Trong bản mã nguồn, thư viện tìm `build/fbchat-bridge-e2ee` hoặc tệp `.exe` tương ứng. Nếu mã nguồn mới hơn tệp, hãy biên dịch lại.
4. Thư viện kiểm tra cache của phiên bản hiện tại. Để dùng cache hoặc tải tự động, cần checksum tin cậy từ gói phát hành hoặc `FBCHAT_E2EE_SHA256`.

Đường dẫn chỉ định sai gây `FileNotFoundError`. Khi đã đặt `FBCHAT_E2EE_SHA256`, thư viện đối chiếu lại trước mỗi lần khởi chạy, kể cả khi watchdog thay tiến trình. Nếu sai checksum, dừng và kiểm tra nguồn tệp cùng phiên bản.

## Kiểm tra trước khi kết nối {#e2ee-setup-doctor}

Sau khi [đăng nhập](#session), chạy `fbchat doctor` để kiểm tra Python, bridge, kết nối HTTPS và phiên đã lưu. Bridge cần đủ bốn cookie `c_user`, `xs`, `datr` và `fr`. Giữ kín giá trị của chúng.

> [!NOTE]
> `fbchat doctor` kiểm tra điều kiện khởi động. Để xác nhận kênh mã hóa thực sự sẵn sàng, chờ [listener E2EE](#e2ee-listener) với `require_e2ee=True`.
