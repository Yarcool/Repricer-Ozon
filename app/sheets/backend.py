"""Thin storage interface over Google Sheets so reader/writer are testable without Google."""

from __future__ import annotations

from typing import Any, Protocol


class SheetBackend(Protocol):
    def read(self, title: str) -> list[list[Any]]: ...

    def append(self, title: str, rows: list[list[Any]]) -> None: ...

    def update(self, title: str, cells: list[tuple[int, int, Any]]) -> None:
        """cells: (row_index_0based, col_index_0based, value)."""


class GspreadBackend:
    def __init__(self, spreadsheet):
        self.ss = spreadsheet
        self._ws: dict[str, Any] = {}

    def _get(self, title: str):
        if title not in self._ws:
            self._ws[title] = self.ss.worksheet(title)
        return self._ws[title]

    def read(self, title: str) -> list[list[Any]]:
        return self._get(title).get_values(value_render_option="UNFORMATTED_VALUE")

    def append(self, title: str, rows: list[list[Any]]) -> None:
        if rows:
            self._get(title).append_rows(rows, value_input_option="USER_ENTERED", table_range="A1")

    def update(self, title: str, cells: list[tuple[int, int, Any]]) -> None:
        if not cells:
            return
        from gspread.utils import rowcol_to_a1

        ws = self._get(title)
        data = [{"range": rowcol_to_a1(r + 1, c + 1), "values": [[v]]} for r, c, v in cells]
        ws.batch_update(data, value_input_option="USER_ENTERED")


class MemoryBackend:
    """In-memory sheet store for tests and offline dry-runs."""

    def __init__(self, data: dict[str, list[list[Any]]] | None = None):
        self.data: dict[str, list[list[Any]]] = data or {}

    def read(self, title: str) -> list[list[Any]]:
        return [list(r) for r in self.data.get(title, [])]

    def append(self, title: str, rows: list[list[Any]]) -> None:
        self.data.setdefault(title, []).extend([list(r) for r in rows])

    def update(self, title: str, cells: list[tuple[int, int, Any]]) -> None:
        sheet = self.data.setdefault(title, [])
        for r, c, v in cells:
            while len(sheet) <= r:
                sheet.append([])
            row = sheet[r]
            while len(row) <= c:
                row.append("")
            row[c] = v
