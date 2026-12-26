from finintel.recording.dispatch import audio_dispatch_confirmed


def test_completion_is_bound_to_the_manifest_that_was_dispatched() -> None:
    final = {
        "manifest_sha256": "final-tail",
        "audio_dispatch_complete": True,
        "audio_dispatch_sha256": "final-tail",
    }
    assert audio_dispatch_confirmed(final)

    # 旧版本留下的布尔值无法证明后来追加的尾片已登记。
    legacy = {"manifest_sha256": "final-tail", "audio_dispatch_complete": True}
    assert not audio_dispatch_confirmed(legacy)
    assert not audio_dispatch_confirmed({**final, "manifest_sha256": "later-tail"})
    assert not audio_dispatch_confirmed({**final, "audio_dispatch_complete": False})
    assert not audio_dispatch_confirmed(
        {**final, "manifest_sha256": "", "audio_dispatch_sha256": ""}
    )
