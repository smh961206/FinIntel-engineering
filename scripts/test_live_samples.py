"""纯合成样本。SQL 选行在内存 SQLite 上验证，Docker 调用始终替换。"""

import json
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from unittest.mock import MagicMock, patch

import check_live_recovery as gate
import check_live_samples as samples
import pytest

SINCE = "2026-12-27T08:00:00+08:00"
UTC_START = "2026-12-27T00:00:00+00:00"
QUERIED = "2026-12-27T00:01:00Z"
PRIVATE = "sensitive-example"
ROW = {
    "sample_no": 1,
    "platform": "douyin",
    "detected_at": UTC_START,
    "state": "ACTIVE",
    "gaps": 0,
    "run_no": 1,
    "run_state": "RECORDING",
    "run_start": SINCE,
    "attempts": 1,
    "protocol": "FLV",
    "opened": "2026-12-27T08:00:00.014321+08:00",
    "first_media": "2026-12-27T00:00:01Z",
    "video": 0,
}


@pytest.fixture(autouse=True)
def docker(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    with (
        patch.object(gate, "docker") as fake,
        patch.object(subprocess, "run", side_effect=AssertionError),
    ):
        yield fake


def fake_query(docker: MagicMock, rows: object) -> None:
    docker.side_effect = [
        "unix:///fake.sock",
        "aaaaaaaaaaaa db\nbbbbbbbbbbbb collector",
        json.dumps({"time": QUERIED, "rows": rows}),
    ]


def test_safe_query(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    fake_query(
        docker,
        [ROW, {"sample_no": 2, "platform": "bilibili", "detected_at": SINCE, "run_no": None}],
    )
    assert samples.main(["--since", SINCE]) == 0
    _, ps, db = docker.call_args_list
    assert "label=com.docker.compose.project=finintel-demo" in ps.args
    assert db.args[:5] == ("exec", "-i", "aaaaaaaaaaaa", "psql", "-XwAtq")
    assert f"since={UTC_START}" in db.args
    query = db.kwargs["query"]
    assert query.strip().startswith("BEGIN READ ONLY;")
    assert "SET LOCAL ROLE finintel_app;" in query
    assert "lock_timeout='300ms'" in query
    assert "statement_timeout='3s'" in query
    assert ":'since'" in query
    assert SINCE not in query
    assert UTC_START not in query
    report = json.loads(capsys.readouterr().out)
    assert report["本机查询时间"] == "2026-12-27T08:01:00+08:00"
    assert not report["已截断"]
    first, second = report["样本"]
    assert first["实际开播"] is None
    assert first["全场已登记缺口数"] == 0
    run = first["录制运行"]
    assert run["流重连次数"] is None
    assert run["媒体尝试次数"] == 1
    assert run["已登记视频分片数"] == 0
    assert run["已登记音频分片数"] is None
    assert run["发现至本运行最近成功打开毫秒"] == 14.321
    assert run["发现至本运行首份媒体毫秒"] == 1000
    assert second["录制运行"] is None
    assert second["全场已登记缺口数"] is None


def test_selection_counts_and_rows() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            ATTACH ':memory:' AS finintel;
            CREATE TABLE finintel.platform_accounts(id,platform);
            CREATE TABLE finintel.live_sessions(
              id,account_id,detected_at,started_at,ended_at,state);
            CREATE TABLE finintel.recording_runs(
              id,session_id,run_no,state,started_at,ended_at,process_info);
            CREATE TABLE finintel.media_segments(run_id,track);
            CREATE TABLE finintel.recording_gaps(session_id);
            INSERT INTO finintel.platform_accounts VALUES (1,'douyin'),(2,'bilibili'),(3,'other');
            INSERT INTO finintel.live_sessions VALUES
              (10,1,99,NULL,NULL,'CLOSED'), (20,2,100,NULL,NULL,'ACTIVE'),
              (30,1,100,NULL,NULL,'CLOSED'), (40,3,101,NULL,NULL,'ACTIVE');
            INSERT INTO finintel.recording_runs VALUES
              (101,30,1,'INTERRUPTED',100,105,
                '{"input_protocol":"FLV","media_attempts":2,"last_stream_gap_ms":1507}'),
              (102,30,2,'STOPPED',106,111,'{}');
            INSERT INTO finintel.media_segments VALUES
              (101,'video'), (101,'video'), (101,'audio'), (102,'video');
            INSERT INTO finintel.recording_gaps VALUES (30), (30);
        """)
        query = samples.SAMPLES.replace(":'since'", "?")
        first, second, missing = [dict(row) for row in db.execute(query, (100,))]
        assert first["sample_no"] == second["sample_no"] == 1
        assert first["run_no"] == 1
        assert second["run_no"] == 2
        assert first["protocol"] == "FLV"
        assert first["attempts"] == "2"
        assert first["stream_gap_ms"] == "1507"
        assert second["stream_gap_ms"] is None
        assert first["video"] == 2
        assert first["audio"] == second["video"] == 1
        assert second["audio"] == 0
        assert first["gaps"] == second["gaps"] == 2
        assert missing["sample_no"] == 2
        assert missing["platform"] == "bilibili"
        assert missing["gaps"] == 0
        assert missing["video"] is missing["run_no"] is None
        assert "id" not in first
        assert "run_id" not in first
        db.executemany(
            "INSERT INTO finintel.live_sessions VALUES (?,1,102,NULL,NULL,'ACTIVE')",
            [(n + 50,) for n in range(samples.LIMIT + 2)],
        )
        assert len(db.execute(query, (100,)).fetchall()) == samples.LIMIT + 1


def test_reconnect_is_not_first_open(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    row = {
        **ROW,
        "run_no": 2,
        "protocol": "HLS",
        "stream_gap_ms": 1234,
        "reconnects": 1,
        "attempts": 3,
        "opened": "2026-12-27T00:00:20Z",
        "started_at": "2026-12-26T23:59:59Z",
        "ended_at": QUERIED,
        "run_end": QUERIED,
    }
    fake_query(docker, [row] * (samples.LIMIT + 1))
    assert samples.main(["--since", SINCE]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["已截断"]
    assert len(report["样本"]) == samples.LIMIT
    item = report["样本"][0]
    assert item["实际开播"] == "2026-12-27T07:59:59+08:00"
    run = item["录制运行"]
    assert item["场次结束"] == run["结束"] == report["本机查询时间"]
    assert run["发现至本运行最近成功打开毫秒"] == 20000
    assert run["发现至本运行首份媒体毫秒"] == 1000
    assert run["最近成功打开协议"] == "HLS"
    assert run["最近成功打开时间"] == "2026-12-27T08:00:20+08:00"
    assert run["FLV 最近重连估算间隔毫秒"] is None
    assert run["流重连次数"] == 1
    assert not any("首次" in key for key in run)


@pytest.mark.parametrize(
    ("reconnects", "gap", "expected"),
    [
        (1, 1507, 1507),
        (2, 0, 0),
        (0, 1507, None),
        (None, 1507, None),
        (1, -1, None),
        (1, True, None),
        (1, PRIVATE, None),
        (1, None, None),
    ],
)
def test_reconnect_estimate_is_separate_from_registered_gaps(
    reconnects: int | None, gap: object, expected: int | None
) -> None:
    now = samples.timestamp(QUERIED)
    assert now
    row = {
        **ROW,
        "reconnects": reconnects,
        "stream_gap_ms": gap,
        "attempts": 3,
        "opened": "2026-12-27T00:00:20.581610Z",
    }
    result = samples.sample(row, now)
    run = result["录制运行"]
    assert isinstance(run, dict)
    assert run["最近成功打开时间"] == "2026-12-27T08:00:20.581610+08:00"
    assert run["FLV 最近重连估算间隔毫秒"] == expected
    assert result["全场已登记缺口数"] == 0
    assert PRIVATE not in str(result)


def test_never_echo_invalid_fields(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    row = {
        **ROW,
        "state": PRIVATE,
        "run_state": [PRIVATE],
        "protocol": PRIVATE,
        "attempts": True,
        "reconnects": -1,
        "video": "42",
        "audio": {PRIVATE: 1},
        "id": PRIVATE,
        "address": PRIVATE,
        "started_at": PRIVATE,
        "run_end": PRIVATE,
        "first_media": "2026-12-27T00:01:01Z",
    }
    fake_query(docker, [row])
    assert samples.main(["--since", SINCE]) == 0
    out, err = capsys.readouterr()
    assert PRIVATE not in out + err
    run = json.loads(out)["样本"][0]["录制运行"]
    assert all(value is None for key, value in run.items() if key not in ("序号", "开始"))


@pytest.mark.parametrize("opened", ["2026-12-26T23:59:59Z", "2026-12-27T00:00:31Z", PRIVATE])
def test_time_outside_run(opened: str) -> None:
    now = samples.timestamp(QUERIED)
    assert now
    row = {
        **ROW,
        "run_end": "2026-12-27T00:00:30Z",
        "opened": opened,
        "reconnects": 1,
        "stream_gap_ms": 1507,
    }
    run = samples.sample(row, now)["录制运行"]
    assert isinstance(run, dict)
    assert run["发现至本运行最近成功打开毫秒"] is None
    assert run["最近成功打开时间"] is None
    assert run["FLV 最近重连估算间隔毫秒"] is None


def test_malformed_end_does_not_turn_a_closed_run_into_an_open_interval() -> None:
    now = samples.timestamp(QUERIED)
    assert now
    row = {**ROW, "run_end": PRIVATE, "reconnects": 1, "stream_gap_ms": 1507}
    run = samples.sample(row, now)["录制运行"]
    assert isinstance(run, dict)
    assert run["最近成功打开时间"] is None
    assert run["发现至本运行首份媒体毫秒"] is None
    assert run["FLV 最近重连估算间隔毫秒"] is None


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--since", SINCE, "--since", SINCE],
        ["--since", "2026-12-27T08:00:00"],
        ["--since", "2026-12-27T08:00:00+08:90"],
        ["--since", "2026-02-31T00:00:00Z"],
        ["--since", SINCE + "';" + PRIVATE],
        ["--since", SINCE, "--target", PRIVATE],
        ["--since"],
    ],
)
@pytest.mark.parametrize("mode", [[], ["--by-session"]])
def test_bad_input(
    args: list[str], mode: list[str], docker: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        samples.main([*mode, *args])
    assert exc.value.code == 2
    assert PRIVATE not in capsys.readouterr().err
    docker.assert_not_called()


@pytest.mark.parametrize(
    "rows", [None, [{}], [{**ROW, "platform": PRIVATE}], [ROW] * (samples.LIMIT + 2)]
)
def test_malformed_snapshot(
    rows: object, docker: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_query(docker, rows)
    assert samples.main(["--since", SINCE]) == 3
    out, err = capsys.readouterr()
    assert not out
    assert PRIVATE not in err


def test_docker_error(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    docker.side_effect = subprocess.TimeoutExpired(PRIVATE, 10)
    assert samples.main(["--since", SINCE]) == 3
    out, err = capsys.readouterr()
    assert not out
    assert PRIVATE not in err


SESSION = {
    **ROW,
    "account_no": 1,
    "state": "CLOSED",
    "ended_at": QUERIED,
    "runs": 1,
    "retired": 0,
    "unfinished": 0,
    "interrupted": 1,
    "failed": 0,
    "audio_ms": 398596,
    "video_ms": 0,
    "gap_ms": 0,
    "open_gaps": 0,
    "dual_ms": 0,
    "gaps": 0,
}


@pytest.mark.parametrize("options", [["--by-session", "--by-session"], [f"--by-session={PRIVATE}"]])
def test_bad_session_option(
    options: list[str], docker: MagicMock, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        samples.main(["--since", SINCE, *options])
    assert exc.value.code == 2
    assert PRIVATE not in capsys.readouterr().err
    docker.assert_not_called()


def test_by_session(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    fake_query(
        docker,
        [
            {**SESSION, "retired": 1, "audio_ms": 0, "private": PRIVATE},
            {
                **SESSION,
                "sample_no": 2,
                "runs": 6,
                "retired": 5,
                "video_ms": 3000,
                "gaps": 4,
                "gap_ms": 120,
                "dual_ms": 70,
            },
            {**SESSION, "sample_no": 3, "runs": 0, "run_no": None, "interrupted": 0, "audio_ms": 0},
        ],
    )
    assert samples.main(["--since", SINCE, "--by-session"]) == 0
    output = capsys.readouterr().out
    assert PRIVATE not in output
    retired, returned, absent = json.loads(output)["样本"]
    assert [row["本次场序"] for row in (retired, returned, absent)] == [1, 2, 3]
    assert retired["核查"] == "全部运行已退役"
    assert returned["核查"] == "有视频登记，待核回放"
    assert returned["运行数"] == 6
    assert returned["退役运行数"] == 5
    assert returned["未退役视频登记并集毫秒"] == 3000
    assert returned["全场已登记缺口数"] == 4
    assert returned["闭合缺口并集毫秒"] == 120
    assert returned["双轨实测缺口并集毫秒"] == 70
    assert absent["核查"] == "无运行，待核应录条件"
    query = docker.call_args.kwargs["query"]
    assert query.strip().startswith("BEGIN READ ONLY;")
    assert "SET LOCAL ROLE finintel_app;" in query
    assert "lock_timeout='300ms'" in query
    assert "statement_timeout='3s'" in query
    assert "max_parallel_workers_per_gather=0" in query
    assert "history.deleted.live." in query
    assert "range_agg" in query
    assert "WHERE NOT r.retired" in query
    assert "ORDER BY s.detected_at DESC, s.id DESC LIMIT 31" in query
    assert "row_number() OVER (ORDER BY s.detected_at DESC, s.id DESC)" in query
    assert "dense_rank() OVER (PARTITION BY s.platform ORDER BY s.account_id)" in query
    assert "json_agg(item ORDER BY item.sample_no)" in query
    assert "item.run_no" not in query
    assert ":'since'" in query
    assert SINCE not in query


def test_session_cap(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    fake_query(docker, [{**SESSION, "sample_no": n + 1} for n in range(samples.LIMIT + 1)])
    assert samples.main(["--since", SINCE, "--by-session"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["已截断"]
    assert [row["本次场序"] for row in report["样本"]] == list(range(1, samples.LIMIT + 1))


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"unfinished": 1}, "尚未结束，不判漏录"),
        ({"state": "ACTIVE", "ended_at": None}, "尚未结束，不判漏录"),
        (
            {"state": "ACTIVE", "ended_at": None, "runs": 0, "interrupted": 0, "audio_ms": 0},
            "尚未结束，不判漏录",
        ),
        ({}, "无视频登记，待核封存"),
        ({"runs": 2, "retired": 1}, "无视频登记，待核封存"),
        ({"audio_ms": 2**31}, "无视频登记，待核封存"),
        ({"account_no": PRIVATE}, None),
        ({"account_no": True}, None),
        ({"ended_at": PRIVATE}, None),
        ({"retired": 2}, None),
        ({"retired": 1}, None),
        ({"open_gaps": 1}, None),
        ({"dual_ms": 1}, None),
        ({"gaps": 1, "open_gaps": 1, "gap_ms": 1}, None),
    ],
)
def test_session_checks(
    docker: MagicMock,
    capsys: pytest.CaptureFixture[str],
    fields: dict[str, object],
    expected: str | None,
) -> None:
    fake_query(docker, [{**SESSION, **fields}])
    assert samples.main(["--since", SINCE, "--by-session"]) == (3 if expected is None else 0)
    out, err = capsys.readouterr()
    assert PRIVATE not in out + err
    if expected is None:
        assert not out
    else:
        assert json.loads(out)["样本"][0]["核查"] == expected


def test_no_rows(docker: MagicMock, capsys: pytest.CaptureFixture[str]) -> None:
    fake_query(docker, [])
    assert samples.main(["--since", SINCE]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["样本"] == []
    assert not report["已截断"]


def test_remote_context_refused(docker: MagicMock) -> None:
    docker.return_value = "tcp://example.invalid"
    assert samples.main(["--since", SINCE]) == 3
    docker.assert_called_once_with("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
