# Câu hỏi thường gặp

Chọn cách tích hợp trước khi viết bot. Nếu đã có thông báo lỗi cụ thể, chuyển thẳng tới [khắc phục lỗi](#errors).

## Dùng fbchat-v2 có cần tạo ứng dụng Facebook không? {#faq-account}

Luồng [bot đầu tiên](#first-bot) dùng phiên của tài khoản cá nhân. Không cần tạo ứng dụng Facebook cho luồng đó. Đây là API không chính thức, có thể thay đổi khi Meta cập nhật dịch vụ. Hãy kiểm tra điều khoản áp dụng và chỉ thử với người đã đồng ý.

## Nên dùng MQTT, E2EE hay MessengerBot? {#faq-channel}

- Dùng [MQTT](#mqtt) để nhận tin thường khi cần tự xử lý hàng đợi và kết nối.
- Dùng [listener E2EE](#e2ee-listener) khi cần sự kiện gốc và quyền điều khiển bridge.
- Dùng [MessengerBot](#bot) khi cần chia lệnh, quản lý quyền và xử lý nhiều loại sự kiện qua router. Framework này chạy qua Go bridge.

## Máy chạy bot có phải cài Go không? {#faq-go}

Có thể dùng [binary đã biên dịch](#e2ee-setup-method-1-auto-install-cli-or-pre-built-binaries) cho nền tảng được hỗ trợ mà không cài Go. Chỉ cần Go khi tự biên dịch. Các thao tác HTTP và MQTT thường dùng trực tiếp thư viện Python.

## Dùng ID nào để trả lời đúng nhóm? {#faq-ids}

Tin MQTT dùng `replyToID` làm đích và `userID` làm người gửi. Tin E2EE dùng `data.chatJid` làm đích và `data.senderJid` làm người gửi. Muốn trích dẫn tin gốc, dùng thêm ID tin nhắn theo [kênh thường](#send-reply) hoặc [kênh E2EE](#e2ee-listener-sending-replying-e2ee-messages).

## Có thể chỉ gửi tin mà không viết listener không? {#faq-send}

Có. Dùng [SendAPI](#send) cho tin thường hoặc [E2EESendAPI](#e2ee-listener-delivery-status) cho tin mã hóa. Nếu đã có listener E2EE hoạt động, truyền `listener=` để dùng lại kết nối. Đóng sender độc lập sau khi gửi.

## Có thể dùng cùng một phiên cho nhiều worker không? {#faq-workers}

Với [BotManager](#deploy-workers), dùng shard để chia tài khoản và Redis để phối hợp quyền xử lý. Mỗi tài khoản cần một worker đang giữ quyền tại một thời điểm. Tệp phiên mã hóa phù hợp với một tiến trình. Kho phiên Redis tự nó không điều phối listener.

## Có thể kiểm thử khi chưa đăng nhập không? {#faq-offline}

Có thể [kiểm tra import](#install-check-import-capability), tạo bot mẫu, chạy [bộ test](#quality) và thử bắt tay RPC với bridge cục bộ. Để xác nhận Meta chấp nhận phiên và bot nhận tin thật, cần đăng nhập và thử trong hội thoại được cho phép.
