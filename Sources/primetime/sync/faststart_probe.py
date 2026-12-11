"""Port of `Sync/FaststartProbe.swift`: whether an MP4's `moov` box comes before `mdat`.

Walks the top-level boxes with small range reads, typically two or three 16-byte reads (ftyp, maybe free, then moov or
mdat).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from primetime.providers.library_provider import LibraryProvider

_INT64_MAX = 2**63 - 1


class FaststartProbe:
    @dataclass
    class Result:
        #: None when the file ended or was malformed before either box appeared.
        faststart: bool | None
        file_size: int | None = None

    max_boxes = 32

    @staticmethod
    def probe(item_id: str, provider: LibraryProvider) -> FaststartProbe.Result:
        Result = FaststartProbe.Result
        offset = 0
        file_size: int | None = None
        for _ in range(FaststartProbe.max_boxes):
            if file_size is not None and offset >= file_size:
                break
            read = provider.read_bytes(item_id, (offset, offset + 15))
            if file_size is None:
                file_size = read.total_size
            data = bytes(read.data)
            if len(data) < 8:
                break
            size32 = int.from_bytes(data[0:4], "big")
            box_type = data[4:8]
            if box_type == b"moov":
                return Result(faststart=True, file_size=file_size)
            if box_type == b"mdat":
                return Result(faststart=False, file_size=file_size)
            if size32 == 0:
                return Result(faststart=None, file_size=file_size)  # runs to end of file without moov/mdat
            if size32 == 1:
                if len(data) < 16:
                    return Result(faststart=None, file_size=file_size)
                box_size = int.from_bytes(data[8:16], "big")
                if box_size < 16:
                    return Result(faststart=None, file_size=file_size)
            else:
                box_size = size32
                if box_size < 8:
                    return Result(faststart=None, file_size=file_size)
            if not box_size < _INT64_MAX - offset:
                break
            offset += box_size
        return Result(faststart=None, file_size=file_size)
