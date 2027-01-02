"""
Đường dẫn file:
  src/_core/_facebookLogin.py

Mục đích:
  - Xử lý logic đăng nhập Facebook bằng credential (username/password hoặc cookie).

Cách hoạt động:
  - Nạp dependency/guard cần thiết, thực hiện các async HTTP requests tới API nội bộ hoặc GraphQL của Facebook.
  - Các thao tác request đều phải thông qua httpx.AsyncClient và module _core._utils để bảo đảm an toàn kết nối.
  - Payload gửi đi/nhận về được xử lý JSON cẩn thận, bắt lỗi try-except đầy đủ để tránh crash hệ thống.

File liên quan:
  - src/main.py và các entrypoint khác.
  - Phụ thuộc vào _core._session, _core._utils để khởi tạo và thao tác HTTP.

Author: @m008v (MinhHuyDev)
"""

import os
import json
import pyotp
import string
import random
import re
from collections.abc import Callable

import httpx

from _core._http import post_async, post_blocking

FB_AUTH_URL = "https://b-graph.facebook.com/auth/login"
REQUEST_TIMEOUT = 20
DIRECT_OTP_RE = re.compile(r"^\d{6,8}$")
TWO_FACTOR_SUBCODES = {1348162, 1348023}
DEFAULT_FB4A_API_KEY = "882a8490361da98702bf97a021ddc14d"
DEFAULT_FB4A_APP_ACCESS_TOKEN = "350685531728|62f8ce9f74b12f84c123cc23437a4a32"
LEGACY_FB4A_USER_AGENT = (
    "Dalvik/2.1.0 (Linux; U; Android 7.1.2; SM-G988N Build/NRD90M) "
    "[FBAN/FB4A;FBAV/340.0.0.27.113;FBPN/com.facebook.katana;FBLC/vi_VN;"
    "FBBV/324485361;FBCR/Viettel Mobile;FBMF/samsung;FBBD/samsung;"
    "FBDV/SM-G988N;FBSV/7.1.2;FBCA/x86:armeabi-v7a;"
    "FBDM/{density=1.0,width=540,height=960};FB_FW/1;FBRV/0;]"
)
_DOTENV_LOADED = False

"""
Written by Nguyen Minh Huy (RainTee)
Facebook Login V2 - Fixed
Datetime: 28/12/2022
Last Update: 10/06/2026
"""


def jsonResults(dataJson, statusLogin, listExportCookies=None):  # Gói kết quả xác thực.
    payload = dataJson if isinstance(dataJson, dict) else {}
    cookies = listExportCookies or []

    if statusLogin == 1:
        return {
            "success": {
                "setCookies": "".join(cookies),
                "accessTokenFB": payload.get("access_token", ""),
                "cookiesKey-ValueList": payload.get("session_cookies", []),
            }
        }

    error_data = payload.get("error") or {}
    return {
        "error": {
            "title": error_data.get("error_user_title") or "Login failed",
            "description": error_data.get("error_user_msg") or "Unknown error",
            "error_subcode": error_data.get("error_subcode"),
            "error_code": error_data.get("code"),
            "fbtrace_id": error_data.get("fbtrace_id"),
        }
    }


def randStr(length):  # Tạo chuỗi ngẫu nhiên gồm chữ thường và số.
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def _load_dotenv_file_once():  # Đọc .env một lần, giữ các biến đã đặt.
    """Load `.env` nhẹ nhàng, không cần thêm dependency python-dotenv."""
    global _DOTENV_LOADED
    if _DOTENV_LOADED:
        return
    _DOTENV_LOADED = True

    env_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", ".env")
    )
    if not os.path.isfile(env_path):
        return

    try:
        with open(env_path, encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        return


def _get_config_value(*names, default=""):  # Lấy biến môi trường đầu tiên có giá trị.
    _load_dotenv_file_once()
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _build_cookie_export(session_cookies):  # Kiểm tra và định dạng cookie để xuất.
    if not isinstance(session_cookies, list):
        return []
    values = {}
    for cookie in session_cookies:
        if not isinstance(cookie, dict):
            return []
        name = cookie.get("name")
        value = cookie.get("value")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[!#$%&'*+.^_`|~A-Za-z0-9-]+", name)
            or name in values
            or not isinstance(value, str)
            or not re.fullmatch(r"[!-~]+", value)
            or ";" in value
        ):
            return []
        values[name] = value
    if not values.get("c_user", "").isdecimal() or not values.get("xs"):
        return []
    return [f"{name}={value}; " for name, value in values.items()]


def _extract_error_payload(
    payload, fallback_message, *, status_code=None
):  # Lọc mã lỗi và dữ liệu xác thực hai bước.
    if not isinstance(payload, dict):
        payload = {}
    # Không ghép mã lỗi ở ngoài với metadata của một lỗi lồng bên trong.
    nested = isinstance(payload.get("error"), dict)
    error = payload["error"] if nested else payload
    code = error.get("code" if nested else "error_code")
    subcode = error.get("error_subcode")
    auth_response = status_code is None or (
        400 <= status_code < 500 and status_code != 429
    )
    allow_2fa = nested and auth_response and (type(code) is int or type(subcode) is int)
    # Chỉ dùng mã số và dữ liệu challenge nội bộ. Nội dung lỗi có thể chứa secret.
    return {
        "error": {
            "error_user_msg": fallback_message,
            "code": code if type(code) is int else status_code or -1,
            "error_subcode": subcode if type(subcode) is int else None,
            "error_data": error.get("error_data") if allow_2fa else None,
            # Lỗi phẳng hoặc phản hồi hỏng không được kích hoạt thêm lần gửi OTP.
            "allow_2fa": allow_2fa,
        }
    }


def _parse_login_response(response: httpx.Response) -> dict:  # Kiểm tra lỗi đăng nhập.
    try:
        payload = response.json()
    except (ValueError, RecursionError):
        payload = None

    status_code = response.status_code
    if not 200 <= status_code < 300:
        return _extract_error_payload(
            payload, f"HTTP {status_code}", status_code=status_code
        )
    if not isinstance(payload, dict):
        return {
            "error": {
                "error_user_msg": "Facebook trả response không phải JSON object.",
                "code": -1,
            }
        }
    if any(
        key in payload
        for key in (
            "error",
            "errors",
            "error_code",
            "error_msg",
            "error_subcode",
            "error_title",
        )
    ):
        return _extract_error_payload(payload, "Facebook từ chối đăng nhập.")
    return payload


def _login_result(payload):  # Kiểm tra token và cookie trước khi trả phiên.
    if payload.get("error") is not None:
        return jsonResults(payload, 0)
    if not isinstance(payload.get("access_token", ""), str):
        return _error_result("Login failed", "Facebook trả về token không hợp lệ.")
    cookies = _build_cookie_export(payload.get("session_cookies"))
    if not cookies:
        return _error_result(
            "Login failed", "Facebook không trả về cookie phiên hợp lệ."
        )
    return jsonResults(payload, 1, cookies)


def _two_factor_subcode(error):  # Nhận diện mã lỗi yêu cầu xác thực hai bước.
    if not isinstance(error, dict) or error.get("allow_2fa") is False:
        return None
    subcode = error.get("error_subcode")
    if type(subcode) is int and subcode in TWO_FACTOR_SUBCODES:
        return subcode
    return None


def _allow_2fa_fallback(payload):  # Kiểm tra quyền thử lại bước 2FA.
    error = payload.get("error")
    return isinstance(error, dict) and error.get("allow_2fa") is True


def _login_request(url, data, headers, proxies) -> dict:  # Lập yêu cầu đăng nhập.
    return {
        "url": url,
        "data": data,
        "headers": headers,
        "proxies": proxies or None,
        "timeout": REQUEST_TIMEOUT,
    }


def _post_json(url, data, headers, proxies):  # Gửi POST và đọc JSON đăng nhập.
    try:
        return _parse_login_response(
            post_blocking(_login_request(url, data, headers, proxies))
        )
    except httpx.RequestError as err:
        return {
            "error": {"error_user_msg": f"Lỗi mạng ({type(err).__name__}).", "code": -1}
        }


async def _post_json_async(url, data, headers, proxies):  # Gửi POST và chờ JSON trả về.
    try:
        return _parse_login_response(
            await post_async(_login_request(url, data, headers, proxies))
        )
    except httpx.RequestError as err:
        return {
            "error": {"error_user_msg": f"Lỗi mạng ({type(err).__name__}).", "code": -1}
        }


def _error_result(
    title, description, *, error_code=-1, error_subcode=None
):  # Tạo kết quả đăng nhập thất bại.
    return {
        "error": {
            "title": title,
            "description": description,
            "error_subcode": error_subcode,
            "error_code": error_code,
            "fbtrace_id": None,
        }
    }


def _two_factor_input_error(
    user_id, first_factor, token, subcode
):  # Báo thiếu OTP hoặc dữ liệu xác thực.
    if not user_id or not first_factor:
        return _error_result(
            "Missing 2FA metadata",
            "Facebook không trả về đủ `uid` và `login_first_factor` hợp lệ cho 2FA.",
            error_code=-3,
            error_subcode=subcode,
        )
    if not token:
        return _error_result(
            "Missing 2FA token",
            "Facebook yêu cầu 2FA nhưng AuthenticationGoogleCode đang trống.",
            error_code=-2,
            error_subcode=subcode,
        )
    return None


def _validate_2fa_key(key2Fa):  # Phân biệt mã OTP với khóa tạo mã.
    """Validate và chuẩn hoá 2FA key. Trả về (token_str, is_direct_otp) hoặc ("", False) nếu rỗng."""
    if key2Fa is None:
        return "", False
    token = str(key2Fa).replace(" ", "").strip()
    if not token:
        return "", False
    if DIRECT_OTP_RE.fullmatch(token):
        return token, True
    return token, False


def _get_token_2fa_local(key2Fa):  # Dùng OTP có sẵn hoặc tạo mã trên máy.
    """Tạo OTP ngay trên máy; không gửi TOTP secret cho dịch vụ bên thứ ba."""
    token, is_direct = _validate_2fa_key(key2Fa)
    normalized_secret = token.replace("-", "").upper()
    try:
        if not token or is_direct:
            return token
        return pyotp.TOTP(normalized_secret).now()
    except (ValueError, TypeError):
        raise ValueError(
            "Seed TOTP không hợp lệ. Hãy nhập mã OTP từ ứng dụng 2FA."
        ) from None


async def GetToken2FA(key2Fa):  # Lấy OTP cục bộ qua API bất đồng bộ.
    """Biến thể async giữ cùng API; việc tính TOTP là CPU cục bộ và rất nhẹ."""
    return _get_token_2fa_local(key2Fa)


class loginFacebook:
    def __init__(
        self, username, password, AuthenticationGoogleCode=None, proxies=None
    ):  # Chuẩn bị thiết bị và thông tin đăng nhập.

        self.deviceID = self.adID = self.secureFamilyDeviceID = (
            f"{randStr(8)}-{randStr(4)}-{randStr(4)}-{randStr(4)}-{randStr(12)}"
        )
        self.manchineID = randStr(24)
        self.usernameFacebook = username  # IDFB or email/phone number need login (IDFB hoặc email/sđt cần đăng nhập)
        self.passwordFacebook = (
            password  # Password of the account (Mật khẩu của tài khoản)
        )
        self.twoTokenAccess = AuthenticationGoogleCode  # string of 16 characters (or more) provided by Facebook (một chuỗi gồm 16 kí tụ (hoặc hơn) được cấp bởi Facebook)
        self.proxies = proxies  # Proxy settings for the request (format: ip:port) (Cài đặt proxy cho yêu cầu (định dạng: ip:port))
        self.apiKey = _get_config_value("FBCHAT_API_KEY", default=DEFAULT_FB4A_API_KEY)
        self.appAccessToken = _get_config_value(
            "FBCHAT_APP_ACCESS_TOKEN",
            default=DEFAULT_FB4A_APP_ACCESS_TOKEN,
        )

        """
          Note:
               - English: If you don't have two-factor authentication set up, you can skip it.
               - Vietnamese: Nếu bạn không thiết lập xác thực hai yếu tố, bạn có thể bỏ qua nó.
          """

    def _headers(self):  # Tạo header cho yêu cầu xác thực.
        return {
            "Host": "b-graph.facebook.com",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Fb-Connection-Type": "unknown",
            "User-Agent": LEGACY_FB4A_USER_AGENT,
            "X-Fb-Connection-Quality": "EXCELLENT",
            "Authorization": "OAuth null",
            "X-Fb-Friendly-Name": "authenticate",
            "Accept-Encoding": "gzip, deflate",
            "X-Fb-Server-Cluster": "True",
        }

    def _base_form(self, password, credentials_type, try_num):  # Tạo mẫu xác thực.
        data = {
            "adid": self.adID,
            "format": "json",
            "device_id": self.deviceID,
            "email": self.usernameFacebook,
            "password": password,
            "generate_analytics_claim": "1",
            "community_id": "",
            "cpl": "true",
            "try_num": str(try_num),
            "family_device_id": self.deviceID,
            "secure_family_device_id": self.secureFamilyDeviceID,
            "credentials_type": credentials_type,
            "fb4a_shared_phone_cpl_experiment": "fb4a_shared_phone_nonce_cpl_at_risk_v3",
            "fb4a_shared_phone_cpl_group": "enable_v3_at_risk",
            "enroll_misauth": "false",
            "generate_session_cookies": "1",
            "error_detail_type": "button_with_disabled",
            "source": "login",
            "machine_id": self.manchineID,
            "meta_inf_fbmeta": "",
            "advertiser_id": self.adID,
            "encrypted_msisdn": "",
            "currently_logged_in_userid": "0",
            "locale": "vi_VN",
            "client_country_code": "VN",
            "fb_api_req_friendly_name": "authenticate",
            "fb_api_caller_class": "Fb4aAuthHandler",
            "api_key": self.apiKey,
            "access_token": self.appAccessToken,
        }
        data["jazoest"] = "22421" if credentials_type == "password" else "22327"
        if credentials_type == "two_factor":
            data["sim_serials"] = "[]"
        return data

    def _login(self, data_form):  # Gửi biểu mẫu đăng nhập đồng bộ.
        return _post_json(FB_AUTH_URL, data_form, self._headers(), self.proxies)

    async def _login_async(self, data_form):  # Gửi biểu mẫu đăng nhập bất đồng bộ.
        return await _post_json_async(
            FB_AUTH_URL, data_form, self._headers(), self.proxies
        )

    def _extract_two_factor_metadata(self, error):  # Lấy UID và mã xác thực bước đầu.
        error_data = error.get("error_data", {}) if isinstance(error, dict) else {}
        if isinstance(error_data, str):
            try:
                error_data = json.loads(error_data)
            except (ValueError, RecursionError):
                error_data = {}
        if not isinstance(error_data, dict):
            return "", ""
        user_id = (
            error_data.get("uid")
            or error_data.get("userid")
            or error_data.get("user_id")
            or ""
        )
        first_factor = (
            error_data.get("login_first_factor")
            or error_data.get("first_factor")
            or error_data.get("first_factor_id")
            or ""
        )
        if type(user_id) not in (str, int) or not isinstance(first_factor, str):
            return "", ""
        user_id = str(user_id).strip()
        if not (user_id.isascii() and user_id.isdecimal() and user_id.lstrip("0")):
            return "", ""
        return user_id, first_factor.strip()

    def _build_two_factor_form(
        self, token_2fa, user_id, first_factor, try_num, password_value=None
    ):  # Điền UID, OTP và mã xác thực bước đầu.
        data_form_2fa = self._base_form(
            password_value if password_value is not None else token_2fa,
            "two_factor",
            try_num,
        )
        data_form_2fa["twofactor_code"] = token_2fa
        data_form_2fa["userid"] = user_id
        data_form_2fa["first_factor"] = first_factor
        return data_form_2fa

    def _run_two_factor(
        self, token_2fa, user_id, first_factor, try_num, password_value=None
    ):  # Gửi yêu cầu 2FA đồng bộ.
        return self._login(
            self._build_two_factor_form(
                token_2fa, user_id, first_factor, try_num, password_value
            )
        )

    async def _run_two_factor_async(
        self, token_2fa, user_id, first_factor, try_num, password_value=None
    ):  # Gửi yêu cầu 2FA bất đồng bộ.
        return await self._login_async(
            self._build_two_factor_form(
                token_2fa, user_id, first_factor, try_num, password_value
            )
        )

    def main_blocking(self):  # Đăng nhập đồng bộ, dùng 2FA khi cần.
        data_form = self._base_form(self.passwordFacebook, "password", 1)
        dataJson = self._login(data_form)
        error = dataJson.get("error")
        error_subcode = _two_factor_subcode(error)
        if error_subcode is None:
            return _login_result(dataJson)

        try:
            token_2fa = _get_token_2fa_local(self.twoTokenAccess)
        except ValueError as err:
            return _error_result("Invalid 2FA key", str(err), error_code=-2)

        user_id, first_factor = self._extract_two_factor_metadata(error)
        input_error = _two_factor_input_error(
            user_id, first_factor, token_2fa, error_subcode
        )
        if input_error:
            return input_error

        response = self._run_two_factor(token_2fa, user_id, first_factor, 2)
        if _allow_2fa_fallback(response):
            response = self._run_two_factor(
                token_2fa,
                user_id,
                first_factor,
                3,
                password_value=self.passwordFacebook,
            )
            _, is_direct_otp = _validate_2fa_key(self.twoTokenAccess)
            if _allow_2fa_fallback(response) and not is_direct_otp:
                retry_token = _get_token_2fa_local(self.twoTokenAccess)
                if retry_token and retry_token != token_2fa:
                    response = self._run_two_factor(
                        retry_token, user_id, first_factor, 4
                    )
        return _login_result(response)

    async def main(
        self, *, otp_prompt: Callable[[], str] | None = None
    ):  # Đăng nhập, cho phép hỏi OTP khi cần.
        """Đăng nhập async, có thể hỏi mã OTP khi nhận challenge hợp lệ."""
        data_form = self._base_form(self.passwordFacebook, "password", 1)
        dataJson = await self._login_async(data_form)
        error = dataJson.get("error")
        error_subcode = _two_factor_subcode(error)
        if error_subcode is None:
            return _login_result(dataJson)

        user_id, first_factor = self._extract_two_factor_metadata(error)
        two_factor_input = self.twoTokenAccess
        if not two_factor_input and otp_prompt is not None and user_id and first_factor:
            two_factor_input = otp_prompt()
        try:
            token_2fa = await GetToken2FA(two_factor_input)
        except ValueError as err:
            return _error_result("Invalid 2FA key", str(err), error_code=-2)

        input_error = _two_factor_input_error(
            user_id, first_factor, token_2fa, error_subcode
        )
        if input_error:
            return input_error

        response = await self._run_two_factor_async(token_2fa, user_id, first_factor, 2)
        if _allow_2fa_fallback(response):
            response = await self._run_two_factor_async(
                token_2fa,
                user_id,
                first_factor,
                3,
                password_value=self.passwordFacebook,
            )
            _, is_direct_otp = _validate_2fa_key(two_factor_input)
            if _allow_2fa_fallback(response) and not is_direct_otp:
                retry_token = await GetToken2FA(two_factor_input)
                if retry_token and retry_token != token_2fa:
                    response = await self._run_two_factor_async(
                        retry_token, user_id, first_factor, 4
                    )
        return _login_result(response)


loginFB = loginFacebook


"""
✓Remake by Nguyễn Minh Huy
✓Tôn trọng tác giả ❤️
"""
