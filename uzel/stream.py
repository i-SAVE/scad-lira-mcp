"""Incrementally decode SCAD geometry and optional groups with the stdlib JSON decoder."""
from json import JSONDecoder, JSONDecodeError

from .mesh import MAX_OBJECTS


class Cursor:
    def __init__(self, stream):
        self.stream = stream
        self.decoder = JSONDecoder()
        self.buffer = ""
        self.pos = 0

    def fill(self):
        chunk = self.stream.read(128 * 1024)
        self.buffer = self.buffer[self.pos:] + chunk
        self.pos = 0
        return bool(chunk)

    def peek(self):
        while True:
            while self.pos < len(self.buffer):
                c = self.buffer[self.pos]
                if c not in " \t\r\n":
                    return c
                self.pos += 1
            if not self.fill():
                return ""

    def expect(self, token):
        if self.peek() != token:
            raise ValueError("Нарушена структура JSON. Проверьте полноту снимка.")
        self.pos += 1

    def value(self):
        if not self.peek():
            raise ValueError("Снимок прерван.")
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.pos)
            except JSONDecodeError:
                if len(self.buffer) - self.pos > 4_000_000 or not self.fill():
                    raise ValueError("Некорректная или слишком длинная запись в JSON.") from None
                continue
            # A number can straddle the buffer boundary even if raw_decode succeeded.
            if isinstance(value, (int, float)) and end + 4 >= len(self.buffer) and self.fill():
                continue
            self.pos = end
            return value

    def array(self):
        self.expect("[")
        if self.peek() != "]":
            while True:
                yield self.value()
                if self.peek() == "]":
                    break
                self.expect(",")
        self.expect("]")

    def selection(self):
        self.expect("{")
        result = {}
        for field in ("nodes", "elements"):
            if self.value() != field:
                raise ValueError("Нарушена структура выделения SCAD++.")
            self.expect(":")
            bucket = result[field] = []
            for value in self.array():
                if len(bucket) >= MAX_OBJECTS or type(value) is not int or not 1 <= value <= MAX_OBJECTS:
                    raise ValueError("Неверный номер в выделении SCAD++.")
                bucket.append(value)
            self.expect("," if field == "nodes" else "}")
        return result

    def snapshot(self):
        self.expect("{")
        seen = set()
        while True:
            name = self.value()
            if not isinstance(name, str) or name in seen:
                raise ValueError("Некорректное или повторное поле JSON.")
            seen.add(name)
            self.expect(":")
            if name == "selection":
                yield name, self.selection()
            elif name in ("nodes", "elements", "groups"):
                yield name, self.array()
            else:
                yield name, self.value()
            if self.peek() == "}":
                break
            self.expect(",")
        self.expect("}")
        if self.peek() or not {"nodes", "elements"} <= seen:
            raise ValueError("Проверьте конец снимка и наличие обеих таблиц.")
