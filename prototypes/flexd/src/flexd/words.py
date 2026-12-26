"""What flexd says to the people of the house, in their language: the texts of the page
(page/text.json), so that a phone and the page call the same thing the same.

In English a program and a machine without a name keep their ids: clients have always got
them like that.
"""

import json
import re
from datetime import datetime
from importlib.resources import files
from typing import Literal

# the name flexd gives a program that only a meter has seen: 135min-1300wh, and --2 for the
# second one like that
MADE_UP = r"(\d+)min-(\d+)wh(?:--(\d+))?"
Language = Literal["en", "de"]
TEXT: dict[str, dict[str, str]] = json.loads(
    files("flexd").joinpath("page/text.json").read_text("utf-8")
)


class Words:
    def __init__(self, language: Language = "en"):
        self.language, self._text = language, TEXT[language]

    def __call__(self, key: str, *values: object) -> str:
        return self._text[key].format(*values)

    def at(self, then: datetime, now: datetime) -> str:
        """The time of day, with the weekday when it is not today. Both on one clock."""
        said = self("at", f"{then:%H:%M}")
        if then.date() == now.date():
            return said
        return f"{self('weekdays').split()[then.weekday()]} {said}"

    def program(self, name: str) -> str:
        if self.language == "en":
            return name
        if made_up := re.fullmatch(MADE_UP, name):
            minutes, wh, nth = made_up.groups()
            energy = f"{int(wh) / 1000:g}".replace(".", ",")
            said = self("nameless", self.lasts(int(minutes)), self("kwh", energy))
            return f"{said} ({nth})" if nth else said
        return self._text.get(f"program_{name}", name)

    def lasts(self, minutes: int) -> str:
        if minutes < 60:
            return self("minutes", minutes)
        return self("hours" if minutes % 60 else "full_hours", *divmod(minutes, 60))

    def machine(self, kind: str | None, name: str, is_only: bool) -> str:
        """One without a name of its own. `name`: its id."""
        if self.language == "en" or kind is None:
            return name
        return self(kind) if is_only else f"{self(kind)} ({name})"

    def load(self, kind: str | None) -> str:
        """What is in a machine when nobody has said it."""
        return self._text.get(f"load_{kind}", self("washing"))

    def problem(self, problem: dict) -> str:
        """What is wrong and what to do."""
        return " ".join(self(f"{part}_{problem['code']}") for part in ("text", "fix"))
