# `_features._facebook` — Tính năng tài khoản cá nhân Facebook

> Thao tác với bài viết, trang cá nhân, bạn bè và Marketplace bằng `dataFB` và transport `httpx` async.

[![English](https://img.shields.io/badge/English-0b8ecf?style=flat-square)](README_EN.md)
[![DOCS](https://img.shields.io/badge/DOCS-2563eb?style=flat-square)](https://github.com/m008v/fbchat-v2/blob/main/docs/getting-started/quickstart.md)

---

## 📋 Danh sách tính năng

| Module | Chức năng | GraphQL Mutation / Endpoint |
|---|---|---|
| `_reactionPost.py` | Thả hoặc gỡ cảm xúc trên bài viết | `CometUFIFeedbackReactMutation` |
| `_createPost.py` | Yêu cầu đăng bài công khai trên dòng thời gian | `ComposerStoryCreateMutation` |
| `_archivePost.py` | Lưu trữ bài viết cá nhân | `useCometArchivePostMutation` |
| `_deletePost.py` | Xóa bài viết (chuyển vào thùng rác) | `useCometTrashPostMutation` |
| `_changeBio.py` | Cập nhật tiểu sử (bio) trang cá nhân | `ProfileCometSetBioMutation` |
| `_get_user_info.py` | Lấy thông tin chi tiết của người dùng | Profile Comet query |
| `_unFriend.py` | Hủy kết bạn theo Facebook ID | `FriendingCometUnfriendMutation` |
| `_blocking.py` | Chặn (block) hoặc bỏ chặn (unblock) | `ProfileCometActionBlockUserMutation` / `BlockingSettingsBlockMutation` |
| `_search.py` | Tìm kiếm người dùng trên Facebook | Comet Search query |
| `_notification.py` | Đọc danh sách thông báo | Comet Notifications query |
| `_marketplace.py` | Đăng bán và đọc thông tin sản phẩm Marketplace | Comet Marketplace mutations |
| `_professional.py` | Bật / tắt chế độ chuyên nghiệp (Professional Mode) | `ProfileCometProfessionalModeMutation` |
| `_registerOnProfile.py`| Đăng ký profile phụ (Additional Profile) | Comet Additional Profile mutation |

---

## 🌟 Tiêu điểm: `_reactionPost.py` (Tương tác cảm xúc)

Module [`_reactionPost.py`](_reactionPost.py) dùng để thả hoặc gỡ cảm xúc trên bài viết Facebook.

### 1. Cú pháp gọi hàm

```python
from fbchat_v2._features._facebook import _reactionPost

result = await _reactionPost.func(
    dataFB,
    postID="123456789012345",
    typeReactions="LIKE",
    client=client,
)
```

### 2. Các loại cảm xúc hỗ trợ

Tên cảm xúc không phân biệt hoa thường:

| Cảm xúc | Giá trị truyền vào | Alias hỗ trợ |
|---|---|---|
| 👍 Thích | `"LIKE"` | `"like"`, `"Like"` |
| ❤️ Yêu thích | `"LOVE"` | `"love"`, `"Love"` |
| 🥰 Thương thương | `"CARE"` | `"SUPPORT"`, `"care"`, `"support"` |
| 😆 Haha | `"HAHA"` | `"haha"`, `"Haha"` |
| 😮 Wow | `"WOW"` | `"wow"`, `"Wow"` |
| 😢 Buồn | `"SAD"` | `"SORRY"`, `"sad"`, `"sorry"` |
| 😡 Phẫn nộ | `"ANGRY"` | `"ANGER"`, `"angry"`, `"anger"` |
| 🔄 **Gỡ cảm xúc** | `"UNDO"` | `"UNREACT"`, `"NONE"` |

### 3. Cơ chế xử lý & Ưu điểm

- ID bài viết được mã hóa Base64 theo định dạng `feedback:<postID>`. Nếu đã là token Base64 feedback hợp lệ, hàm giữ nguyên để tránh mã hóa lặp.
- Attribution dùng timestamp hiện tại theo mili giây, actor ID của tài khoản và referrer `/{actor_id}`. Các giá trị này không bảo đảm tài khoản tránh bị gắn cờ bot hoặc checkpoint.
- Lỗi HTTP, dữ liệu không hợp lệ và phản hồi GraphQL lỗi được trả dưới dạng dict `{"error": 1, "messages": ...}`. Bên gọi vẫn cần kiểm tra kết quả trước khi tiếp tục.

### 4. Code ví dụ thực tế

```python
import asyncio
from fbchat_v2._core._session import dataGetHome
from fbchat_v2._features._facebook import _reactionPost


async def main():
    cookies = "PASTE_YOUR_FACEBOOK_COOKIE_HERE"
    dataFB = await dataGetHome(cookies)

    post_id = "1000123456789_9876543210"

    # Thả tim bài viết
    res_love = await _reactionPost.func(dataFB, postID=post_id, typeReactions="LOVE")
    print(res_love)
    # {'success': 1, 'messages': 'Thả reaction thành công!'}

    # Thả Haha
    res_haha = await _reactionPost.func(dataFB, postID=post_id, typeReactions="haha")
    print(res_haha)

    # Gỡ cảm xúc đã thả
    res_undo = await _reactionPost.func(dataFB, postID=post_id, typeReactions="UNREACT")
    print(res_undo)
    # {'success': 1, 'messages': 'Gỡ reaction thành công!'}


if __name__ == "__main__":
    asyncio.run(main())
```

---

## 📖 Hướng dẫn nhanh các module khác

### Đăng, Lưu trữ & Xóa bài viết

> **Chỉ dùng `_createPost.func` với nội dung có thể công khai.** Hàm chưa cho
> chọn đối tượng khác. Hãy kiểm tra trên Facebook xem ai thực sự xem được bài.

```python
from fbchat_v2._features._facebook import _createPost, _archivePost, _deletePost

# Yêu cầu đăng công khai (base_state=EVERYONE).
post = await _createPost.func(dataFB, "Chào ngày mới từ fbchat-v2!")

# Lưu trữ bài viết vào kho
archived = await _archivePost.func(dataFB, postID="123456789", typePost="my_post")

# Xóa bài viết (chuyển vào thùng rác)
deleted = await _deletePost.func(dataFB, postID="123456789", typePost="my_post")
```

### Quản lý bạn bè & Tương tác

```python
from fbchat_v2._features._facebook import _unFriend, _blocking, _get_user_info, _search

# Hủy kết bạn
unfriended = await _unFriend.func(dataFB, friendID="100012345678")

# Chặn hoặc bỏ chặn người dùng
blocked = await _blocking.func(dataFB, idUser="100012345678", choiceInteract="block")
unblocked = await _blocking.func(
    dataFB, idUser="100012345678", choiceInteract="unblock"
)

# Lấy thông tin profile
user_info = await _get_user_info.func(dataFB, userID="100012345678")

# Tìm kiếm người dùng
search_res = await _search.func(dataFB, keywordSearch="Nguyễn Văn A")
```
