# Khắc phục lỗi

Chọn triệu chứng gần nhất. Với bot tạo bằng CLI, chạy [fbchat doctor](#cli-doctor) ở thư mục chứa `bot.py` trước. Khi chia sẻ kết quả, che đường dẫn riêng, ID và dữ liệu xác thực.

## Không tìm thấy lệnh fbchat hoặc module fbchat_v2 {#errors-install}

Chạy `python -m fbchat_v2.cli --version`. Nếu thấy `fbchat {{version}}`, kiểm tra lại `PATH` và kích hoạt môi trường chứa CLI. Nếu import cũng lỗi, dùng `python -m pip show fbchat-v2` rồi [cài lại trong cùng interpreter](#install-pypi). Đổi tên tệp cục bộ nếu nó trùng với tên module.

## Thiếu khóa hoặc không giải mã được phiên {#errors-key}

1. Kiểm tra thư mục làm việc, người dùng hệ điều hành và đường dẫn tuyệt đối của `FB_SESSION_FILE`. Trong Docker, kiểm tra cả volume phiên và volume khóa.
2. Khôi phục khóa gốc từ nơi đã lưu. Nếu từng dùng `FB_SESSION_KEY`, cấp lại đúng giá trị cho tiến trình hiện tại. Khóa mới không mở được tệp cũ.
3. Nếu không thể khôi phục, giữ riêng bản cũ. Trỏ `FB_SESSION_FILE` sang đường dẫn mới, cấp khóa hợp lệ hoặc để CLI quản lý, rồi [đăng nhập lại](#session-login). Thu hồi phiên cũ nếu nghi ngờ bị lộ.

## dataGetHome trả None, báo ValueError hoặc auth_required {#errors-session}

Kiểm tra đúng nguồn phiên. `fbchat login` ghi tệp mã hóa, còn `EnvSessionStorage` đọc biến môi trường. Với `ValueError`, kiểm tra [định dạng cookie](#session-from-cookies-to-datafb) và tài khoản đang dùng mà không in giá trị. Khi mạng bình thường mà Facebook yêu cầu đăng nhập lại, dừng listener, xác minh tài khoản qua giao diện chính thức rồi mở transport mới. Nếu chỉ thiếu trường khi phân tích dữ liệu, ghi tên trường và phiên bản thư viện để [báo lỗi](#community-report).

## Bridge không chạy, sai SHA-256 hoặc sai phiên bản {#errors-bridge}

So sánh `fbchat --version` với tag của bridge và kiểm tra kiến trúc máy. Xem `FBCHAT_E2EE_BIN` và `FBCHAT_E2EE_SHA256` có còn trỏ tới bản trước không. Khi dùng bản phát hành, bỏ cấu hình tùy chỉnh đã lỗi thời rồi chạy `fbchat bridge install`. Khi tự build, [chạy kiểm tra RPC](#e2ee-setup-method-2-compile-from-source). Dừng nếu checksum vẫn sai.

## Doctor báo OK nhưng gửi /ping không thấy pong {#errors-ping}

1. Chạy `python bot.py` và chờ dòng `E2EE sẵn sàng.`. Nếu thấy thông báo cần đặt `FB_CHAT_JID`, đặt biến rồi khởi động lại.
2. Gửi đúng `/ping` từ **tài khoản khác** trong đoạn chat đã chọn. [So sánh chatJid](#first-bot-chat) với cấu hình, tránh dùng `senderJid` hoặc ID nhóm MQTT.
3. Kiểm tra bot có nhận `e2eeMessage` kèm ID tin và người gửi không. Nếu dùng router, kiểm tra cả `allowed_senders` và điều kiện định tuyến.
4. Nếu bot đã gửi nhưng chưa được xác nhận, [kiểm tra hội thoại](#errors-unknown) trước khi thử tiếp.

## Có messageId nhưng deliveryStatus là unknown {#errors-unknown}

Bridge chưa có đủ bằng chứng xác nhận gửi. Tin có thể đã đến nơi. Đánh dấu chờ đối soát, kiểm tra hội thoại và tránh tự động gửi lại. Với `E2EESendAPI`, xem thêm `uncertain` và `payload.deliveryStatus`. [Phân biệt ACK và biên nhận đọc](#e2ee-listener-delivery-status).

## MQTT mất tin hoặc liên tục reconnect {#errors-mqtt}

So sánh `droppedMessages` trước và sau một đợt tải. Số tăng cho thấy consumer xử lý chậm. Mã `100` liên quan đến hàng đợi đồng bộ phía máy chủ. Kiểm tra `connection_status` rồi [xử lý theo state](#mqtt-reconnectpolicy-connectionfailure). Với `device_state_lost` của E2EE, xem [vòng đời thiết bị](#e2ee-listener-recovery) trước khi mở listener mới.

## Timeout, lỗi TLS, SOCKS5 hoặc giới hạn gửi {#errors-network}

Kiểm tra mạng trực tiếp và cấu hình [proxy của từng kênh](#httpx-proxy). Nếu lỗi chỉ xảy ra ở MQTT, kiểm tra scheme được Paho hỗ trợ. Với `local_rate_limited` hoặc `rate_limited`, tạm dừng hàng đợi theo `retry_after`. Khi timeout sau thao tác ghi, xác minh tác dụng của thao tác trước khi thử lại.

## Webhook trả 401, 410 hoặc 503 {#errors-webhook}

- `401` thường liên quan đến chữ ký, mục đích ký, thời gian hoặc byte gốc của body. [Kiểm tra trước khi parse JSON](#webhooks-signatures).
- `410` nghĩa là token không còn dùng được. Không phát lại cùng token.
- Với `503`, đọc mã lỗi để phân biệt `not_ready` với `storage_unavailable`. Kiểm tra [readiness](#observability-probes) và [Redis](#webhooks-redis) trước khi quyết định thử lại.
