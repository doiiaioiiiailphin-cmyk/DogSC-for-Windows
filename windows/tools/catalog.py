"""Convert DogSC's typed Swift MCP declarations without invoking a Swift runtime."""

from __future__ import annotations
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "dogsc" / "Sources" / "DogSCAgentProtocol" / "AgentToolCatalog.swift"
DEST = ROOT / "studio" / "catalog.json"


class Reader:
    token = re.compile(r'"(?:\\.|[^"\\])*"|[A-Za-z_][\w]*|-?\d+(?:\.\d+)?|\S')

    def __init__(self, text, names):
        self.names = names
        self.tokens = iter(self.token.findall(text))
        self.head = next(self.tokens, None)

    def take(self, want=None):
        old = self.head
        if not old or want and old != want:
            raise ValueError((old, want))
        self.head = next(self.tokens, None)
        return old

    def fields(self, end=")"):
        out = {}
        while self.head != end:
            k = self.take()
            self.take(":")
            out[k] = self.value()
            if self.head != ",":
                break
            self.take(",")
        self.take(end)
        return out

    def value(self):
        tok = self.take()
        if tok == "[":
            values, props = [], {}
            while self.head != "]":
                key = self.value()
                if self.head == ":":
                    self.take(":")
                    props[key] = self.value()
                else:
                    values.append(key)
                if self.head != ",":
                    break
                self.take(",")
            self.take("]")
            return props or values
        if tok.startswith('"'):
            raw = tok.replace(r"\(markerGuidance)", self.names.get("markerGuidance", ""))
            value = json.loads(raw)
            while self.head == "+":
                self.take("+")
                value += self.names[self.take()]
            return value
        if tok == "false" or tok == "true":
            return tok == "true"
        if tok[0].isdigit():
            return json.loads(tok)
        if tok in self.names:
            return self.names[tok]
        if tok not in (".", "AgentToolSchema"):
            raise ValueError(tok)
        if tok == "AgentToolSchema":
            self.take(".")
        kind = self.take()
        if kind in ("string", "integer", "boolean", "number", "anyObject"):
            return {"type": "object" if kind == "anyObject" else kind}
        self.take("(")
        if kind in ("numberRange", "object"):
            return dict(type="number" if kind == "numberRange" else "object", **self.fields())
        value = self.value()
        self.take(")")
        return {
            "array": dict(type="array", items=value),
            "stringEnum": dict(type="string", enum=value),
            "describedString": dict(type="string", description=value),
        }[kind]


def generate(application=False):
    text = SOURCE.read_text(encoding="utf8")
    titles = SOURCE.with_name("AgentTitleCatalog.swift").read_text(encoding="utf8")
    names = {}
    for item in re.finditer(r"private static let (\w+)[^=\n]*=\s*", text + "\n" + titles):
        key = item.group(1)
        names[key] = Reader(item.string[item.end() :], names).value()
    out = []
    section = text.split("public static let all:")[1].split("public static let applicationMethods")[0]
    section = section.split("public static let applicationTools:")[int(application)]
    if not application:
        entries = re.findall(r"static let (title\w+) = (AgentToolSpec\(.*?\))(?=\n\n|\n\})", titles, re.S)
        if len(entries) != 4:
            raise ValueError("Title tool declarations changed")
        for key, definition in entries:
            section = re.sub(r"\b" + key + r"\b(?=,)", lambda _: definition, section)
    for part in section.split("AgentToolSpec(")[1:]:
        data = Reader(part, names).fields()
        schema = dict(type="object", properties=data.get("properties", {}), required=data.get("required", []))
        out.append(dict(name=data["name"], description=data["description"], inputSchema=schema))
    if len({entry["name"] for entry in out}) != (9 if application else 47):
        raise ValueError("Unexpected upstream tool count")
    return out


if __name__ == "__main__":
    data = generate()
    DEST.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    DEST.with_name("application_tools.json").write_text(
        json.dumps(generate(True), indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(len(data))
