from finintel.recording.douyin import douyin_flvs


def test_automatic_original_direct_flv_precedes_sdk_origin_and_hls() -> None:
    host = "https://pull-flv-x.douyincdn.com/live/"
    direct = host + "direct.flv?fixture=1"
    sdk = host + "sdk.flv?fixture=2"
    lower = host + "lower.flv?fixture=3"
    hls = host + "direct.m3u8?fixture=4"
    alternative = host + "pull.flv?fixture=5"
    hd = host + "hd.flv?fixture=6"
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {
            "data": [
                {
                    "status": 2,
                    "id_str": "789",
                    "owner": {"sec_uid": "fixture"},
                    "stream_url": {
                        "flv_pull_url": {"ORIGIN": direct, "HD1": hd, "SD1": lower},
                        "pull_datas": {
                            "main": {
                                "stream_data": {"data": {"origin": {"main": {"flv": alternative}}}}
                            }
                        },
                        "hls_pull_url_map": {"ORIGIN": hls},
                        "live_core_sdk_data": {
                            "pull_data": {
                                "stream_data": {
                                    "data": {
                                        "origin": {
                                            "main": {
                                                "flv": sdk,
                                                "sdk_params": {"VCodec": "h264"},
                                            }
                                        }
                                    }
                                }
                            }
                        },
                    },
                }
            ]
        },
    }
    assert douyin_flvs(payload, "fixture", "789", "123", automatic=True, include_hls=True) == [
        direct,
        alternative,
        sdk,
        hd,
        lower,
        hls,
    ]
