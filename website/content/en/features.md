# Profiles, posts and Marketplace

Use the modules in `fbchat_v2._features._facebook` with a [`data_fb` session](#session). Import each module by name so that calls to different functions named `func` stay easy to tell apart.

## Find people and read notifications {#features-lookup}

The two requests share an [HTTP client](#httpx) and return matching profiles and up to three notifications. If you already have an active `AccountTransport`, omit the `async with httpx.AsyncClient(...)` block and both `client=` arguments because the session already owns its client.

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

| Call inside a coroutine | Reading the result |
| --- | --- |
| `await _search.func(data_fb, keyword)` | `searchResultsDict` holds up to five profiles with distinct IDs. Each entry has `id`, `name` and `url`. `searchResults` is a formatted string. |
| `await _get_user_info.func(data_fb, user_id)` | Check `error` first. On success, read `idUser`, `nameUser` and `urlProfile` directly from the dictionary. Some fields can be `None`. |
| `await _notification.func(data_fb)` | The function requests 15 notifications. `NotificationResults` is a list of numbered strings and may be empty. |

Check the profile ID and URL before taking action. Two people can have the same display name.

## Update a profile or friendship {#features-profile}

Use `await` for each call below. When a dictionary comes back, check for `success == 1` before reporting completion. If the connection drops mid-request, inspect the current state on Facebook before retrying.

| Module and function | Effect |
| --- | --- |
| `_changeBio.func(data_fb, bio, uploadPost=False)` | Update the bio. Set `uploadPost=True` only to request a feed story about the change. |
| `_professional.func(data_fb, statusBusiness=True)` | Turn on professional mode. Pass `False` to turn it off. |
| `_registerOnProfile.func(data_fb, name, username)` | Create an additional profile if the account is eligible. |
| `_blocking.func(data_fb, user_id, "block")` | Block the user. Pass `"unblock"` to reverse the block. |
| `_unFriend.func(data_fb, friendID=user_id)` | End the friendship with the specified account. |

## Posts and reactions {#features-posts}

> [!WARNING]
> `_createPost.func(data_fb, text)` requests a **public** post with `base_state=EVERYONE`. There is no audience selector. Passing an `attachmentID` other than `None` raises `NotImplementedError` before submission.

On success, open `urlPost` to verify the post and its audience. Use the post ID for the actions below. Messenger message IDs use a [separate API](#api-reference-reaction-edit-unsend).

- `_reactionPost.func(data_fb, post_id, typeReactions="LOVE")` supports `LIKE`, `LOVE`, `CARE`, `HAHA`, `WOW`, `SAD` and `ANGRY`. Pass `"UNDO"` to remove a reaction.
- `_archivePost.func(data_fb, post_id)` moves the post to the archive. `_deletePost.func(data_fb, post_id)` moves it to the trash. Choose one of these actions.
- Both functions default to `typePost="my_post"`. Setting `"others"` changes the ID encoding. Account permissions still apply.

## Read and publish Marketplace listings {#features-marketplace}

To look up a product by ID, read `productPrice` from `data`. Keep the amount and currency together when displaying a price.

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

`await _marketplace.createItem(...)` publishes a listing immediately. Confirm that you can share the location, photos and price before calling it. This version spells the description parameter `decriptionItem`.

| Parameters after `data_fb` | What to supply |
| --- | --- |
| `nameItem`, `brandItem`, `decriptionItem` | A nonblank title, brand and description. The function sets the condition to `new`. |
| `priceItem`, `currencyItem`, `hashtagList` | A nonnegative price, currency code and list of tags. |
| `typeItem`, `photoIDList` | A case-sensitive category such as `Furniture` and at least one photo ID. |
| `locationSeller` | A dictionary with `latitude` from -90 to 90 and `longitude` from -180 to 180. |

Use keyword arguments. On success, `data` contains the listing story’s `id` and `url`. [See all categories and the full signature]({{source}}/src/_features/_facebook/_marketplace.py).
