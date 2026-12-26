"""The texts in the files for Home Assistant and Node-RED: `python -m tests.client_words` in
prototypes/flexd writes those a file uses into it, from flexd's own (page/text.json). The
files have to say something when flexd is away, so each has its own copy."""

import json
import re
from pathlib import Path

from flexd.words import TEXT

CLIENTS = Path(__file__).parents[1] / "docs/clients"
FILES = [
    p.relative_to(CLIENTS).as_posix()
    for p in sorted(CLIENTS.glob("*/*"))
    if "client_words.py" in p.read_text("utf-8")
]
# the texts, and what stands before and after them
YAML = re.compile(r"(?<=\n  words:\n)(?:    .*\n)+")
SCRIPT = re.compile(r"(?<=const WORDS = ).*?(?=;\nconst t = )", re.S)


def shown(name: str) -> str:
    """What uses the texts, without them."""
    text = (CLIENTS / name).read_text("utf-8")
    if name.endswith(".yaml"):
        return YAML.sub("", text)
    return "\n".join(SCRIPT.sub("", n.get("func", "")) for n in json.loads(text))


def used(name: str) -> list[str]:
    """In the order of the source."""
    text = shown(name)
    found = re.findall(r"\bt\.(\w+)" if name.endswith(".yaml") else r"\bt\(.*?\)", text)
    if name.endswith(
        ".json"
    ):  # t("minutes", ...), t(delay % 60 ? "hours" : "full_hours", ...)
        found = re.findall(r'"(\w+)"', " ".join(found))
    if unknown := {*found} - TEXT["en"].keys() - {"get", "program_"}:
        raise ValueError(f"{name} asks for {unknown}, which flexd does not have")
    if "program_" in text:
        found += [k for k in TEXT["en"] if k.startswith("program_")]
    return [k for k in TEXT["en"] if k in found]


def written(name: str) -> str:
    """The file with the texts as they are now."""
    keys, text = used(name), (CLIENTS / name).read_text("utf-8")
    both = {language: {k: said[k] for k in keys} for language, said in TEXT.items()}
    block = json.dumps(both, indent=2, ensure_ascii=False)
    if name.endswith(".yaml"):  # JSON is YAML
        block = re.sub("^", "    ", block, flags=re.M) + "\n"
        return YAML.sub(lambda _: block, text, count=1)
    flow = json.loads(text)
    for node in flow:
        if "func" in node:
            node["func"] = SCRIPT.sub(lambda _: block, node["func"], count=1)
    return json.dumps(flow, indent=1, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    for file in FILES:
        (CLIENTS / file).write_text(written(file), "utf-8", newline="\n")
