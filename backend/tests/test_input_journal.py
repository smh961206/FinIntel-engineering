import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from finintel.recording.input_journal import INPUT_NAME, InputJournal, verify_input
from finintel.recording.rolling import StoragePressure


async def parts() -> AsyncIterator[bytes]:
    for piece in (b"first", b"second", b"third"):
        yield piece
        await asyncio.sleep(0)


def test_reader_failure_does_not_stop_durable_input(tmp_path: Path) -> None:
    async def exercise() -> None:
        with InputJournal(tmp_path, max_bytes=100, reserve_bytes=0) as journal:
            capture = asyncio.create_task(journal.capture(parts()))
            reader = journal.chunks()
            assert await anext(reader) == b"first"
            await reader.aclose()
            await capture
            proof = await journal.evidence("run", "session", 1)
        source = verify_input(tmp_path, run="run", session="session", fence=1, evidence=proof)
        assert source.read_bytes() == b"firstsecondthird"
        with pytest.raises(ValueError, match="清单证据不符"):
            verify_input(tmp_path, run="run", session="session", fence=2, evidence=proof)
        source.write_bytes(b"firstsecondthird!")
        with pytest.raises(ValueError, match="输入证据不符"):
            verify_input(tmp_path, run="run", session="session", fence=1, evidence=proof)

    asyncio.run(exercise())


def test_journal_capacity_stops_without_overwriting_input(tmp_path: Path) -> None:
    async def exercise() -> None:
        with InputJournal(tmp_path, max_bytes=8, reserve_bytes=0) as journal:
            with pytest.raises(StoragePressure):
                await journal.capture(parts())
            assert [piece async for piece in journal.chunks()] == [b"first"]
            with pytest.raises(ValueError, match="尚未完整关闭"):
                await journal.evidence("run", "session", 1)
        assert (tmp_path / INPUT_NAME).read_bytes() == b"first"
        with pytest.raises(FileExistsError), InputJournal(tmp_path, max_bytes=8, reserve_bytes=0):
            pytest.fail("旧录制缓冲不得覆盖")

    asyncio.run(exercise())
