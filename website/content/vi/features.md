# Hồ sơ, bài viết và Marketplace

Dùng các module trong `fbchat_v2._features._facebook` với [phiên `data_fb`](#session). Để tránh gọi nhầm giữa các hàm cùng tên `func`, hãy import từng module và giữ tên module ở nơi gọi.

## Tìm người và đọc thông báo {#features-lookup}

Ví dụ sau dùng chung [HTTP client](#httpx) cho hai yêu cầu và trả về danh sách hồ sơ cùng tối đa ba thông báo. Nếu đã mở `AccountTransport`, bỏ khối `async with httpx.AsyncClient(...)` và cả hai tham số `client=` vì phiên đã có client riêng.

```python
import httpx
from fbchat_v2._features._facebook import _notification, _search


async def lookup(data_fb, keyword):
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        people = await _search.func(data_fb, keyword, client=client)
        if people.get("success") != 1:
            raise RuntimeError("Profile search failed")
        notices = await _notification.func(data_fb, client=client)
        if notices.get("success") != 1:
            raise RuntimeError("Could not read notifications")
    return people["searchResultsDict"], notices["NotificationResults"][:3]
```

| Lời gọi trong coroutine | Cách đọc kết quả |
| --- | --- |
| `await _search.func(data_fb, keyword)` | `searchResultsDict` chứa tối đa năm hồ sơ, mỗi ID xuất hiện một lần. Mỗi mục có `id`, `name` và `url`. `searchResults` là chuỗi định dạng sẵn. |
| `await _get_user_info.func(data_fb, user_id)` | Kiểm tra `error` trước. Khi thành công, đọc trực tiếp `idUser`, `nameUser` và `urlProfile` trong dict. Một số trường có thể là `None`. |
| `await _notification.func(data_fb)` | Hàm yêu cầu 15 thông báo. `NotificationResults` là danh sách chuỗi đã đánh số và có thể rỗng. |

Đối chiếu ID và đường dẫn hồ sơ trước khi thao tác. Hai người có thể dùng cùng tên hiển thị.

## Thay đổi hồ sơ và quan hệ bạn bè {#features-profile}

Các lời gọi dưới đây đều cần `await`. Khi nhận dict, kiểm tra `success == 1` trước khi báo hoàn tất. Nếu yêu cầu mất kết nối giữa chừng, hãy kiểm tra trạng thái trên Facebook trước khi thử lại.

| Module và hàm | Tác động |
| --- | --- |
| `_changeBio.func(data_fb, bio, uploadPost=False)` | Đổi tiểu sử. Chỉ đặt `uploadPost=True` khi muốn chia sẻ thay đổi lên bảng tin. |
| `_professional.func(data_fb, statusBusiness=True)` | Bật chế độ chuyên nghiệp. Truyền `False` để tắt. |
| `_registerOnProfile.func(data_fb, name, username)` | Tạo hồ sơ bổ sung nếu tài khoản đủ điều kiện. |
| `_blocking.func(data_fb, user_id, "block")` | Chặn người dùng. Để bỏ chặn, dùng `"unblock"`. |
| `_unFriend.func(data_fb, friendID=user_id)` | Hủy kết bạn với tài khoản có ID đã chọn. |

## Bài viết và cảm xúc {#features-posts}

> [!WARNING]
> `_createPost.func(data_fb, text)` yêu cầu đăng **công khai** với `base_state=EVERYONE`. Hàm chưa cho chọn đối tượng khác. Truyền `attachmentID` khác `None` sẽ gây `NotImplementedError` trước khi gửi.

Khi tạo bài thành công, dùng `urlPost` để kiểm tra nội dung và người có thể xem. Lấy ID bài viết cho các thao tác tiếp theo. ID tin nhắn Messenger dùng [API khác](#api-reference-reaction-edit-unsend).

- `_reactionPost.func(data_fb, post_id, typeReactions="LOVE")` hỗ trợ `LIKE`, `LOVE`, `CARE`, `HAHA`, `WOW`, `SAD` và `ANGRY`. Truyền `"UNDO"` để gỡ cảm xúc.
- `_archivePost.func(data_fb, post_id)` chuyển bài vào kho lưu trữ. `_deletePost.func(data_fb, post_id)` chuyển bài vào thùng rác. Đây là hai thao tác riêng.
- Cả hai hàm dùng `typePost="my_post"` theo mặc định. `"others"` thay đổi cách mã hóa ID. Quyền thao tác vẫn phụ thuộc tài khoản.

## Đọc thông tin và đăng bán trên Marketplace {#features-marketplace}

Để tra giá theo ID sản phẩm, lấy `productPrice` từ `data`. Đọc cả số tiền lẫn loại tiền để tránh hiển thị sai đơn vị.

```python
from fbchat_v2._features._facebook import _marketplace


async def listing_price(data_fb, product_id):
    result = await _marketplace.getInformationProductItemMarketPlace(
        data_fb, product_id
    )
    if result.get("success") != 1:
        raise RuntimeError("Listing unavailable")
    price = result["data"]["productPrice"]
    return price["price"], price["currency"]
```

`await _marketplace.createItem(...)` đăng bán ngay. Kiểm tra quyền công khai vị trí, ảnh và giá trước khi gọi. Dùng đúng tên tham số `decriptionItem` trong phiên bản này.

| Tham số sau `data_fb` | Cần chuẩn bị |
| --- | --- |
| `nameItem`, `brandItem`, `decriptionItem` | Tên không để trống, thương hiệu và mô tả. Hàm đặt tình trạng sản phẩm là `new`. |
| `priceItem`, `currencyItem`, `hashtagList` | Giá không âm, mã tiền tệ và danh sách thẻ. |
| `typeItem`, `photoIDList` | Tên danh mục đúng chữ hoa, ví dụ `Furniture`, và ít nhất một ID ảnh. |
| `locationSeller` | Dict có `latitude` từ -90 đến 90 và `longitude` từ -180 đến 180. |

Nên truyền bằng tên tham số. Khi thành công, `data` chứa `id` và `url` của bài bán hàng. [Xem danh mục và chữ ký đầy đủ]({{source}}/src/_features/_facebook/_marketplace.py).
