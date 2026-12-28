# Cài đặt fbchat-v2

Tên gói trên [PyPI]({{pypi}}) là `fbchat-v2`. Trong Python, dùng `import fbchat_v2`. Nếu mục tiêu là nhận tin E2EE ngay, làm theo [hướng dẫn tạo bot](#first-bot).

## Chọn môi trường {#install-system-requirements}

- Cần Python {{python}} trở lên. Tạo [môi trường ảo](#first-bot-environment) riêng trước khi cài.
- HTTP và MQTT thường chỉ cần gói Python. Với E2EE, dùng [bridge v{{version}}](#e2ee-setup) cho đúng hệ điều hành và kiến trúc.
- Chỉ cần Go {{go_version}} trở lên và submodule `bridge-e2ee/meta` khi tự biên dịch bridge.

## Cài từ PyPI hoặc mã nguồn {#install-installation-namespace-selection}

<!-- tab:install-pypi | PyPI -->
```bash
python -m pip install "fbchat-v2=={{version}}"
```

Lệnh trên cài gói cơ bản. Để dùng `fbchat login`, cài thêm `encrypted-storage` trong cùng môi trường.

```bash
python -m pip install "fbchat-v2[encrypted-storage]=={{version}}"
```
<!-- tab:install-source | Mã nguồn -->
```bash
git clone --branch v{{version}} --recurse-submodules {{repo}}.git
cd fbchat-v2
python -m pip install -e ".[dev]"
```

Dùng bản cài editable để sửa mã và chạy test. Sau khi sửa module trong `src/` hoặc `package_templates/`, chạy `python scripts/sync_canonical_package.py` hoặc cài lại để cập nhật bản sao `build/fbchat_v2` trước khi import. Nếu cần E2EE từ checkout, [biên dịch bridge](#e2ee-setup-method-2-compile-from-source).
<!-- /tabs -->

## Chọn tính năng bổ sung {#install-extras}

| Extra | Dùng khi |
| --- | --- |
| `encrypted-storage` | CLI đăng nhập hoặc lưu phiên Fernet trong tệp |
| `redis-storage` | Chia sẻ phiên mã hóa qua Redis hoặc dùng Redis cho webhook |
| `webhook` | Gửi sự kiện đã ký và nhận phản hồi qua HTTP |
| `socks` | Dùng SOCKS5 với HTTPX |
| `e2ee` | Giữ tương thích với lệnh cài cũ. Vẫn cần bridge riêng |
| `dev` | Chạy kiểm thử, formatter và kiểm tra kiểu trong checkout |

Ví dụ, để chạy bot có webhook và lưu phiên trên Redis, cài cả hai extra cùng lúc.

```bash
python -m pip install "fbchat-v2[webhook,redis-storage]=={{version}}"
```

## Xác minh gói đang được import {#install-check-import-capability}

Lưu đoạn này vào `check_install.py` rồi chạy `python check_install.py`. Không cần phiên Facebook hoặc kết nối mạng.

```python
from fbchat_v2 import BotRouter, __version__

router = BotRouter()
print(f"fbchat-v2 {__version__} · {type(router).__name__}")
```

Kết quả phải là `fbchat-v2 {{version}} · BotRouter`. Nếu `fbchat --version` và đoạn kiểm tra khác nhau, so sánh `python -m pip show fbchat-v2` với đường dẫn từ `command -v fbchat` trên macOS/Linux hoặc `Get-Command fbchat` trong PowerShell. Tránh đặt tên tệp của bạn là `fbchat_v2.py`.
