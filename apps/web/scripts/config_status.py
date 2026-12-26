"""合成浏览器验收共用的配置状态接口响应。"""

CONFIG_STATUS_API: dict[str, object] = {
    "/api/v1/notifications/health": {
        "status": "unknown",
        "checked_at": None,
        "active": 0,
        "critical": 0,
        "unread": 0,
    },
    "/api/v1/external-services": {
        "a_share_provider": "hithink",
        "scenes": [],
        "scene_spend": [],
        "catalog": [],
        "providers": [],
        "published": {
            "revision": 0,
            "published_at": None,
            "state": "published",
            "policy": {
                "paused": False,
                "disabled_provider_ids": [],
                "scope": "authorized",
                "scope_ids": [],
                "daily_limit": None,
                "monthly_limit": None,
            },
        },
        "budget": {
            "currency": "CNY",
            "daily_limit": "0.00",
            "monthly_limit": "0.00",
            "day_spent": "0.00",
            "month_spent": "0.00",
            "day_reserved": "0.00",
            "month_reserved": "0.00",
            "revision": 0,
        },
    },
    "/api/v1/external-services/deepseek-credential": {
        "published_revision": None,
        "loaded_revision": None,
        "published_at": None,
        "credential_configured": False,
    },
    "/api/v1/external-services/versions": {
        "items": [
            {
                "revision": 0,
                "published_at": None,
                "state": "published",
                "policy": {
                    "paused": False,
                    "disabled_provider_ids": [],
                    "scope": "authorized",
                    "scope_ids": [],
                    "daily_limit": None,
                    "monthly_limit": None,
                },
            }
        ]
    },
    "/api/v1/external-services/financial-credentials": [
        {"provider": "hithink", "revision": 0, "published_at": None},
        {"provider": "tushare", "revision": 0, "published_at": None},
        {"provider": "longbridge", "revision": 0, "published_at": None},
    ],
}
