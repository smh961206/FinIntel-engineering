from __future__ import annotations

import unittest
from typing import Any

from finintel_poc01.container_gate import gate_passed


def passing_phases() -> dict[str, Any]:
    return {
        "normal_restart": {
            "runtime_epoch_changed": True,
            "upstream_source_connection_count": 1,
        },
        "abnormal_restart": {
            "kill": 0,
            "killed_inspect": {"exit_code": 137},
        },
        **{
            f"audio_{mode}": {
                "upstream_source_connection_count": 1,
                "audio_fault": {"video_alive_after_fault": True},
                "normal_and_tail_tasks_present": True,
                "audio_validation": {
                    "all_hashes_match": True,
                    "all_pcm16_16k_mono": True,
                    "all_sample_counts_match": True,
                    "all_runs_mapped": True,
                },
            }
            for mode in ("block", "kill", "backlog")
        },
    }


def passing_validation() -> dict[str, Any]:
    return {
        "all_hashes_match": True,
        "all_probe_ok": True,
        "all_decode_ok": True,
        "no_overlap": True,
        "manifest_clean": True,
        "run_indices_unique": True,
        "spool_segment_target_ok": True,
        "first_sealed_hashes_stable": True,
        "audio_task_validation": {
            "all_hashes_match": True,
            "all_pcm16_16k_mono": True,
            "all_sample_counts_match": True,
            "all_runs_mapped": True,
        },
    }


class ContainerGateTests(unittest.TestCase):
    def test_all_container_conditions_pass(self) -> None:
        self.assertTrue(gate_passed(passing_phases(), passing_validation()))

    def test_audio_process_failure_blocks_gate(self) -> None:
        phases = passing_phases()
        phases["audio_kill"]["audio_fault"]["video_alive_after_fault"] = False
        self.assertFalse(gate_passed(phases, passing_validation()))


if __name__ == "__main__":
    unittest.main()
