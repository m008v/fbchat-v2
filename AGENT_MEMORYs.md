# Agent Memories

## 2027-01-03 - Định dạng mã và ví dụ trên nhánh pypi

- **Thay đổi** Ngắt ba dòng import trong `_bot.py`, `_bridge_process.py`, `_router.py` và định dạng hai ví dụ Python trong mỗi README. AST của ba module và 12 đoạn Python trong hai README giữ nguyên. Đã ghi cách định dạng sau khi đồng bộ bản phát triển vào `PACKAGING.md`.
- **Checksum** Ruff Format dùng cùng ngoại lệ với Black cho `_bridge_checksums.py`. Ruff lint vẫn kiểm tra file này. Đã đối chiếu từng byte với wheel chính thức và kiểm tra SHA-256 của cả hai bản phân phối v2.4.4. Không phát hành bản mới.
- **Kiểm tra** `black --check .`, `ruff format --check .`, `ruff check .`, mypy, compileall, UTF-8, build và Twine strict đạt. Với `-W error`, checkout đạt 17/17 test, wheel trên Python 3.12 và sdist trên 3.14 mỗi bản đạt 17 test đóng gói và 149 test chức năng. Từng bản cài khớp 83 file nguồn.
- **Đối chiếu main** Trên macOS với Python 3.12, bộ test tại `a00e1ab` đạt 1.783 ca, bỏ qua hai ca ACL riêng Windows. Bản sao đã định dạng ba import đạt thêm 174/174 ca chức năng.

## 2027-01-03 - Đồng bộ chú thích hàm từ main sau v2.4.4

- **Phạm vi** Lấy 844 chú thích tiếng Việt (670 `def`, 174 `async def`) trong 63 file từ bản sinh bởi `scripts/sync_canonical_package.py` ở `a00e1ab`. Gói không chứa `src/main.py` và hai script thử E2EE nên 45 chú thích ở đó chỉ có trên main.
- **Đối chiếu** AST trước và sau giống nhau. Giữ nguyên phiên bản 2.4.4 và năm checksum bridge đã phát hành. Wheel dựng thử chỉ khác wheel chính thức ở 63 file có chú thích và `RECORD`. Hai file chính thức vẫn khớp `SHA256SUMS-python`. Không phát hành bản mới.
- **Kiểm tra** Checkout đạt 17/17 test. Cài riêng wheel trên Python 3.12 và sdist trên 3.14, mỗi môi trường khớp 83/83 file, qua 17 test đóng gói và 149 test bot, CLI và webhook với `-W error`. Compileall, Ruff lint, mypy, pip check, Twine strict và quét UTF-8 đạt.
- **Định dạng** So với `46a7033`, Black và Ruff không đề xuất sửa thêm dòng nào. Vẫn còn ba import dài do thêm tiền tố `fbchat_v2.` và đề xuất đổi dấu nháy của Ruff trong file checksum do workflow tạo. Giữ nguyên để khớp nguồn.

## 2027-01-03 - Đã công bố 2.4.4 trên GitHub và PyPI

- Đã push mã gói ở `abdb267` và kiểm tra cả 93 file trên remote, gồm 83 file trong `src/fbchat_v2`, trước khi công khai [GitHub Release v2.4.4](https://github.com/m008v/fbchat-v2/releases/tag/v2.4.4) lúc 00:24:39 giờ Việt Nam. Bản Latest có chín file. Tải ẩn danh cả chín file đều khớp bản đã xác minh.
- [PyPI 2.4.4](https://pypi.org/project/fbchat-v2/2.4.4/) nhận wheel lúc 00:25:09 và sdist lúc 00:25:11 cùng ngày. Đã kiểm tra Project JSON, Version JSON và Simple API. Cả hai file tải lại khớp từng byte với GitHub. SHA-256 wheel là `e71739ad020d2d5311183260647824fcde7e6a6436626041f10ecdd7d3a040f2`, sdist là `2889ac0ba2f642fc1eed272892afaaa2dfa0d6c9d4e8980f4012f8b2ce05369c`.
- Cài riêng wheel và sdist từ PyPI trong hai môi trường Python 3.11 với bốn extra. Mỗi môi trường qua pip check, kiểm tra distribution, 83 file, năm checksum, CLI 2.4.4, cài bridge macOS ARM64 từ cache rỗng, smoke RPC và dùng lại cache. Mỗi bản cài đạt 17 test đóng gói và 695 ca chức năng chọn lọc với `-W error`. Không dùng tài khoản Facebook thật.

## 2027-01-03 - Đồng bộ bản 2.4.4 từ GitHub Draft Release

- Nhánh `pypi` nhận đủ 83 file package, README Việt và Anh, CHANGELOG và LICENSE từ sdist của bản nháp 507869524. Giữ cấu hình build riêng. Cập nhật phiên bản, năm checksum và danh sách module bridge trong test đóng gói.
- Tag `v2.4.4` trỏ tới `7a627ef`. CI main 53330073032 và CI tag 53330396927 đạt 13/13 job mỗi lượt. Release 53330396838 đạt 21/21. Đã đối chiếu chín digest, hai manifest và tám chứng thực nguồn gốc. Cả năm bridge build độc lập từ tag khớp từng byte với GitHub.
- Pytest trên checkout đạt 17/17. Mỗi bản cài riêng từ wheel và sdist đạt 17 test đóng gói và 695 ca chọn lọc với `-W error`. Build đối chứng khớp 88 file trong wheel và metadata sdist. Compileall, Ruff lint, mypy, Twine strict và UTF-8 đạt. Không dùng tài khoản Facebook thật.
- Ruff format và Black đạt trên test và mã gốc ở main. Hai công cụ đề xuất ngắt dòng import dài trong ba file sinh tự động `_bot.py`, `_router.py`, `_bridge_process.py` sau khi thêm tiền tố `fbchat_v2.`. Giữ nguyên các file từ sdist để bảo toàn nội dung bản phát hành.

## 2026-12-28 - Đã công bố 2.4.3 trên GitHub và PyPI

- [GitHub Release v2.4.3](https://github.com/m008v/fbchat-v2/releases/tag/v2.4.3) là Latest, có chín file. Nhánh pypi đã nhận source ở `84d43b8` trước khi công khai. Tải ẩn danh cả chín file đều khớp bản đã xác minh.
- [PyPI 2.4.3](https://pypi.org/project/fbchat-v2/2.4.3/) đã nhận đúng wheel và sdist của GitHub. Đã kiểm tra Project JSON, Version JSON, Simple JSON và tải lại cả hai file. Không yanked, khớp từng byte. SHA-256 wheel là `b88bc35dc1081b004571be351182689f4c6a244941ed0e2881cf3c53f1974565`, sdist là `50ef698cc564e7c728d9f01140e80fff26848b4f0b3d03e017b9d8cdcd418f03`.
- Hai môi trường Python 3.11 cài riêng từ PyPI bằng wheel và sdist cùng các extra. Cả hai qua pip check, kiểm tra distribution, so sánh 75 file, CLI 2.4.3, cài bridge từ cache trống và smoke RPC macOS ARM64. Không dùng tài khoản Facebook thật.

## 2026-12-28 - Đồng bộ 2.4.3 từ GitHub Draft Release

- Lấy 75 file package, README hai ngôn ngữ, CHANGELOG và LICENSE từ sdist chính thức của draft 499927508. Giữ cấu hình đóng gói riêng. Bổ sung `_bridge_pipes.py` và `_mqtt_client.py`. Metadata, bản ghi checksum trong test và cấu hình pytest khớp phiên bản mới.
- Tag `v2.4.3` trỏ đến `3645fdb`. CI main 52159431135 và CI tag 52159743867 cùng đạt 13/13 job. Release 52159743703 đạt 21/21. Đã đối chiếu chín file với digest GitHub, hai manifest, checksum nhúng, xác minh attestation của năm bridge, wheel, sdist và SHA256SUMS-python.
- Compileall, Ruff, Black, mypy, 17 test nhánh pypi, build đối chứng, Twine strict và UTF-8 đạt. 75 file package và metadata đối chứng trùng bản chính thức. Mỗi bản cài từ wheel và sdist chính thức đạt 17 test đóng gói và 373 test chọn lọc với `-W error` trong môi trường riêng. Bridge macOS ARM64 đạt RPC và kiểm thử đóng, khởi động lại.
- Chỉ dùng hai artifact nguyên bản của GitHub khi công bố lên PyPI. Chưa dùng tài khoản Facebook thật.

## 2026-12-21 — Đã phát hành 2.4.2 trên GitHub và PyPI

- GitHub Release 490775975 đã công khai, đặt làm Latest và có chín file. Tag v2.4.2 trỏ tới 273de61. Nhánh pypi đã nhận mã gói ở d49aebf. CI main 50739797210, CI tag 50740159966 và Release 50740160055 đều đạt.
- Đã tải đúng hai gói chính thức lên PyPI và kiểm tra lại qua API dự án, Simple và tải xuống trực tiếp. Từng byte trùng GitHub, không yanked. Wheel có SHA-256 `e54b515fd82217ffb929b34047cb70a39e3cbdc92752d2dea279ff3ce33c032f`, sdist có SHA-256 `b6e5274f877468f77bfa24bf1e91a1cf58abbe772130dc884d07ea4f08ee999e`.
- Cài mới từ PyPI với encrypted-storage, redis-storage và webhook. CLI báo 2.4.2, 73 file khớp wheel. Chạy lại trực tiếp sau khi trình kiểm thử chạm giới hạn 600 giây, `fbchat bridge install` với cache trống kiểm đúng checksum của binary Windows amd64 và RPC đạt. Chưa thử Messenger thật.

## 2026-12-21 — Đồng bộ bản 2.4.2 từ GitHub Draft Release

- Lấy 73 file trong `src/fbchat_v2` cùng README hai ngôn ngữ, CHANGELOG và LICENSE từ sdist của draft 490775975, workflow Release 50740160055, tag v2.4.2 tại 273de61. Giữ cấu hình build riêng của nhánh. Đối chiếu SHA256SUMS-python, hai chứng thực GitHub cho gói Python và năm checksum bridge nhúng trong gói.
- Cập nhật phiên bản, PACKAGING.md và các test về checksum, thứ tự import, webhook. Bỏ mock thay toàn bộ asyncio.sleep để heartbeat và retry chạy với thời gian thực.
- Compileall, Ruff, Black, mypy và 17 test packaging đạt. Build đối chứng có metadata và 73 file package khớp bản chính thức. Twine strict và cài sạch đạt. Mỗi gói chính thức qua 220 test chọn lọc sau khi đổi đường dẫn import trong bản sao test tạm. Không dùng bản build đối chứng để phát hành.

## 2026-12-15 — Xác nhận phát hành PyPI và GitHub Release v2.4.1 thành công

- Công khai GitHub Release `v2.4.1` (`482067703`) làm bản `Latest` và upload
  nguyên hai artifact đã xác minh từ Draft lên PyPI (`https://pypi.org/project/fbchat-v2/2.4.1/`):
  - `fbchat_v2-2.4.1-py3-none-any.whl` (`252957` byte, `sha256:2f521b035ab977a03424757fdcd3aaaaa03dd25ef282e0666c44c0f0162148c9`)
  - `fbchat_v2-2.4.1.tar.gz` (`216238` byte, `sha256:6b8e7bb647bef2b13aafb839db36e2e50129a340a9a6b29b49de82f7671ac393`)
- Kiểm tra PyPI Simple/Project JSON: `2.4.1` không yanked, tải lại cả wheel lẫn
  sdist khớp từng byte SHA-256 với artifact GitHub Release.
- Cài mới trực tiếp từ `pypi.org/simple/` (`fbchat-v2[encrypted-storage,redis-storage,webhook]==2.4.1`)
  trong venv sạch: `fbchat 2.4.1`, `fbchat bridge install` tải và kiểm tra
  SHA-256 Go bridge `2.4.1`, `smoke_bridge_rpc.py` (`Native bridge JSON-RPC smoke test: OK`),
  `verify_distribution.py` (`Distribution smoke test: OK`) và `LIVE_PYPI_IMPORT_OK 2.4.1` đều đạt.

## 2026-12-15 — Đồng bộ package 2.4.1 đã bind checksum từ GitHub Draft Release

- Đồng bộ 71 file package trong `src/fbchat_v2`, `README.md`, `README_EN.md`,
  `CHANGELOG.md` và `LICENSE` khớp từng byte với sdist `fbchat_v2-2.4.1.tar.gz`
  từ GitHub Draft Release `482067703` (tag `v2.4.1` / `b3a3686`, Release run
  `49353014553`, CI tag run `49353014570`).
- Năm digest Go bridge trong `src/fbchat_v2/_messaging/_bridge_checksums.py`
  khớp `SHA256SUMS`; wheel `2f521b03...` và sdist `6b8e7bb6...` qua Twine
  strict, `release_artifacts.py verify` và RPC smoke Windows `2.4.1`.
- Cập nhật `PACKAGING.md` và `tests/test_packaging_regressions.py` kiểm tra
  chính xác năm SHA-256 của bản `2.4.1`.

## 2026-12-14 — Đồng bộ bản phát triển 2.4.1 sang nhánh pypi

- Đồng bộ 71 file trong `src/fbchat_v2` từ đầu ra đã kiểm tra của checkout
  `main`, gồm router E2EE, proxy MQTT và API gửi bất đồng bộ. Cập nhật metadata,
  README hai ngôn ngữ, changelog, `PACKAGING.md` và test hồi quy.
- `compileall`, Ruff, Black, mypy, 17 test package và 29 test receipt đều đạt.
  Wheel và sdist qua `twine check --strict`, khớp từng byte của 71 file package
  và cài được trong hai môi trường sạch. Cả hai trả về `fbchat 2.4.1` và chỉ
  duyệt 256 phần tử khi nhận 100.000 ID trùng, rỗng hoặc sai kiểu.
- Quét UTF-8 và mojibake trên các file đồng bộ không phát hiện lỗi. Chưa
  phát hành. Khi có GitHub Draft Release `v2.4.1`, cần đồng bộ lại từ sdist
  đã xác minh đủ năm checksum bridge trước khi upload PyPI.

## 2026-12-10 — Xác nhận phát hành PyPI và GitHub Release v2.4.0 thành công

- Công khai GitHub Release `v2.4.0` (`475736678`) làm bản `Latest` và upload
  nguyên hai artifact đã xác minh từ Draft lên PyPI (`https://pypi.org/project/fbchat-v2/2.4.0/`):
  - `fbchat_v2-2.4.0-py3-none-any.whl` (`245751` byte, `sha256:4b94dd2732869f8adfec0546efc8b5f73f11be0c26a3c0be1bb874f43daa93e7`)
  - `fbchat_v2-2.4.0.tar.gz` (`209240` byte, `sha256:71d40d377abb9aaf4b0cff3903cffac1f8bf70c26061e90a8fa5ec97b838f339`)
- Kiểm tra PyPI Simple/Project JSON: `2.4.0` không yanked, tải lại cả wheel lẫn
  sdist khớp từng byte SHA-256 với artifact GitHub Release.
- Cài mới trực tiếp từ `pypi.org/simple/` (`fbchat-v2[encrypted-storage,redis-storage,webhook]==2.4.0`)
  trong venv sạch: `fbchat 2.4.0`, `fbchat bridge install` tải và kiểm tra
  SHA-256 Go bridge `2.4.0`, `smoke_bridge_rpc.py` (`Native bridge JSON-RPC smoke test: OK`),
  `verify_distribution.py` (`Distribution smoke test: OK`) và `LIVE_PYPI_IMPORT_OK 2.4.0` đều đạt.

## 2026-12-10 — Đồng bộ package 2.4.0 đã bind checksum từ GitHub Draft Release

- Đồng bộ 70 file package trong `src/fbchat_v2`, `README.md`, `README_EN.md`,
  `CHANGELOG.md` và `LICENSE` khớp từng byte với sdist `fbchat_v2-2.4.0.tar.gz`
  từ GitHub Draft Release `475736678` (tag `v2.4.0` / `d9894ce`, Release run
  `48389967915`, CI tag run `48389967840`).
- Năm digest Go bridge trong `src/fbchat_v2/_messaging/_bridge_checksums.py`
  khớp `SHA256SUMS`; wheel `4b94dd27...` và sdist `71d40d37...` qua Twine
  strict, `release_artifacts.py verify` và RPC smoke Windows `2.4.0`.
- Cập nhật `PACKAGING.md` và `tests/test_packaging_regressions.py` kiểm tra
  chính xác năm SHA-256 của bản `2.4.0` cùng toàn bộ 14 test offline.

## 2026-12-10 — Đồng bộ Kèo #3 (Redis WebhookAdapter, retry và /livez) sang nhánh pypi

- Đồng bộ toàn bộ 70 file package trong `src/fbchat_v2` từ `build/fbchat_v2`
  của nhánh `main` (`b1ad8c9`), bổ sung `src/fbchat_v2/_messaging/_webhook_store.py`,
  `src/fbchat_v2/webhook.py` (Redis phân tán, `WebhookRetryPolicy`, `GET /livez`),
  `BotManager.liveness()`, 3 metric webhook (`fbchat_webhook_*`) cùng `README.md`,
  `README_EN.md`, `CHANGELOG.md` và cập nhật `PACKAGING.md`.
- Mở rộng `tests/test_packaging_regressions.py` lên 14 test, bổ sung kiểm thử
  `WebhookAdapter` + `WebhookRetryPolicy` + `FakeRedis` relay đa worker, atomic
  single-use (`200` + `410`), `/livez` và Prometheus metrics thông qua `fbchat_v2.webhook`.
- Kiểm tra trên `fbchat-v2-pypi`: `compileall`, `ruff`, `black --check` (61 file),
  `mypy` (61 file), `pytest` (14/14), build wheel/sdist qua `twine check --strict`,
  cài đặt sạch cả wheel lẫn sdist ở `$env:TEMP` (`import fbchat_v2`, `from fbchat_v2 import ...`,
  `fbchat 2.4.0`, `_webhook_store`) và quét UTF-8/mojibake đều đạt.

## 2026-12-10 — Đồng bộ snapshot 2.4.0 từ main sang nhánh pypi

- Đồng bộ toàn bộ 69 file package trong `src/fbchat_v2` từ `build/fbchat_v2`
  của nhánh `main` (`8915e92`), bổ sung 6 module mới (`_messaging/_router.py`,
  `_messaging/_bridge_redaction.py`, `_messaging/_bridge_errors.py`,
  `_messaging/_bridge_binary.py`, `_messaging/_bridge_process.py`,
  `_messaging/_bridge_watchdog.py`) cùng `README.md`, `README_EN.md`,
  `CHANGELOG.md` khớp byte.
- Cập nhật `pyproject.toml` lên `2.4.0`, `MANIFEST.in` và `PACKAGING.md` (giữ
  cấu hình build package-only và `_bridge_checksums.py` chưa bind digest vì
  chưa cắt tag/release `v2.4.0` — chưa upload bản phát hành PyPI).
- Mở rộng `tests/test_packaging_regressions.py` lên 13 test kiểm tra đầy đủ
  36 export của `fbchat_v2`, toàn bộ 60 file `.py` không còn import bare
  `_core`/`_features`/`_messaging`, DAG 6 module bridge, `BotRouter`,
  `BridgeActions`, `fbchat_v2.cli` và trạng thái checksum pre-release.
- Kiểm tra: `compileall`, `ruff`, `black --check` (60 file), `mypy` (60 file
  trong `src/fbchat_v2`), `pytest` (13/13), kiểm tra extras (`webhook`,
  `encrypted-storage`, `redis-storage` với `FakeRedis`), build wheel/sdist
  qua `twine check --strict`, `verify_wheel` + sdist allowlist (76 file), và
  cài đặt sạch từ cả wheel lẫn sdist ở `$env:TEMP` (`import fbchat_v2`,
  `from fbchat_v2 import ...`, `BotRouter`, `fbchat 2.4.0`) đều đạt.

## 2026-12-03 — Đổi địa chỉ tài liệu trên nhánh pypi

- Đổi link tài liệu trong README Việt/Anh, changelog và metadata PEP 621
  sang `https://nqminkhuy.com/fbchat/`. PACKAGING ghi nhận lần đồng bộ
  từ release 2.3.6 và lần cập nhật link sau đó.
- Bảy regression test đạt. Wheel và sdist build thử trong thư mục tạm
  qua Twine strict. Metadata và README đóng gói đều chứa link mới.
- Đã quét UTF-8 và mojibake trên năm file tài liệu và metadata thay đổi.

## 2026-12-03 — Đồng bộ package 2.3.6 từ bản phát hành

- Đồng bộ 63 file package, README Việt/Anh, changelog và LICENSE từ sdist
  của GitHub draft 466699039. Tag `v2.3.6` trỏ main `15d045e`. Workflow
  Release `46936020953` đạt 21/21 job.
- Năm digest bridge nhúng trong package khớp `SHA256SUMS`. Đồng bộ metadata
  PEP 621, CLI `fbchat` và extras theo sdist, giữ cấu hình build package-only.
- Cài wheel và sdist của draft vào hai môi trường riêng, kiểm dependency,
  import và CLI `fbchat 2.3.6`. Bảy regression test, Ruff, Black, mypy,
  compileall và Twine strict đều đạt. Wheel kiểm thử khớp 68 member của
  wheel phát hành. Sdist cục bộ khớp payload theo allowlist package-only.

## 2026-11-18 — Đồng bộ source phát hành 2.3.5

- **Mục tiêu:** cập nhật nhánh pypi từ release v2.3.5 đã xác minh, rồi public
  GitHub và upload đúng artifact lên PyPI theo kế hoạch được m008v duyệt.
- **Đã thực hiện:** lấy 55 file package và ba tài liệu gốc từ sdist của draft
  release 450278464, source ec26e54c550d99aab31c666e5e2865794527bdf2. Cả
  58/58 file khớp byte; cập nhật metadata, PACKAGING và fixture năm hash mới.
  Giữ cấu hình package-only, MANIFEST.in và mypy riêng; không merge main.
- **Quyết định kỹ thuật:** version stable 2.3.5 thay cho tên alpha ban đầu.
  Checksum bridge lấy từ artifact mới, không giữ hash 2.3.4 hoặc placeholder.
  Build local chỉ kiểm thử; upload sẽ dùng nguyên wheel/sdist GitHub đã tải.
- **Kiểm tra:** release workflow 44350683239 success, đủ chín asset khớp API
  digest và hai manifest; embedded checksum và native Windows RPC đạt.
  PyPI checkout 7/7 test offline, Ruff, Black, mypy 46 file, compileall,
  build/Twine strict đạt; từng member wheel local khớp production. Cài wheel
  và sdist production trong hai venv mới, verifier và dependency check đạt.
  UTF-8/mojibake, secret và diff được kiểm trước commit.
- **Kết quả phát hành:** commit 0bc402e đã push pypi trước khi public stable
  GitHub Release 450278464 thành Latest và upload nguyên hai artifact lên PyPI.
  Registry latest xác nhận 2.3.5; hai file không yanked, tải lại khớp byte GitHub.
  Wheel SHA-256: 77fcfc3aed1c6726561413e4e5d2947408ee59c1798597645a73ccc64f4221d8.
  Sdist SHA-256: 3e071bd5e45f9c2b87f4b40636935c1c80ea9f60a825cfcf6980c990a068da70.
  Fresh install trực tiếp pypi.org/simple, verifier và dependency check 13
  package đạt. Endpoint version JSON từng cache 404 sau upload; project JSON
  và Simple JSON xác nhận version/hash đúng, không upload lại để xử lý cache.
- **Việc còn lại:** không còn bước phát hành 2.3.5; không mở Facebook live.

## 2026-11-18 — Đồng bộ package sau khi main bỏ source trùng

- **Mục tiêu:** cập nhật checkout fbchat-v2-pypi và push nhánh pypi theo main;
  chưa phát hành hoặc mở live.
- **Đã thực hiện:** đồng bộ 54/54 file package từ output generator của main
  c3daad3, gồm facade và tài liệu module; giữ nguyên file checksum bridge đã
  bind cho 2.3.4. Đồng bộ README Việt/Anh, link docs mới và ví dụ; cập nhật URL
  Documentation, include .gitignore trong sdist và hướng dẫn PACKAGING.md.
- **Quyết định kỹ thuật:** src/fbchat_v2 là source duy nhất của checkout này,
  không phải bản trùng như ở main. Giữ layout package-only, MANIFEST.in và
  mypy riêng; không merge main, copy source legacy hoặc thêm build hook cần
  generator. Main dùng build/fbchat_v2 để sinh package; version hai bên vẫn 2.3.4.
- **Kiểm tra:** pytest có guard offline 7/7 đạt; Ruff, Black, mypy 46 file,
  compileall, build wheel/sdist, exact archive allowlist và Twine strict đạt.
  Cài riêng wheel và sdist bằng dependency cache offline; import/verifier,
  metadata Documentation, năm bridge checksum và dependency check 13 package
  mỗi môi trường đạt. UTF-8/mojibake, secret, diff và phạm vi staging được
  kiểm trước commit. Không đọc cookie/device hoặc kết nối Facebook live.
- **Việc còn lại:** đây là snapshot development chưa phát hành lại. Không đổi
  tag, GitHub Release, artifact production hoặc upload PyPI cùng version.

## 2026-11-18 — Rà cache và đồng bộ ignore với main

- Mục tiêu: bỏ cache khỏi Git nếu còn, đồng bộ rule ignore và giữ file cục bộ.
- Đã thực hiện: rà tracked paths và tracked-but-ignored; không tìm thấy cache
  hoặc artifact thông dụng đang được track. Bổ sung rule Visual Studio, IDE,
  Hypothesis/tox/nox, coverage, venv, log, database và công cụ cục bộ từ main.
- Quyết định kỹ thuật: giữ rule riêng cho package, artifact và config runtime;
  giữ AGENT_MEMORYs.md đang được track để lưu lịch sử kỹ thuật của nhánh pypi.
- Kiểm tra: ignore probes, tracked cache scan, diff và UTF-8/mojibake;
  không đổi source, metadata, dependency hoặc artifact phát hành.
- Việc còn lại: không sửa lịch sử Git, không xóa file trên máy.

## 2026-10-21 — Đồng bộ reconnect và chuẩn bị PyPI 2.3.4

### Mục tiêu
- Đồng bộ reconnect, commit/push pypi trước khi public GitHub v2.3.4 và PyPI;
  không mở live Facebook/Messenger.

### Đã thực hiện
- Lấy 55 canonical file cùng README Việt/Anh và changelog từ verified sdist,
  source aa7abd0386ef1d4cabf8ce592d0f2cf308d8f4f6. Cả 58 file khớp byte.
- Nâng version 2.3.4, PACKAGING, năm hash fixture theo manifest và hai test
  public reconnect/status cùng capability structuredConnectionStatus.
- Giữ mypy package-only, Black exclude checksum generated và MANIFEST.in;
  thêm /.state/ vào gitignore vì device/session file chứa key.

### Kiểm tra
- Release workflow 39622736668 thành công; chín asset tải lại khớp API digest,
  cả hai manifest và checksum bridge nhúng. Twine strict, fresh production
  wheel install/verifier và native Windows RPC smoke không credential đạt.
- Main full suite 530/530 offline đạt. Checkout này 7/7 regression test, Ruff,
  mypy 46 file, Black 46 file và compileall đạt; dev tools mainvenv dùng
  PYTHONPATH trỏ đúng source/metadata sibling 2.3.4, không tải thêm dependency.
- Local build wheel/sdist và Twine strict đạt; nội dung từng member wheel
  khớp production. Chỉ upload artifact GitHub gốc, không dùng build thử.
- QA độc lập xác nhận 58/58 file và 5/5 hash fixture khớp, không có namespace
  legacy/token signature trong payload đã quét; diff check đạt.

### Việc còn lại
- Không còn bước phát hành 2.3.4. Giữ artifact/toolenv ngoài Git; bản build thử
  không được dùng thay artifact production.
- Chưa có thêm bằng chứng provider-live; cold restart/network thật vẫn hoãn.

### Kết quả phát hành
- Commit 1ba974de8aa52b188e949eeef3227b53af4bc1ff đã push fast-forward lên
  origin/pypi trước khi public draft 419703838 thành GitHub Release v2.3.4.
- Upload nguyên wheel/sdist GitHub đã xác minh bằng Twine 7/Windows keyring;
  credential không nằm trong source, command line hoặc log.
- Public PyPI 2.3.4 có đúng hai file không yanked; tải lại khớp byte GitHub:
  wheel 9237b68fc99483100f543da6c6327581b7432630124f95e2fd0b85a73cc21536;
  sdist 43498ffc92c151de60f7a20467d6b046fdcfb581b55396a6545aba6b4927c690.
- Fresh install trực tiếp pypi.org/simple vào venv mới đạt dependency check
  13 package, distribution verifier, version/export/policy và năm bridge hash.
- URL: https://pypi.org/project/fbchat-v2/2.3.4/ và
  https://github.com/m008v/fbchat-v2/releases/tag/v2.3.4.
- Chỉ cập nhật memory sau phát hành; không rebuild/thay artifact hoặc tag.

## 2026-10-16 — Đồng bộ source đóng gói 2.3.3

### Mục tiêu
- So sánh checkout `fbchat-v2-pypi`, đồng bộ bản 2.3.3, push nhánh `pypi`
  và publish PyPI theo yêu cầu m008v. Không mở lại Facebook/Messenger live.

### Đã thực hiện
- Lấy 54 file `src/fbchat_v2` và README Việt/Anh, changelog từ verified sdist
  của GitHub Release `v2.3.3`, source commit `c77ad702867456526225d99fc6e54d1470b00d31`.
  Cả 57 file khớp byte với sdist; so với 2.3.2 có 12 file canonical thay đổi,
  gồm tám README và bốn file runtime/version/checksum.
- Cập nhật version và URL repository trong `pyproject.toml`, fixture version
  cùng năm hash bridge trong test, và hướng dẫn `PACKAGING.md`.
- Giữ cấu hình mypy package-only, Black exclude cho checksum generated,
  `.gitignore`, `MANIFEST.in` và lịch sử riêng của branch `pypi`.
- Bỏ cụm tên release/tag khỏi đoạn mở đầu README Việt/Anh theo yêu cầu.

### Quyết định kỹ thuật
- Không copy checksum placeholder từ main; dùng năm hash đã bind trong sdist
  và đối chiếu manifest, GitHub asset digest trước khi đồng bộ.
- Chỉ upload wheel/sdist tải từ GitHub Release. Build thử cục bộ không dùng
  để phát hành, dù tên member và nội dung wheel khớp production.
- Artifact đã xác minh nằm trong `.artifacts/release-2.3.3-20261016/assets/`;
  không đưa artifact, virtualenv, cookie hoặc dữ liệu chat vào Git.

### Kiểm tra
- GitHub Release run `38904158766` đạt đủ 20 job. Chín asset public khớp
  SHA-256 từ API GitHub và cả hai manifest; embedded bridge checksums,
  archive layout/metadata và Twine 7 strict đều đạt.
- Checkout PyPI: `5 passed`; Ruff, Black (45 file), mypy (45 source file),
  compileall, build wheel/sdist và dependency check (34 package) đạt.
- Fresh wheel install/import đúng 2.3.3; QA độc lập xác nhận 57/57 file khớp
  sdist, test không nới assertion. UTF-8 strict, mojibake và diff check đạt.

### Việc còn lại
- Chưa có thêm bằng chứng live cold restart/network; các ca này vẫn hoãn.

### Kết quả phát hành
- Commit đồng bộ `d35e6f6b5221e258a309df325d56a0c87fd10d2d` đã push
  fast-forward lên `origin/pypi`, không merge hoặc force branch.
- Đã upload exact wheel/sdist từ thư mục assets đã xác minh bằng Twine 7,
  dùng Windows keyring qua cơ chế của Twine; không đọc hoặc in token.
- Public PyPI `2.3.3` trả đúng hai file, không yanked. Tải lại cả hai khớp
  byte với GitHub Release: wheel
  `10417e4bdf7d2798333e521a5897fb976cdbc399e85107ad9cd2f3773ff4680b`,
  sdist `b571511e59e7e7a8da648c09f4fd474a6a1855eaa00ecc1128cc11240450d674`.
- Fresh install trực tiếp `https://pypi.org/simple` vào môi trường mới đạt
  import/version/public namespace 2.3.3 và dependency check (13 package).
- Chỉ cập nhật memory sau phát hành; không rebuild, thay artifact hoặc tag.

## 2026-09-15 — Đồng bộ source đóng gói v2.3.2

### Mục tiêu
- Đồng bộ toàn bộ package runtime từ release thay thế `fbchat-v2==2.3.2`, giữ branch `pypi` làm checkout đóng gói độc lập và chuẩn bị phát hành đúng artifact đã qua CI.

### Đã thực hiện
- Thay toàn bộ `src/fbchat_v2` bằng payload từ sdist GitHub Release `v2.3.2` target commit `981d0996db0a01af45526f8270d83559d5a3ef2e`; bổ sung module `_core/_console.py` và đồng bộ metadata, README, changelog, license cùng regression test bridge.
- Đồng bộ mọi version đang hoạt động sang `2.3.2` và bind năm bridge binary đúng checksum của GitHub Release `v2.3.2`.
- Thay artifact lần đầu bị chặn do owner GitHub cũ bằng replacement wheel/sdist đã sửa canonical repository `m008v/fbchat-v2`; regression test khóa exact API và asset URL owner.
- Cập nhật `PACKAGING.md` để phân biệt build thử cục bộ với hai artifact production; production không rebuild từ checkout này.
- Sửa bảy ký tự điều khiển tồn tại từ các Windows path bị escape sai trong lịch sử `AGENT_MEMORYs.md`; không thay đổi nội dung kỹ thuật tương ứng.
- Commit đồng bộ `700890d301c4a697b77cc2bbc7f72f6998333d5b` (`chore(pypi): synchronize v2.3.2 release source`) đã push fast-forward lên `origin/pypi`.
- Upload đúng replacement wheel và sdist lên PyPI bằng token lấy từ Windows keyring; credential không xuất hiện trong source, command line hoặc log.

### Quyết định kỹ thuật
- Lấy verified sdist làm nguồn đồng bộ thay vì copy từ working tree hoặc rebuild tùy hứng, tránh cùng version nhưng khác payload.
- Giữ cấu hình mypy riêng cho layout package-only `src/fbchat_v2`; metadata và runtime source vẫn tương thích với artifact release.
- Loại file checksum được release workflow sinh tự động khỏi Black để branch không tự sửa payload đã ký hash.

### Kiểm tra
- Runtime source khớp byte-for-byte 54 file trong verified sdist; không còn tham chiếu active `2.3.0` hoặc `2.3.1` ngoài changelog/memory lịch sử.
- Compileall, Ruff, Black in-process 45 file, mypy 45 source file và 5/5 pytest đều đạt; Twine strict và distribution verifier đạt cho wheel/sdist production.
- Isolated build bằng Hatchling 1.32.0 đạt; wheel build thử có toàn bộ member/content giống wheel production, nhưng không dùng để upload vì archive bytes khác.
- Replacement wheel SHA-256: `f7ea64c950b646b8c284086cd52b84d0825162f9f7d67b7a1880ca2433477832`; sdist SHA-256: `59f83b05167d4ebd3fa2d8a273817ab513c76faaa6e60ea5b46c41c1732dc8c7`.
- PyPI JSON trả đúng version `2.3.2`, đúng hai file/hash/kích thước, không bị yanked; public wheel/sdist tải lại khớp byte-for-byte với GitHub Release replacement.
- Fresh install trực tiếp từ `https://pypi.org/simple` đạt; `pip check`, import/version, canonical owner `m008v/fbchat-v2`, năm bridge checksum và distribution verifier đều đạt.

### Việc còn lại
- Không còn bước phát hành 2.3.2. PyPI hiện không có PEP 740 provenance vì upload cục bộ bằng Twine/token; tính toàn vẹn vẫn được đối chiếu bằng SHA-256 với artifact GitHub đã attest.
- Chưa chạy smoke bằng tài khoản Facebook thật; cần credential và hoạt động provider được cho phép riêng.

## 2026-09-07 — Đồng bộ tài liệu Facebook features & _reactionPost.py
- Viết mới và cập nhật toàn diện hệ thống tài liệu `README.md` liên quan đến `fbchat_v2._features._facebook`.
- Tạo mới `src/fbchat_v2/_features/_facebook/README.md` và `README_EN.md` tài liệu hóa 13 module cá nhân kèm tiêu điểm `_reactionPost.py` (bảng cảm xúc, alias, telemetry, chuẩn hóa Base64 target ID, code mẫu).
- Cập nhật cấu trúc thư mục, public API `__all__`, hướng dẫn `_reactionPost.py` và `_unFriend.py` vào `src/fbchat_v2/_features/README.md` & `README_EN.md`.
- Làm nổi bật `_reactionPost` tại root `README.md` & `README_EN.md`.
- Quét sạch mojibake và xác minh pass 100% `ruff check src tests` và `black --check src tests`. Đã commit và push `origin/pypi` (`bb5a956`).

## 2026-09-07 — Phát hành PyPI v2.3.1

### Mục tiêu
- Port module _reactionPost.py và cập nhật __init__.py sang checkout đóng gói fbchat-v2-pypi, bump version lên v2.3.1, push nhánh pypi và publish lên PyPI.

### Đã thực hiện
- Sao chép _reactionPost.py sang src/fbchat_v2/_features/_facebook/_reactionPost.py, chuẩn hóa namespace imports sang fbchat_v2._core._utils.
- Cập nhật export _reactionPost, _archivePost, _deletePost trong src/fbchat_v2/_features/_facebook/__init__.py.
- Bump version lên 2.3.1 trong pyproject.toml, src/fbchat_v2/_core/__init__.py.
- Decouple BRIDGE_RELEASE_VERSION trong _listening_e2ee.py để phiên bản bridge (2.3.0) có thể hoạt động độc lập với patch version của Python package mà không bị fail runtime check.
- Cập nhật CHANGELOG.md và test assertions trong tests/test_packaging_regressions.py.
- Xác minh: 5/5 pytest pass, Ruff pass, Mypy pass (44 source files), Twine strict pass.
- Commit feat(facebook): add reactionPost feature and bump to v2.3.1 và push lên origin/pypi.
- Build và upload hai distribution fbchat_v2-2.3.1-py3-none-any.whl và fbchat_v2-2.3.1.tar.gz lên PyPI qua Twine với API token trong keyring.
- Xác nhận release live tại https://pypi.org/project/fbchat-v2/2.3.1/.

## 2026-08-29 — Hoàn tất phát hành PyPI v2.3.0

### Mục tiêu
- Phát hành hai distribution đã xác minh của `fbchat-v2==2.3.0` lên PyPI và kiểm tra cài đặt trực tiếp từ registry.

### Đã thực hiện
- Nạp API token qua Windows keyring, không đưa credential vào source, command line hoặc log.
- Build lại wheel và sdist bằng Hatchling 1.27.0 để giữ metadata 2.4 cho sdist; wheel cuối được dựng từ sdist và khớp artifact đã attest.
- Upload wheel và sdist bằng Twine 7.0.0 lên `https://upload.pypi.org/legacy/`.
- Xác minh release công khai tại `https://pypi.org/project/fbchat-v2/2.3.0/` và clean-install trực tiếp từ PyPI.

### Quyết định kỹ thuật
- Không dùng artifact build cô lập đầu tiên vì dependency drift sinh metadata 2.5 mà Twine 6.2.0 cũ không đọc được; dùng toolchain release có phiên bản rõ ràng và Twine 7.0.0 để kiểm tra artifact cuối.
- Không upload các artifact 2.1.6 còn sót trong `dist/`; chỉ upload đúng hai file trong `.artifacts/publish-final`.
- Giữ token trong keyring; không tạo `.pypirc` chứa secret trong repository.

### Kiểm tra
- Ruff, Black, mypy 43 source file và 5/5 regression test package đều đạt.
- Twine strict đạt cho cả hai artifact; audit không phát hiện config, token, cache, test hoặc binary bị nhúng.
- Wheel SHA-256: `85834073ee11be664a83f3e2db13a6d70fad47f7577605e2c6c4552dacefc1b5`.
- Sdist SHA-256: `69750e05846fcab08a590d76a21736161fb6021eb954a4e230b3bd6e80572e07`.
- PyPI JSON trả đúng hai hash; fresh install `fbchat-v2==2.3.0`, `pip check`, import và version smoke đều đạt.

### Việc còn lại
- Nên pin build backend trong quy trình release để dependency drift không tiếp tục đổi metadata hoặc tính tái lập của artifact.

## 2026-08-29 — Đồng bộ refactor v2.3.0 và phát hành PyPI

### Mục tiêu
- Đồng bộ runtime refactor từ `fbchat-v2/main` sang checkout đóng gói `fbchat-v2-pypi`, push nhánh `pypi` và phát hành distribution `fbchat-v2==2.3.0`.

### Đã thực hiện
- Port 47 file tracked từ source commit `5f36a2c4f39e23c9bac6bbee9587bd225e7d17d5` vào `src/fbchat_v2`, gồm 42 file cập nhật và 5 module mới.
- Giữ public namespace `fbchat_v2.*` của các bản PyPI trước; cập nhật metadata, README VI/EN, CHANGELOG, hướng dẫn packaging và license classifier sang Apache-2.0.
- Sửa blocking listener gọi nhầm coroutine bằng `func_blocking()` dùng HTTP client sync; thêm regression test.
- Anchor allowlist sdist để không kéo README/LICENSE từ `.venv*`, cache, test hoặc artifact cũ vào package.
- Commit release `d0ec36ad9e3e9589e46e9e6c42caa6840e1f1a23` (`feat(pypi): publish refactored v2.3.0 package`) đã push fast-forward lên `origin/pypi`.
- Xác minh đủ năm bridge asset của GitHub Release `v2.3.0`, bind SHA-256 vào package, sửa downloader dùng canonical repository `m008v/fbchat-v2` và nhận diện đúng layout `src/fbchat_v2`.
- Commit corrective `bb5c814aab0e533955b17cda1444444e7afd4a86` (`fix(e2ee): bind canonical v2.3.0 bridge release`) chứa runtime fix, test và tài liệu liên quan.

### Quyết định kỹ thuật
- Không merge hai branch vì `pypi` và `main` không có common ancestor; dùng corrective snapshot commit trên lịch sử riêng của `pypi`.
- Không copy `src/config.json`, `.venv*`, `dist/`, cache, source test script hoặc Go submodule.
- Không tự tạo, di chuyển hoặc force-update tag. Tag/Release công khai `v2.3.0` xuất hiện trong lúc làm và trỏ đúng source `5f36a2c`; package `pypi` chỉ dùng các asset đã attest, không rerun job PyPI của main vì artifact đó làm vỡ namespace `fbchat_v2`.
- Checkout đóng gói không có Go source nên dùng cache được xác minh; checkout canonical có `bridge-e2ee/` vẫn giữ stale-build guard. `FBCHAT_E2EE_BIN` tiếp tục là override thủ công và fail-closed.

### Kiểm tra
- Fresh CPython 3.11: compileall, Ruff, Black và mypy 43 source file đều đạt; 144/144 runtime test source đã namespace-hoá và 5/5 regression test package đạt. Validation copy thay fixed sleep 100 ms bằng polling tối đa 1 giây cho một test startup subprocess Windows; production code không đổi vì file thật xuất hiện muộn với đúng request.
- Tải live Windows bridge qua chính downloader, xác minh SHA-256 `8dcd8ae81c4f74de805b11070b372de9efe99205b29f48fbd6e2eef89e6520dc`, rồi RPC `hello` trả protocol `1`, bridge `2.3.0` và đủ năm capability.
- Wheel/sdist final build sạch, Twine strict, member/metadata audit, không nhúng binary, namespace smoke, `pip check` và fresh-install riêng từng artifact đều đạt; wheel smoke thêm trên Python 3.10 và 3.13.
- Final wheel `85834073ee11be664a83f3e2db13a6d70fad47f7577605e2c6c4552dacefc1b5`; sdist `8f77cb23a7b800087315f49c1f5a224a6219e7c280c77527a68b8d5c98948bad`. Wheel dựng lại từ sdist có cùng SHA-256 với final wheel.

### Việc còn lại
- Upload PyPI đang chờ credential: Twine chạy non-interactive với username `__token__` đã dừng trước upload bằng lỗi `Credential not found for API token`; máy không có `.pypirc`, biến môi trường token hoặc GitHub CLI để dùng secret.
- PyPI `2.3.0` vẫn chưa tồn tại sau lần thử an toàn. Không rerun GitHub job từ tag main: job OIDC đang `invalid-publisher` và artifact của nó dùng namespace top-level sai contract. Khi credential được nạp, upload đúng hai artifact trong `artifacts-bound-final3`, rồi xác minh PyPI JSON và clean-install trực tiếp từ PyPI.
