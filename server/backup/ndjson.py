"""备份行编解码:一行一 JSON 对象;BLOB 包装为 {"__b64__": base64}。"""
from __future__ import annotations

import base64
import json
import sqlite3


def encode_row(row: "sqlite3.Row | dict") -> str:
    if isinstance(row, sqlite3.Row):
        row = {k: row[k] for k in row.keys()}
    out = {}
    for k, v in row.items():
        if isinstance(v, (bytes, bytearray, memoryview)):
            out[k] = {"__b64__": base64.b64encode(bytes(v)).decode("ascii")}
        else:
            out[k] = v
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def decode_row(line: str) -> dict:
    obj = json.loads(line)
    for k, v in obj.items():
        if isinstance(v, dict) and set(v.keys()) == {"__b64__"}:
            obj[k] = base64.b64decode(v["__b64__"])
    return obj
