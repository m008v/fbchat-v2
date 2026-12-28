# Bảo vệ tài khoản và dữ liệu

Bot dùng phiên tài khoản cá nhân và có thể đọc nội dung do tài khoản đó nhận. Chỉ kết nối tài khoản bạn được phép quản lý, thống nhất phạm vi với người tham gia và giới hạn các cuộc trò chuyện mà bot xử lý.

## Tách khóa khỏi dữ liệu {#security-manage-secrets}

- Coi cookie, mật khẩu, OTP, khóa phiên, trạng thái thiết bị E2EE và token phản hồi webhook là bí mật. Cấp chúng khi chạy qua kho bí mật hoặc tệp chỉ tiến trình được phép đọc.
- Tách tệp phiên, khóa và trạng thái thiết bị theo tài khoản. Loại `.state/`, `.env`, `config.json`, bản sao cơ sở dữ liệu và log khỏi Git, image và artifact.
- Mã hóa tệp phiên chỉ bảo vệ dữ liệu trên đĩa. Nếu ai đó có cả tệp và khóa, hãy coi phiên đã lộ. Xem [cách quản lý khóa](#session-login) và [volume của Docker](#deploy-docker).

## Giới hạn quyền của từng lệnh {#security-least-privilege}

Kiểm tra cả người gửi lẫn đích đến trước khi trả lời, tải tệp hoặc đổi quyền nhóm. Dùng [allowed_senders và điều kiện when](#bot-commands) để giới hạn lệnh. `WebhookAdapter` đăng ký callback `on_message` riêng, chạy trước router. Điều kiện của router và thao tác `return` trong callback khác không chặn việc chuyển tin.

Bridge giải mã tin trên máy chạy bot. Khi chuyển nội dung sang webhook, dữ liệu đi ra ngoài cuộc trò chuyện E2EE. Adapter mặc định có thể chuyển mọi tin văn bản đủ điều kiện và không gửi ID người gửi hoặc hội thoại cho máy nhận. Nếu chỉ được chuyển một số hội thoại, hãy lọc ngay trong handler của ứng dụng trước khi gửi thay vì gắn adapter trực tiếp. [Xác minh chữ ký](#webhooks-signatures) trước khi xử lý và giới hạn thời gian lưu.

## Ghi log đủ để điều tra {#security-safe-logging}

Ghi tên thao tác, loại ngoại lệ, mã lỗi đã xác định và thời gian chờ. Dùng bí danh dịch vụ cho [metrics](#observability-metrics). Không ghi nội dung tin, ID cá nhân, header, URL chứa thông tin đăng nhập hoặc toàn bộ exception từ HTTP.

```python
import logging

from fbchat_v2 import TransportError


def report_failure(error: TransportError) -> None:
    logging.warning(
        "send failed reason=%s retry_after=%s", error.reason, error.retry_after
    )
```

Kể cả khi `dataFB` chỉ dùng để gỡ lỗi, không in nó. Trước khi gửi báo cáo, kiểm tra cả ảnh chụp màn hình, tệp đính kèm và lịch sử terminal.

## Xác minh kết nối và bản tải xuống {#security-tls-verification}

- Giữ xác minh TLS. Kiểm tra giờ hệ thống, CA và cấu hình proxy khi bắt tay thất bại.
- Dùng HTTPS cho webhook công khai. Chỉ cho phép các dịch vụ cần thiết truy cập endpoint quản trị, metrics và Redis.
- Cài bridge đúng bản từ [GitHub Releases]({{repo}}/releases/tag/v{{version}}). Khi dùng tệp riêng, đối chiếu SHA-256 với nguồn tin cậy độc lập trước khi chạy.

## Tránh gửi trùng và gửi quá nhanh {#security-rate-limiting}

Bật [giới hạn theo tài khoản và hội thoại](#httpx-limits), chặn vòng lặp bot trả lời chính nó và tôn trọng `retry_after`. Khi `deliveryStatus` là `unknown`, kiểm tra kết quả trước khi gửi lại. Dừng tác vụ nếu Facebook yêu cầu đăng nhập lại.

## Khi nghi ngờ lộ phiên {#security-incident}

1. Dừng bot liên quan và hạn chế quyền đọc log, artifact hoặc bản sao có dữ liệu.
2. Thu hồi phiên bị lộ bằng cài đặt tài khoản chính thức. Thay những khóa đã lộ, kể cả khóa webhook nếu liên quan.
3. Đăng nhập lại vào kho sạch, kiểm tra bằng `fbchat doctor` rồi thử trong một cuộc trò chuyện giới hạn.
4. Báo riêng cho người duy trì nếu cần hỗ trợ. Chỉ gửi thông tin đã loại bỏ dữ liệu nhạy cảm.
