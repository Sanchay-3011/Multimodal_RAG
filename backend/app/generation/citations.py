"""Check citation markers while an answer is streaming."""

import re
from dataclasses import dataclass

# "[3]" or "[1, 2]", and the "【3†source】" form that GPT-OSS models sometimes write.
_NUMBERS = r"\s*([1-9]\d{0,2}(?:\s*,\s*[1-9]\d{0,2})*)\s*"
_MARKER = re.compile(rf"\[{_NUMBERS}\]|【{_NUMBERS}(?:†[^】]*)?】")
_UNFINISHED = re.compile(r"\s*[\[【][^\]】]{0,40}$")
_NUMBER = re.compile(r"\d+")


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Cite:
    number: int


class CitationFilter:
    """Pass text through, but drop markers for passages that were never supplied.

    The first use of each valid number also produces a Cite.
    """

    def __init__(self, passage_count: int) -> None:
        self._count = passage_count
        self._pending = ""
        self.cited: set[int] = set()
        self.rejected: list[int] = []

    def feed(self, piece: str) -> list[Text | Cite]:
        self._pending += piece
        # Hold back a marker that hasn't ended yet, with the space before it.
        unfinished = _UNFINISHED.search(self._pending)
        end = unfinished.start() if unfinished else len(self._pending.rstrip())
        ready, self._pending = self._pending[:end], self._pending[end:]
        return self._convert(ready)

    def finish(self) -> list[Text | Cite]:
        ready, self._pending = self._pending, ""
        return self._convert(ready)

    def _convert(self, text: str) -> list[Text | Cite]:
        output: list[Text | Cite] = []
        position = 0
        for marker in _MARKER.finditer(text):
            before = text[position : marker.start()]
            position = marker.end()
            numbers = [int(number) for number in _NUMBER.findall(marker[1] or marker[2])]
            valid = [number for number in numbers if 1 <= number <= self._count]
            self.rejected += [number for number in numbers if number not in valid]
            shown = "".join(f"[{number}]" for number in valid)
            # Without a marker, the space in front of it has no purpose.
            kept = before + shown if shown else before.rstrip()
            if kept:
                output.append(Text(kept))
            for number in valid:
                if number not in self.cited:
                    self.cited.add(number)
                    output.append(Cite(number))
        if text[position:]:
            output.append(Text(text[position:]))
        return output
