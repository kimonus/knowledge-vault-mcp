"""Redaction for diagnostic text that will be published. Exact known secrets first, then patterns."""

import json
import re
from pathlib import Path

PATTERNS = [
    (re.compile(r"\x1b\[[0-9;]*[A-Za-z]"), ""),
    (re.compile(r"eyJ[A-Za-z0-9_-]{6,}(\.[A-Za-z0-9_-]+){1,4}"), "<jwt>"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"\b(sk|rt|sess)-[A-Za-z0-9_-]{8,}"), "<key>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"(postgresql(\+\w+)?://)[^\s\"']+"), r"\1<redacted>"),
    (re.compile(r"/home/(?!lab\b)[^/\s\"']+"), "/home/<user>"),
]


class Sanitizer:
    def __init__(self):
        self.secrets = set()

    def add(self, *values):
        self.secrets.update(v for v in values if isinstance(v, str) and len(v) >= 12)

    def add_json_file(self, path):
        def walk(node):
            if isinstance(node, dict):
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
            else:
                self.add(node)

        walk(json.loads(Path(path).read_text()))

    def text(self, value):
        for secret in sorted(self.secrets, key=len, reverse=True):
            value = value.replace(secret, "<secret>")
        for pattern, replacement in PATTERNS:
            value = pattern.sub(replacement, value)
        return value

    def data(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {key: self.data(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.data(item) for item in value]
        return value
