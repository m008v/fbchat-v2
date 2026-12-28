# Xây dựng *bot Messenger* bằng **Python**.

Dùng `fbchat-v2` để nhận sự kiện, trả lời tin nhắn và quản lý nhóm từ tài khoản cá nhân. Bắt đầu với một bot chỉ trả lời `/ping` trong cuộc trò chuyện bạn chọn.

> [!TIP]
> **Chọn đúng kênh.** Cuộc trò chuyện mã hóa đầu cuối cần [Go bridge](#e2ee-setup) cùng phiên bản với gói `fbchat-v2`. Nếu chỉ gọi HTTP hoặc nghe [MQTT thường](#mqtt), bạn có thể dùng gói cơ bản.

> [!WARNING]
> **Đây là API không chính thức.** Meta có thể thay đổi giao thức hoặc yêu cầu xác minh tài khoản. Chỉ dùng phiên của bạn và thử trong nhóm có sự đồng ý của các thành viên. [Bảo vệ tài khoản và phiên](#security).

## Bạn muốn làm gì? {#overview-why-choose-fbchat-v2}

- [Chạy bot đầu tiên](#first-bot) Cài CLI, đăng nhập và kiểm tra phản hồi `pong`.
- [Gửi tin bằng Python](#send) Chọn người nhận, gửi tệp và kiểm tra kết quả.
- [Nhận tin E2EE](#e2ee-listener) Chờ bridge sẵn sàng và xử lý xác nhận gửi.
- [Viết lệnh cho bot](#bot) Tách lệnh, giới hạn người gửi và tái sử dụng middleware.
- [Quản lý nhóm](#threads) Tra thông tin, đổi biệt danh và kiểm tra quyền quản trị.
- [Triển khai dịch vụ](#deploy) Chạy Docker, quản lý nhiều tài khoản và theo dõi trạng thái.

## Ba tầng bên trong thư viện {#overview-three-layer-architecture}

Ứng dụng nên bắt đầu với các tên công khai trong `fbchat_v2`. Khi cần đọc mã nguồn, hãy tìm theo trách nhiệm của từng tầng.

- **Nền tảng** Xử lý phiên, cookie, kết nối HTTP và giới hạn tốc độ.
- **Nghiệp vụ** Thao tác trên hồ sơ Facebook, nhóm và hội thoại.
- **Tin nhắn** Điều phối gửi nhận, listener, Go bridge và các lệnh của bot.
