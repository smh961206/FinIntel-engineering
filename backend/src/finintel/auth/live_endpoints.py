"""发现、绑定和取流共用官方入口；资源地址不能扩展凭证接收范围。"""

BILI_LIVE = "api.live.bilibili.com"
DOUYIN_LIVE = "live.douyin.com"
DOUYIN_REFLOW = "webcast.amemv.com"
REFERER = f"https://{DOUYIN_LIVE}/"
STATUS_ENDPOINT = REFERER + "webcast/distribution/check_user_live_status/"
ENTER_ENDPOINT = REFERER + "webcast/room/web/enter/"
REFLOW_ENDPOINT = f"https://{DOUYIN_REFLOW}/webcast/room/reflow/info/"
ROOM_ENDPOINT = f"https://{BILI_LIVE}/room/v1/Room/get_info"
BILI_IDENTITY_ENDPOINT = "https://api.bilibili.com/x/web-interface/nav"
BILI_STATUS_ENDPOINTS = frozenset({BILI_IDENTITY_ENDPOINT, ROOM_ENDPOINT})
