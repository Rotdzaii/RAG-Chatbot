"""Bounded, single-pass recovery of positioned program tables in text PDFs."""
from dataclasses import dataclass
from math import isfinite
import re

from rag.program_fields import field_label, valid_field_row


# Keep only one page's small text fragments. Large, rotated or complex pages
# still get the native parser's text, without an additional extraction pass.
MAX_FRAGMENTS = 384
MAX_CHARACTERS = 12_000


@dataclass(frozen=True, slots=True)
class _Cell:
    order: int
    text: str
    x: float
    y: float


def _rows(cells: list[_Cell]) -> list[list[_Cell]]:
    rows = []
    for cell in sorted(cells, key=lambda c: -c.y):
        if not rows or rows[-1][0].y - cell.y > 2:
            rows.append([])
        rows[-1].append(cell)
    for row in rows:
        row.sort(key=lambda c: c.x)
    return rows


def _aligned(first, second):
    # Avoid jumping between sections or adjacent columns. Distances in pt.
    return (2 < first[0].y - second[0].y <= 42 and len(first) == len(second)
            and all(abs(a.x - b.x) <= 12 for a, b in zip(first, second))
            and all(b.x - a.x > 24 for row in (first, second) for a, b in zip(row, row[1:])))


def _program_table(rows):
    """Accept one unambiguous horizontal table or vertical key/value block."""
    for i, row in enumerate(rows[:-1]):
        if not 2 <= len(row) <= 4 or not field_label(row[0].text):
            continue
        labels = [c.text for c in row]
        if all(field_label(s) for s in labels):
            end = i + 1
            while end < len(rows) and _aligned(rows[end - 1], rows[end]):
                if not valid_field_row(labels, [c.text for c in rows[end]]):
                    break
                end += 1
            if end > i + 1:
                yield rows[i:end]
        elif len(row) == 2:
            if i and _aligned(rows[i - 1], row) and field_label(rows[i - 1][0].text):
                continue
            end = i + 1
            while (end < len(rows) and _aligned(rows[end - 1], rows[end])
                   and field_label(rows[end][0].text)):
                end += 1
            block = rows[i:end]
            if valid_field_row([a.text for a, b in block], [b.text for a, b in block]):
                yield block


class PageLayout:
    def __init__(self):
        self.cells: list[_Cell] = []
        self.characters = 0
        self.disabled = False

    def visit(self, text, cm, tm, font, size):
        if self.disabled or not text:
            return
        if len(text) > MAX_CHARACTERS - self.characters or len(self.cells) >= MAX_FRAGMENTS:
            self.disabled = True
            self.cells.clear()
            return
        self.characters += len(text)
        value = text.strip()
        if not value:
            return
        # Transform the baseline origin from text space into page space.
        if (cm[1] or cm[2] or tm[1] or tm[2] or cm[0] * tm[0] <= 0 or cm[3] * tm[3] <= 0):
            self.disabled = True
            self.cells.clear()
            return
        x = tm[4] * cm[0] + cm[4]
        y = tm[5] * cm[3] + cm[5]
        if not isfinite(x) or not isfinite(y):
            self.disabled = True
            self.cells.clear()
            return
        self.cells.append(_Cell(len(self.cells), value, x, y))

    def restore(self, text: str) -> str:
        if self.disabled or len(text) > MAX_CHARACTERS or len(self.cells) < 4:
            return text
        for block in _program_table(_rows(self.cells)):
            cells = sorted((c for row in block for c in row), key=lambda c: c.order)
            # No intervening heading or unrelated fragment may be moved.
            if cells[-1].order - cells[0].order + 1 != len(cells):
                continue
            if len(cells) > 32 or any("\n" in c.text for c in cells):
                continue
            original = r"\s*".join(re.escape(c.text) for c in cells)
            pattern = re.compile(r"(?m)^[ \t]*" + original + r"[ \t]*$")
            found = pattern.search(text)
            if not found or pattern.search(text, found.end()):
                continue
            table = "\n".join("\t".join(c.text for c in row) for row in block)
            text = text[:found.start()] + table + text[found.end():]
        return text
