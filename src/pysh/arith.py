"""Shell arithmetic $(( )) as in dash: signed 64-bit integers and C operators.

No ++/-- and no comma operator (dash has neither). && || and ?: only evaluate what they
need, so assignments on the skipped side do not happen.
"""

from __future__ import annotations

import re

from .expand import ExpansionError

INT_MIN, INT_MAX = -(2**63), 2**63 - 1


def _wrap(v: int) -> int:
    v &= 0xFFFFFFFFFFFFFFFF
    return v - (1 << 64) if v >> 63 else v


_TOKEN = re.compile(r"""
    \s*(?:
      (?P<num>0[xX][0-9a-fA-F]+|\d+)
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    | (?P<op><<=|>>=|&&|\|\||<<|>>|<=|>=|==|!=|\*=|/=|%=|\+=|-=|&=|\^=|\|=|[-+*/%<>&|^!~?:=()])
    )""", re.VERBOSE)

BINARY = {
    "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6,
    "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10,
}
ASSIGN = {"=", "*=", "/=", "%=", "+=", "-=", "<<=", ">>=", "&=", "^=", "|="}


def parse_number(text: str, expr: str) -> int:
    t = text.strip()
    try:
        if re.fullmatch(r"[-+]?0[xX][0-9a-fA-F]+", t):
            v = int(t, 16)
        elif re.fullmatch(r"[-+]?0[0-7]*", t):
            v = int(t, 8) if t.lstrip("+-") not in ("0", "") else 0
        elif re.fullmatch(r"[-+]?[1-9][0-9]*", t):
            v = int(t)
        else:
            raise ValueError
    except ValueError:
        raise ExpansionError(f"arithmetic expression: expecting primary: \"{expr}\"") from None
    return _wrap(v)


class _Arith:
    def __init__(self, expr: str, shell):
        self.expr = expr
        self.sh = shell
        self.toks = []
        pos = 0
        while pos < len(expr):
            if expr[pos:].strip() == "":
                break
            m = _TOKEN.match(expr, pos)
            if not m:
                self.fail("expecting primary")
            kind = m.lastgroup
            self.toks.append((kind, m.group(kind)))
            pos = m.end()
        self.toks.append(("eof", ""))
        self.i = 0

    def fail(self, what: str):
        raise ExpansionError(f'arithmetic expression: {what}: "{self.expr}"')

    def peek(self):
        return self.toks[self.i]

    def take(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def run(self) -> int:
        if self.peek()[0] == "eof":
            return 0
        v = self.assign(True)
        if self.peek()[0] != "eof":
            self.fail("expecting EOF")
        return v

    # each method takes `live`: False while parsing a branch that must not run

    def assign(self, live: bool) -> int:
        kind, val = self.peek()
        if kind == "name" and self.toks[self.i + 1][1] in ASSIGN:
            name = val
            self.i += 1
            op = self.take()[1]
            rhs = self.assign(live)
            if not live:
                return 0
            if op == "=":
                result = rhs
            else:
                result = self.binop(op[:-1], self.var(name), rhs)
            self.sh.set_var(name, str(result))
            return result
        return self.ternary(live)

    def ternary(self, live: bool) -> int:
        cond = self.binary(1, live)
        if self.peek()[1] != "?":
            return cond
        self.take()
        a = self.assign(live and cond != 0)
        if self.take()[1] != ":":
            self.fail("expecting ':'")
        b = self.assign(live and cond == 0)
        return a if cond else b

    def binary(self, min_prec: int, live: bool) -> int:
        left = self.unary(live)
        while True:
            kind, op = self.peek()
            prec = BINARY.get(op) if kind == "op" else None
            if prec is None or prec < min_prec:
                return left
            self.take()
            if op == "&&":
                right = self.binary(prec + 1, live and left != 0)
                left = int(left != 0 and right != 0)
            elif op == "||":
                right = self.binary(prec + 1, live and left == 0)
                left = int(left != 0 or right != 0)
            else:
                right = self.binary(prec + 1, live)
                left = self.binop(op, left, right) if live else 0

    def binop(self, op: str, a: int, b: int) -> int:
        if op in ("/", "%"):
            if b == 0:
                raise ExpansionError("arithmetic expression: division by zero")
            if a == INT_MIN and b == -1:
                return _wrap(-a) if op == "/" else 0
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q
            return q if op == "/" else a - q * b
        if op == "+":
            return _wrap(a + b)
        if op == "-":
            return _wrap(a - b)
        if op == "*":
            return _wrap(a * b)
        if op == "<<":
            return _wrap(a << (b & 63))
        if op == ">>":
            return a >> (b & 63)
        if op == "&":
            return a & b
        if op == "|":
            return a | b
        if op == "^":
            return a ^ b
        return int({"==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b,
                    ">=": a >= b}[op])

    def unary(self, live: bool) -> int:
        kind, op = self.peek()
        if kind == "op" and op in "-+!~" and len(op) == 1:
            self.take()
            v = self.unary(live)
            return {"-": _wrap(-v), "+": v, "!": int(v == 0), "~": ~v}[op]
        return self.primary(live)

    def primary(self, live: bool) -> int:
        kind, val = self.take()
        if kind == "num":
            return parse_number(val, self.expr)
        if kind == "name":
            return self.var(val) if live else 0
        if kind == "op" and val == "(":
            v = self.assign(live)
            if self.take()[1] != ")":
                self.fail("expecting ')'")
            return v
        self.fail("expecting primary")

    def var(self, name: str) -> int:
        v = self.sh.get_var(name)
        if v is None or v == "":
            return 0
        return parse_number(v, self.expr)


def evaluate(expr: str, shell) -> int:
    return _Arith(expr, shell).run()
