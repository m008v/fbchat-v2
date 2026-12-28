# Hội thoại và quản trị nhóm

Dùng `threadID` để chọn cuộc trò chuyện và `idUser` để chọn thành viên. Các module trong `fbchat_v2._features._thread` dùng [phiên đăng nhập](#session) của tài khoản thực hiện thao tác.

## Tìm nhóm trong hộp thư {#threads-inbox}

`await _all_thread_data.func(data_fb)` yêu cầu tối đa 50 hội thoại từ trang đầu của `INBOX`. Hàm chỉ giữ các mục có `thread_fbid` hợp lệ trong danh sách ID. Nếu không thấy nhóm ở trang này, hãy đối chiếu ID với một [sự kiện tin nhắn](#mqtt) gần đây.

```python
from fbchat_v2._features._thread import _all_thread_data


async def inbox_groups(data_fb):
    batch = await _all_thread_data.func(data_fb)
    groups = batch["dataAllThread"]
    return list(zip(groups["threadIDList"], groups["threadNameList"]))
```

Mỗi cặp gồm ID dạng chuỗi và tên có thể là `None`. `countThread` đếm số mục trong `dataAllThread`. Hai trường `last_seq_id` và `dataGet` nằm ở cấp ngoài cùng của `batch`. Không ghi `dataGet` vào log vì chuỗi JSON này chứa dữ liệu của nhiều cuộc trò chuyện.

## Đọc thành viên và quản trị viên {#threads-members}

Gọi `await _all_thread_data.features(batch["dataGet"], thread_id, command)` nhiều lần để tra cùng một nhóm mà không tải lại hộp thư. Tên lệnh phân biệt chữ hoa và chữ thường. Giữ nguyên cách viết `threadInfomation` của phiên bản này.

| `command` | Giá trị trả về khi tìm thấy nhóm |
| --- | --- |
| `threadInfomation` | Dict có `nameThread`, `memberCount`, `adminThreadCount`, `messageCount` và thông tin tham gia nhóm. |
| `getAdmin` | Dict có `adminThreadList` chứa các ID dạng chuỗi. |
| `exportMemberListToJson` | Danh sách chuỗi JSON. Mỗi chuỗi chứa một đối tượng có khóa là ID thành viên. |

Nếu không tìm thấy nhóm hoặc dữ liệu lỗi, `features` có thể trả về chuỗi. Lệnh lạ có thể trả về dict chứa `error`. Kiểm tra cấu trúc trước khi duyệt kết quả.

```python
import json
from fbchat_v2._features._thread import _all_thread_data


async def member_names(data_fb, thread_id):
    batch = await _all_thread_data.func(data_fb)
    rows = await _all_thread_data.features(
        batch["dataGet"], thread_id, "exportMemberListToJson"
    )
    if not isinstance(rows, list):
        raise LookupError("Could not read group members")
    return {
        member_id: member.get("nameFB")
        for row in rows
        for member_id, member in json.loads(row).items()
    }
```

## Đổi tên, biệt danh và emoji {#threads-customize}

Mỗi thao tác sau trả về dict có `status` và `message`. Chỉ báo thành công khi `status == "success"`. Với lệnh từ bot, kiểm tra nhóm đích và quyền của người gửi lệnh trước khi gọi hàm.

| Lời gọi | Phạm vi thay đổi |
| --- | --- |
| `await _changeNameThread.func(data_fb, thread_id, name)` | Tên chung của nhóm. |
| `await _changeEmoji.func(data_fb, thread_id, emoji)` | Emoji mặc định của cuộc trò chuyện. |
| `await _changeNickname.func(data_fb, thread_id, user_id, nickname)` | Biệt danh của một thành viên trong nhóm này. |

```python
from fbchat_v2._features._thread import _changeNickname


async def rename_member(data_fb, thread_id, user_id, nickname):
    if not nickname.strip():
        raise ValueError("A nickname is required")
    result = await _changeNickname.func(
        data_fb, thread_id, user_id, nickname.strip()
    )
    if result.get("status") != "success":
        raise RuntimeError("Nickname change rejected")
    return result["message"]
```

## Cấp và thu hồi quyền quản trị {#threads-admin}

> [!WARNING]
> `await _addAdmin.func(data_fb, thread_id, user_id, statusChoice=True)` cấp quyền quản trị theo mặc định. Để thu hồi, truyền giá trị boolean `False`. Chuỗi `"false"` có giá trị đúng trong Python và sẽ yêu cầu cấp quyền.

Cho phép một người dùng lệnh của bot không tự cấp quyền quản trị trên Messenger cho tài khoản chạy bot. Xác nhận cả hai ID trước khi đổi quyền, kiểm tra `status` rồi tải lại dữ liệu để đối chiếu `getAdmin`. [Ví dụ quản lý nhóm](#examples-group) minh họa cách giới hạn lệnh theo nhóm và người gửi.
