"""合成浏览器验收共用的系统概况和配置接口响应。"""

CONFIG_STATUS_API: dict[str, object] = {
    "/api/v1/system/runtime-settings": {
        "revision": 0,
        "history": [],
        "rules": [
            {"key": key, "value": value, "default_value": value, "minimum": low, "maximum": high}
            for key, value, low, high in (
                ("poll_seconds", 5, 5, 60), ("asr_per_session", 2, 1, 6), ("ai_retries", 2, 0, 2)
            )
        ],
    },
    "/api/v1/system/overview": {
        "limits": {
            "recordings": 4,
            "asr_per_session": 2,
            "timeline_per_session": 1,
            "retry_max_attempts": 3,
            "heartbeat_seconds": 5,
            "lease_timeout_seconds": 30,
            "retention_days": 7,
            "asr_temp_hours": 24,
            "keep_images": True,
            "keep_text": True,
            "protect_pending": True,
            "daily_keep": 7,
            "weekly_keep": 4,
            "include_av": False,
            "rpo_hours_target": 24,
            "rto_hours_target": 2,
        },
        "checked_at": "2026-12-29T02:30:00Z",
        "space": {
            "total": 1024**4,
            "used": 700 * 1024**3,
            "free": 324 * 1024**3,
            "pressure": "normal",
        },
        "media": {
            "total": 420 * 1024**3,
            "video": 390 * 1024**3,
            "audio": 25 * 1024**3,
            "image": 3 * 1024**3,
            "other": 2 * 1024**3,
            "held": 65 * 1024**3,
        },
        "backup": {
            "state": "succeeded",
            "created_at": "2026-12-28T20:00:00Z",
            "finished_at": "2026-12-28T20:03:00Z",
        },
        "last_backup_at": "2026-12-28T20:03:00Z",
        "restore": None,
        "changes": [
            {
                "operation": "external_services.runtime_published",
                "created_at": "2026-12-28T02:30:00Z",
            }
        ],
    },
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
