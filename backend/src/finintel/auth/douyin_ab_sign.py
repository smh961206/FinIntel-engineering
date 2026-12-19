"""Pure-Python ``a_bogus`` signer used by the Douyin live adapter.

The algorithm is adapted from ``ihmily/DouyinLiveRecorder``, file
``src/ab_sign.py`` (MIT, Copyright (c) 2025 Hmily). The audited upstream file at
``add187f8d8c7ff7d231fcbee45cbb4f1ed247d3a`` and
``f731dd283fa3035695d809e9829a56c90ac959af`` has SHA-256
``3bae4e46e405206357107c15a516f305c635de2b49dff145d41643d5e8e8ad68``.
See ``THIRD_PARTY_NOTICES.md``.

Local changes:
- use ``cryptography``'s maintained SM3 implementation;
- provide typed, composable helpers and an injectable timestamp for tests;
- keep the function free of filesystem, network, shell, or dynamic execution.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Literal

from cryptography.hazmat.primitives import hashes

EncodingTable = Literal["s0", "s1", "s2", "s3", "s4"]

_ENCODING_TABLES: dict[EncodingTable, str] = {
    "s0": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=",
    "s1": "Dkdpgh4ZKsQB80/Mfvw36XI1R25+WUAlEi7NLboqYTOPuzmFjJnryx9HVGcaStCe=",
    "s2": "Dkdpgh4ZKsQB80/Mfvw36XI1R25-WUAlEi7NLboqYTOPuzmFjJnryx9HVGcaStCe=",
    "s3": "ckdp1h4ZKsUB80/Mfvw36XIgR25+WQAlEi7NLboqYTOPuzmFjJnryx9HVGDaStCe",
    "s4": "Dkdpgh2ZmsQB80/MfvV36XI1R45-WUAlEixNLwoqYTOPuzKFjJnry79HbGcaStCe",
}

_WINDOW_ENV = "1920|1080|1920|1040|0|30|0|0|1872|92|1920|1040|1857|92|1|24|Win32"


def _sm3(value: bytes) -> bytes:
    digest = hashes.Hash(hashes.SM3())
    digest.update(value)
    return digest.finalize()


def _rc4_encrypt(plaintext: str, key: str) -> str:
    state = list(range(256))
    j = 0
    for index in range(256):
        j = (j + state[index] + ord(key[index % len(key)])) % 256
        state[index], state[j] = state[j], state[index]

    result: list[str] = []
    index = 0
    j = 0
    for character in plaintext:
        index = (index + 1) % 256
        j = (j + state[index]) % 256
        state[index], state[j] = state[j], state[index]
        stream_byte = state[(state[index] + state[j]) % 256]
        result.append(chr(stream_byte ^ ord(character)))
    return "".join(result)


def _get_long_int(round_number: int, value: str) -> int:
    offset = round_number * 3
    first = ord(value[offset]) if offset < len(value) else 0
    second = ord(value[offset + 1]) if offset + 1 < len(value) else 0
    third = ord(value[offset + 2]) if offset + 2 < len(value) else 0
    return (first << 16) | (second << 8) | third


def _result_encrypt(value: str, table_name: EncodingTable) -> str:
    masks = (16515072, 258048, 4032, 63)
    shifts = (18, 12, 6, 0)
    table = _ENCODING_TABLES[table_name]
    result: list[str] = []
    round_number = 0
    combined = _get_long_int(round_number, value)
    total_chars = math.ceil(len(value) / 3 * 4)
    for index in range(total_chars):
        if index // 4 != round_number:
            round_number += 1
            combined = _get_long_int(round_number, value)
        position = index % 4
        char_index = (combined & masks[position]) >> shifts[position]
        result.append(table[char_index])
    return "".join(result)


def _generate_random_prefix() -> str:
    random_values = (0.123456789, 0.987654321, 0.555555555)

    def merge(random_number: int, options: tuple[int, int]) -> list[int]:
        low = random_number & 255
        high = (random_number >> 8) & 255
        return [
            (low & 170) | (options[0] & 85),
            (low & 85) | (options[0] & 170),
            (high & 170) | (options[1] & 85),
            (high & 85) | (options[1] & 170),
        ]

    random_bytes = [
        *merge(int(random_values[0] * 10000), (3, 45)),
        *merge(int(random_values[1] * 10000), (1, 0)),
        *merge(int(random_values[2] * 10000), (1, 5)),
    ]
    return "".join(chr(value) for value in random_bytes)


def _split_to_bytes(value: int) -> list[int]:
    return [
        (value >> 24) & 255,
        (value >> 16) & 255,
        (value >> 8) & 255,
        value & 255,
    ]


def _generate_rc4_body(
    query: str,
    user_agent: str,
    *,
    start_time_ms: int,
    suffix: str = "cus",
    arguments: Sequence[int] = (0, 1, 14),
) -> str:
    query_hash = _sm3(_sm3((query + suffix).encode()))
    suffix_hash = _sm3(_sm3(suffix.encode()))
    user_agent_key = "\x00\x01\x0e"
    user_agent_hash = _sm3(_result_encrypt(_rc4_encrypt(user_agent, user_agent_key), "s3").encode())

    page_id = 110624
    aid = 6383
    end_time_ms = start_time_ms + 100
    page_id_bytes = _split_to_bytes(page_id)
    start_time_bytes = _split_to_bytes(start_time_ms)
    end_time_bytes = _split_to_bytes(end_time_ms)
    arg0_bytes = _split_to_bytes(arguments[0])
    arg1_bytes = _split_to_bytes(arguments[1])
    arg2_bytes = _split_to_bytes(arguments[2])
    environment = [ord(character) for character in _WINDOW_ENV]

    values: dict[int, int] = {
        8: 3,
        18: 44,
        20: start_time_bytes[0],
        21: start_time_bytes[1],
        22: start_time_bytes[2],
        23: start_time_bytes[3],
        24: (start_time_ms // 256 // 256 // 256 // 256) & 255,
        25: (start_time_ms // 256 // 256 // 256 // 256 // 256) & 255,
        26: arg0_bytes[0],
        27: arg0_bytes[1],
        28: arg0_bytes[2],
        29: arg0_bytes[3],
        30: (arguments[1] // 256) & 255,
        31: arguments[1] % 256,
        32: arg1_bytes[0],
        33: arg1_bytes[1],
        34: arg2_bytes[0],
        35: arg2_bytes[1],
        36: arg2_bytes[2],
        37: arg2_bytes[3],
        38: query_hash[21],
        39: query_hash[22],
        40: suffix_hash[21],
        41: suffix_hash[22],
        42: user_agent_hash[23],
        43: user_agent_hash[24],
        44: end_time_bytes[0],
        45: end_time_bytes[1],
        46: end_time_bytes[2],
        47: end_time_bytes[3],
        48: 3,
        49: (end_time_ms // 256 // 256 // 256 // 256) & 255,
        50: (end_time_ms // 256 // 256 // 256 // 256 // 256) & 255,
        51: page_id,
        52: page_id_bytes[0],
        53: page_id_bytes[1],
        54: page_id_bytes[2],
        55: page_id_bytes[3],
        56: aid,
        57: aid & 255,
        58: (aid >> 8) & 255,
        59: (aid >> 16) & 255,
        60: (aid >> 24) & 255,
        64: len(environment),
        65: len(environment) & 255,
        66: (len(environment) >> 8) & 255,
        69: 0,
        70: 0,
        71: 0,
    }
    values[72] = (
        values[18]
        ^ values[20]
        ^ values[26]
        ^ values[30]
        ^ values[38]
        ^ values[40]
        ^ values[42]
        ^ values[21]
        ^ values[27]
        ^ values[31]
        ^ values[35]
        ^ values[39]
        ^ values[41]
        ^ values[43]
        ^ values[22]
        ^ values[28]
        ^ values[32]
        ^ values[36]
        ^ values[23]
        ^ values[29]
        ^ values[33]
        ^ values[37]
        ^ values[44]
        ^ values[45]
        ^ values[46]
        ^ values[47]
        ^ values[48]
        ^ values[49]
        ^ values[50]
        ^ values[24]
        ^ values[25]
        ^ values[52]
        ^ values[53]
        ^ values[54]
        ^ values[55]
        ^ values[57]
        ^ values[58]
        ^ values[59]
        ^ values[60]
        ^ values[65]
        ^ values[66]
        ^ values[70]
        ^ values[71]
    )
    body = [
        values[index]
        for index in (
            18,
            20,
            52,
            26,
            30,
            34,
            58,
            38,
            40,
            53,
            42,
            21,
            27,
            54,
            55,
            31,
            35,
            57,
            39,
            41,
            43,
            22,
            28,
            32,
            60,
            36,
            23,
            29,
            33,
            37,
            44,
            45,
            59,
            46,
            47,
            48,
            49,
            50,
            24,
            25,
            65,
            66,
            70,
            71,
        )
    ]
    body.extend(environment)
    body.append(values[72])
    return _rc4_encrypt("".join(chr(value) for value in body), "y")


def a_bogus_sign(
    query: str,
    user_agent: str,
    *,
    timestamp_ms: int | None = None,
) -> str:
    """Return a short-lived ``a_bogus`` signature for a signed query string."""

    if not query or not user_agent:
        raise ValueError("a_bogus query and user agent must not be empty")
    start_time_ms = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    body = _generate_rc4_body(query, user_agent, start_time_ms=start_time_ms)
    return _result_encrypt(_generate_random_prefix() + body, "s4") + "="
