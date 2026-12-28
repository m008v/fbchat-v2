# Kiểm thử và phát hành

Chạy từ thư mục gốc của [checkout v{{version}}](#install-source) trong môi trường riêng. Các lệnh này không cần phiên Facebook. CI kiểm tra Python 3.10 đến 3.14 trên Linux, Python 3.11 trên Windows và RPC của bridge trên Linux, Windows, macOS.

## Chạy kiểm tra cục bộ {#quality-local}

<!-- tab:test-python | Python -->
Dùng extra `dev`. Cờ `-W error` biến cảnh báo thành lỗi để phát hiện tài nguyên còn mở hoặc API sắp bị loại bỏ.

```bash
python -m pip install -e ".[dev]"
python scripts/sync_canonical_package.py --check
ruff check src tests scripts examples package_templates hatch_build.py
black --check src tests scripts examples package_templates hatch_build.py
mypy
python -m pytest tests/ -v --tb=short -W error
```

Khi kiểm tra một lỗi, chạy riêng test tái hiện trước rồi chạy lại cả bộ. Với thay đổi trong package, kiểm tra thêm bản namespace do build tạo.

```bash
MYPYPATH=build mypy --explicit-package-bases build/fbchat_v2
MYPYPATH=build:src:examples mypy --explicit-package-bases examples
```
<!-- tab:test-go | Go bridge -->
Cài Go {{go_version}} trở lên, Git và trình biên dịch C cho race detector. Bắt đầu ở gốc repository.

```bash
git submodule update --init --recursive bridge-e2ee/meta
go -C bridge-e2ee test -count=1 ./...
go -C bridge-e2ee vet ./...
go -C bridge-e2ee run golang.org/x/vuln/cmd/govulncheck@v1.8.0 ./...
CGO_ENABLED=1 go -C bridge-e2ee test -race -count=1 ./...
```

Dùng [kiểm tra RPC cục bộ](#e2ee-setup-method-2-compile-from-source) để xác minh handshake của binary mới. Test Go chạy trong module bridge, tách biệt với test Python.
<!-- tab:test-release | Wheel và sdist -->
Dùng Python 3.11 và thư mục đầu ra mới. Lệnh `validate` chỉ kiểm tra tên tag khớp phiên bản. Các bước sau dựng và kiểm tra metadata tại máy.

```bash
python -m pip install "build==1.5.0" "hatchling==1.32.0" "twine==7.0.0"
python scripts/release_artifacts.py validate --release-tag v{{version}}
python -m build --no-isolation --outdir dist/local-check
python -m twine check --strict dist/local-check/*
```

Cài từng gói trong một môi trường sạch riêng rồi dùng [verify_distribution.py]({{source}}/scripts/verify_distribution.py) với đường dẫn tới tệp tương ứng. Wheel từ checkout thường dùng để kiểm tra import. Bản phát hành còn có bước gắn checksum cho bridge. [Nhánh `pypi`]({{repo}}/blob/pypi/PACKAGING.md) giữ mã `src/fbchat_v2` từ sdist đã xác minh và cấu hình đóng gói riêng. Dùng wheel và sdist gốc từ GitHub Release khi đối chiếu với PyPI.
<!-- /tabs -->

## Kiểm tra một bản phát hành {#quality-release-checklist}

1. So sánh tag, `pyproject.toml`, `fbchat_v2.__version__` và `bridgeVersion`. Đối chiếu [ghi chú thay đổi](#changelog) với tính năng cần dùng.
2. Mở [kết quả CI]({{repo}}/actions/workflows/ci.yml) của đúng commit. Kiểm tra cả bộ test, Docker, RPC và gói Python.
3. Trong [GitHub Release]({{repo}}/releases/tag/v{{version}}), đối chiếu năm binary với `SHA256SUMS`, wheel và sdist với `SHA256SUMS-python`. Kiểm tra lại tên và digest của gói trên [PyPI]({{pypi}}).
4. Tạo môi trường mới, chạy [kiểm tra import](#install-check-import-capability) và thử bot với người đã đồng ý. Tách kết quả kiểm thử ngoại tuyến khỏi kết quả kết nối thật.
