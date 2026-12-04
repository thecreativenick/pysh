"""Word expansion (XCU 2.6): tilde, parameters, command substitution, arithmetic, field
splitting and quote removal. Pathname expansion (globbing) is not done yet, as with set -f.

Expansion first turns a word into a stream of pieces that remember where each character came
from, then splits that stream into fields:
    ("t", text, quoted, splittable)   characters
    ("q",)                            a quoted empty string: the field exists even if empty
    ("brk", hard)                     a field boundary from "$@" (hard) or $@ / $* (soft)
"""

from __future__ import annotations

import re

from .parser import DQ, Arith, CmdSub, Lit, Param, Quoted, Word


class ExpansionError(Exception):
    """An error that makes a non-interactive shell exit with status 2."""

    def __init__(self, msg: str, status: int = 2):
        super().__init__(msg)
        self.status = status


DEFAULT_IFS = " \t\n"


class Expander:
    def __init__(self, shell):
        self.sh = shell

    # parameter values

    def ifs(self) -> str:
        v = self.sh.get_var("IFS")
        return DEFAULT_IFS if v is None else v

    def param_value(self, name: str) -> str | None:
        sh = self.sh
        if name.isdigit():
            n = int(name)
            if n == 0:
                return sh.script_name
            return sh.positional[n - 1] if n <= len(sh.positional) else None
        if name == "#":
            return str(len(sh.positional))
        if name == "?":
            return str(sh.status)
        if name == "$":
            return str(sh.pid)
        if name == "!":
            return None
        if name == "-":
            return ""
        if name in ("@", "*"):
            return " ".join(sh.positional) if sh.positional else None
        return sh.get_var(name)

    # pieces

    def pieces(self, parts, in_dq: bool, in_param_arg: bool = False) -> list:
        out = []
        for p in parts:
            if isinstance(p, Lit):
                out.append(("t", p.text, in_dq, in_param_arg and not in_dq))
            elif isinstance(p, Quoted):
                out.append(("t", p.text, True, False))
                if p.text == "":
                    out.append(("q",))
            elif isinstance(p, DQ):
                inner = self.pieces(p.parts, True)
                # "$@" with no positional parameters makes no field at all
                only_at = p.parts and all(isinstance(x, Param) and x.name == "@" and x.op is None
                                          for x in p.parts)
                if not (only_at and not self.sh.positional):
                    out.append(("q",))
                out.extend(inner)
            elif isinstance(p, Param):
                out.extend(self.param(p, in_dq))
            elif isinstance(p, CmdSub):
                text = self.sh.command_substitution(p.source)
                out.append(("t", text, in_dq, not in_dq))
            elif isinstance(p, Arith):
                expr = self.to_string(p.parts)
                from .arith import evaluate
                out.append(("t", str(evaluate(expr, self.sh)), in_dq, not in_dq))
            else:
                raise TypeError(p)
        return out

    def param(self, p: Param, in_dq: bool) -> list:
        name = p.name
        if p.op == "#len":
            if name in ("@", "*"):
                return [("t", str(len(self.sh.positional)), in_dq, not in_dq)]
            v = self.param_value(name)
            return [("t", str(len(v or "")), in_dq, not in_dq)]
        if name in ("@", "*") and p.op is None:
            return self.positional_pieces(name, in_dq)
        value = self.param_value(name)
        unset = value is None
        null_or_unset = unset or (p.colon and value == "")
        if p.op in ("-", "="):
            if null_or_unset:
                if p.op == "=":
                    if not _is_name(name):
                        raise ExpansionError(f"{name}: bad variable name")
                    text = self.to_string(p.arg, in_dq=in_dq)
                    self.sh.set_var(name, text)
                    return [("t", text, in_dq, not in_dq)]
                return self.pieces(p.arg, in_dq, in_param_arg=True)
        elif p.op == "?":
            if null_or_unset:
                msg = self.to_string(p.arg) if p.arg else (
                    "parameter null or not set" if p.colon else "parameter not set")
                raise ExpansionError(f"{name}: {msg}")
        elif p.op == "+":
            if null_or_unset:
                return []
            return self.pieces(p.arg, in_dq, in_param_arg=True)
        elif p.op in ("%", "%%", "#", "##"):
            v = value or ""
            pat = self.pattern(p.arg, False)  # a pattern even inside double quotes
            value = remove_pattern(v, pat, p.op)
        if value is None:
            return []
        if name in ("@", "*"):
            return self.positional_pieces(name, in_dq)
        return [("t", value, in_dq, not in_dq)]

    def positional_pieces(self, name: str, in_dq: bool) -> list:
        params = self.sh.positional
        if not params:
            return []
        if not in_dq and self.sh.get_var("IFS") == "":
            # with an empty IFS nothing is split, but the gap between two parameters acts
            # like a non-whitespace IFS delimiter (dash): "" "a" gives two fields, while a
            # trailing or lone empty parameter gives none
            out = []
            for i, v in enumerate(params):
                if i:
                    out.append(("brk", True))
                out.append(("t", v, False, False))
            return out
        if name == "*" or not in_dq:
            # "$*", and unquoted $* and $@: joined with the first IFS character (a space if
            # IFS is unset, nothing if IFS is empty); unquoted results are then split
            ifs = self.sh.get_var("IFS")
            sep = " " if ifs is None else ifs[:1]
            return [("t", sep.join(params), in_dq, not in_dq)]
        out = []
        for i, v in enumerate(params):
            if i:
                out.append(("brk", in_dq))
            if in_dq:
                out.append(("q",))
            out.append(("t", v, in_dq, not in_dq))
        return out

    # results

    def to_string(self, parts, in_dq: bool = True) -> str:
        """Expand without field splitting (assignments, here-docs, case words)."""
        out = []
        params = self.sh.positional
        for piece in self.pieces(parts, in_dq):
            if piece[0] == "t":
                out.append(piece[1])
            elif piece[0] == "brk":
                out.append(" " if params else "")
        return "".join(out)

    def fields(self, word: Word) -> list[str]:
        pieces = self.pieces(_tilde(word.parts, self.sh), False)
        return split_fields(pieces, self.ifs())

    def pattern(self, parts, in_dq: bool = False) -> list[tuple[str, bool]]:
        """Expand a pattern word: a list of (char, quoted)."""
        out = []
        for piece in self.pieces(parts, in_dq):
            if piece[0] == "t":
                out.extend((c, piece[2]) for c in piece[1])
        return out


def _is_name(s: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s))


def _tilde(parts, sh) -> list:
    if parts and isinstance(parts[0], Lit) and parts[0].text.startswith("~"):
        text = parts[0].text
        end = text.find("/")
        prefix = text[1:] if end < 0 else text[1:end]
        if prefix == "" and (end >= 0 or len(parts) == 1 or not isinstance(parts[1], Lit)):
            home = sh.get_var("HOME")
            if home is not None:
                rest = "" if end < 0 else text[end:]
                return [Quoted(home)] + ([Lit(rest)] if rest else []) + list(parts[1:])
    return list(parts)


def split_fields(pieces: list, ifs: str) -> list[str]:
    """POSIX field splitting over pieces (XCU 2.6.5)."""
    ws = "".join(c for c in ifs if c in " \t\n")
    fields: list[str] = []
    cur: list[str] = []
    have = False

    def finish(force=False):
        nonlocal cur, have
        if have or cur or force:
            fields.append("".join(cur))
        cur, have = [], False

    # flatten into (char, splittable) with markers kept in order
    flat: list = []
    for p in pieces:
        if p[0] == "t":
            split = p[3] and ifs != ""
            flat.extend((c, split) for c in p[1])
        else:
            flat.append(p)
    i = 0
    n = len(flat)
    while i < n:
        item = flat[i]
        if item[0] == "q" and len(item) == 1:
            have = True
            i += 1
            continue
        if item[0] == "brk":
            finish(force=item[1])
            i += 1
            continue
        ch, split = item
        if not split or ch not in ifs:
            cur.append(ch)
            have = True
            i += 1
            continue
        # a run of IFS characters from expansions
        j = i
        nonws = 0
        while j < n and len(flat[j]) == 2 and flat[j][0] not in ("q", "brk") \
                and flat[j][1] and flat[j][0] in ifs:
            if flat[j][0] not in ws:
                nonws += 1
            j += 1
        if nonws == 0:
            finish()
        else:
            finish(force=True)
            for _ in range(nonws - 1):
                fields.append("")
        i = j
    finish()
    return fields


# shell patterns


def pattern_to_regex(pat: list[tuple[str, bool]]) -> str:
    out = []
    i = 0
    while i < len(pat):
        ch, quoted = pat[i]
        if quoted:
            out.append(re.escape(ch))
        elif ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch == "[":
            j = i + 1
            neg = False
            if j < len(pat) and pat[j][0] in "!^" and not pat[j][1]:
                neg = True
                j += 1
            items = []
            first = True
            closed = False
            while j < len(pat):
                c, q = pat[j]
                if c == "]" and not q and not first:
                    closed = True
                    break
                first = False
                if c == "[" and not q and j + 1 < len(pat) and pat[j + 1][0] == ":":
                    end = "".join(x for x, _ in pat[j:]).find(":]")
                    if end > 0:
                        cls = "".join(x for x, _ in pat[j + 2:j + end])
                        items.append(_CLASSES.get(cls, ""))
                        j += end + 2
                        continue
                if j + 2 < len(pat) and pat[j + 1] == ("-", False) and pat[j + 2][0] != "]":
                    lo, hi = c, pat[j + 2][0]
                    if lo <= hi:
                        items.append(re.escape(lo) + "-" + re.escape(hi))
                    j += 3
                    continue
                items.append(re.escape(c))
                j += 1
            if not closed:
                out.append(re.escape("["))  # no closing ]: a literal [
            else:
                out.append("[" + ("^" if neg else "") + "".join(items) + "]")
                i = j
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


_CLASSES = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z",
            "lower": "a-z", "space": r" \t\n\r\f\v", "blank": r" \t", "punct":
            re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"), "xdigit": "0-9A-Fa-f",
            "cntrl": r"\x00-\x1f\x7f", "print": r"\x20-\x7e", "graph": r"\x21-\x7e"}


def pattern_match(text: str, pat: list[tuple[str, bool]]) -> bool:
    return re.fullmatch(pattern_to_regex(pat), text, re.DOTALL) is not None


def remove_pattern(value: str, pat, op: str) -> str:
    rx = re.compile(pattern_to_regex(pat), re.DOTALL)
    n = len(value)
    if op == "#":  # shortest prefix
        for k in range(0, n + 1):
            if rx.fullmatch(value, 0, k):
                return value[k:]
    elif op == "##":  # longest prefix
        for k in range(n, -1, -1):
            if rx.fullmatch(value, 0, k):
                return value[k:]
    elif op == "%":  # shortest suffix
        for k in range(n, -1, -1):
            if rx.fullmatch(value, k, n):
                return value[:k]
    else:  # "%%" longest suffix
        for k in range(0, n + 1):
            if rx.fullmatch(value, k, n):
                return value[:k]
    return value
