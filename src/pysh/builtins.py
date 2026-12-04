"""Builtins, written to behave like dash's."""

from __future__ import annotations

import re

from .expand import ExpansionError


def _int_arg(sh, cmd: str, s: str) -> int:
    if not re.fullmatch(r"[0-9]+", s):
        raise ExpansionError(f"{cmd}: Illegal number: {s}")
    return int(s)


def b_colon(sh, argv):
    return 0


def b_false(sh, argv):
    return 1


def b_exit(sh, argv):
    from .interp import ExitShell
    status = sh.status if len(argv) < 2 else _int_arg(sh, "exit", argv[1]) & 0xFF
    raise ExitShell(status)


def b_return(sh, argv):
    from .interp import ReturnFromFunction
    status = sh.status if len(argv) < 2 else _int_arg(sh, "return", argv[1]) & 0xFF
    raise ReturnFromFunction(status)


def _loop_ctl(sh, argv, exc):
    n = 1 if len(argv) < 2 else _int_arg(sh, argv[0], argv[1])
    if n == 0:
        raise ExpansionError(f"{argv[0]}: Illegal number: 0")
    if sh.loop_depth == 0:
        return 0
    raise exc(min(n, sh.loop_depth))


def b_break(sh, argv):
    from .interp import BreakLoop
    return _loop_ctl(sh, argv, BreakLoop)


def b_continue(sh, argv):
    from .interp import ContinueLoop
    return _loop_ctl(sh, argv, ContinueLoop)


def b_set(sh, argv):
    args = argv[1:]
    if args and args[0] == "--":
        sh.positional = args[1:]
        return 0
    if not args:
        for k in sorted(sh.vars):
            sh.out.append(f"{k}={_quote(sh.vars[k])}\n")
        return 0
    if args[0].startswith(("-", "+")) and args[0] not in ("-", "+"):
        raise ExpansionError(f"set: options are not supported yet: {args[0]}")
    sh.positional = args[1:] if args[0] in ("-", "+") else args
    return 0


def _quote(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


def b_shift(sh, argv):
    n = 1 if len(argv) < 2 else _int_arg(sh, "shift", argv[1])
    if n > len(sh.positional):
        raise ExpansionError("shift: can't shift that many")
    sh.positional = sh.positional[n:]
    return 0


def b_unset(sh, argv):
    funcs = False
    names = argv[1:]
    if names and names[0] in ("-f", "-v"):
        funcs = names[0] == "-f"
        names = names[1:]
    for n in names:
        if funcs:
            sh.funcs.pop(n, None)
        else:
            sh.unset_var(n)
    return 0


def b_export(sh, argv):
    for a in argv[1:]:
        name, eq, value = a.partition("=")
        if eq:
            sh.set_var(name, value)
        sh.exported.add(name)
    return 0


def b_local(sh, argv):
    if not sh.locals_stack:
        raise ExpansionError("local: not in a function")
    frame = sh.locals_stack[-1]
    for a in argv[1:]:
        name, eq, value = a.partition("=")
        if name not in frame:
            frame[name] = sh.get_var(name)
        if eq:
            sh.set_var(name, value)
    return 0


def b_eval(sh, argv):
    from .parser import ShellSyntaxError, parse
    src = " ".join(argv[1:])
    try:
        tree = parse(src)
    except ShellSyntaxError as e:
        raise ExpansionError(str(e)) from None
    sh.status = 0
    return sh.exec_seq(tree)


# echo (dash: only -n, and backslash escapes are always on)


def b_echo(sh, argv):
    args = argv[1:]
    newline = True
    if args and args[0] == "-n":
        newline = False
        args = args[1:]
    out = []
    for i, a in enumerate(args):
        text, stop = _escapes(a, echo=True)
        out.append(text)
        if stop:
            sh.out.append(" ".join(out))
            return 0
        if i < len(args) - 1:
            out.append(" ")
    sh.out.append("".join(out) + ("\n" if newline else ""))
    return 0


def _escapes(s: str, echo: bool) -> tuple[str, bool]:
    """Backslash escapes for echo and printf %b. Returns (text, stop) where stop is \\c."""
    out = []
    i = 0
    simple = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
              "\\": "\\"}
    while i < len(s):
        ch = s[i]
        if ch != "\\" or i + 1 >= len(s):
            out.append(ch)
            i += 1
            continue
        nxt = s[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt == "c":
            return "".join(out), True
        elif nxt == "0":
            j = i + 2
            digits = ""
            while j < len(s) and len(digits) < 3 and s[j] in "01234567":
                digits += s[j]
                j += 1
            out.append(chr(int(digits or "0", 8) & 0xFF))
            i = j
        else:
            out.append("\\")
            i += 1
    return "".join(out), False


# printf


_CONV = re.compile(r"%([-+ #0]*)(\*|\d+)?(?:\.(\*|\d*))?([diouxXcsb%])")


def _printf_number(sh, s: str, errors: list) -> int:
    t = s
    if t[:1] in ("'", '"') and len(t) >= 2:
        return ord(t[1])
    if t == "":
        return 0
    m = re.match(r"\s*([-+]?)(0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)", t)
    if not m:
        sh.error(f"printf: {s}: expected numeric value")
        errors.append(1)
        return 0
    body = m.group(2)
    v = int(body, 16) if body[:2].lower() == "0x" else int(body, 8) if body.startswith("0") \
        else int(body)
    if m.group(1) == "-":
        v = -v
    if m.end() != len(t):
        sh.error(f"printf: {s}: not completely converted")
        errors.append(1)
    return v


def _printf_escapes(fmt: str) -> str:
    """Escapes in the format string itself (\\NNN is octal here, not \\0NNN)."""
    out = []
    i = 0
    simple = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v",
              "\\": "\\", "\"": "\"", "'": "'"}
    while i < len(fmt):
        ch = fmt[i]
        if ch == "\\" and i + 1 < len(fmt):
            nxt = fmt[i + 1]
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
                continue
            if nxt in "01234567":
                j = i + 1
                digits = ""
                while j < len(fmt) and len(digits) < 3 and fmt[j] in "01234567":
                    digits += fmt[j]
                    j += 1
                out.append(chr(int(digits, 8) & 0xFF))
                i = j
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def b_printf(sh, argv):
    if len(argv) < 2:
        sh.error("printf: usage: printf format [arg ...]")
        return 2
    fmt = argv[1]
    args = argv[2:]
    errors: list = []
    out = []
    ai = 0
    while True:
        pos = 0
        used = False
        stop = False
        while pos < len(fmt):
            m = _CONV.search(fmt, pos)
            literal = fmt[pos:m.start()] if m else fmt[pos:]
            out.append(_printf_escapes(literal))
            if not m:
                break
            pos = m.end()
            flags, width, prec, conv = m.groups()
            if conv == "%":
                out.append("%")
                continue

            def next_arg():
                nonlocal ai, used
                used = True
                if ai < len(args):
                    ai += 1
                    return args[ai - 1]
                return None

            if width == "*":
                a = next_arg()
                width = str(_printf_number(sh, a or "", errors))
            if prec == "*":
                a = next_arg()
                prec = str(_printf_number(sh, a or "", errors))
            arg = next_arg()
            spec = "%" + flags + (width or "") + ("." + prec if prec is not None else "")
            if conv == "s":
                out.append((spec + "s") % (arg or ""))
            elif conv == "b":
                text, stop = _escapes(arg or "", echo=False)
                out.append((spec + "s") % text)
                if stop:
                    break
            elif conv == "c":
                out.append((spec + "s") % ((arg or "")[:1]))
            else:
                v = _printf_number(sh, arg if arg is not None else "", errors)
                if conv in "ouxX":
                    v &= 0xFFFFFFFFFFFFFFFF
                    out.append((spec + {"u": "d"}.get(conv, conv)) % v)
                else:
                    out.append((spec + "d") % v)
        if stop or not used or ai >= len(args):
            break
    sh.out.append("".join(out))
    return 1 if errors else 0


# test / [


def b_test(sh, argv):
    args = argv[1:]
    if argv[0] == "[":
        if not args or args[-1] != "]":
            sh.error("[: missing ]")
            return 2
        args = args[:-1]
    try:
        return 0 if _test(args) else 1
    except _TestError as e:
        sh.error(f"{argv[0]}: {e}")
        return 2


class _TestError(Exception):
    pass


_UNARY = {"-n", "-z", "-e", "-f", "-d", "-r", "-w", "-x", "-s", "-h", "-L", "-b", "-c", "-p",
          "-S", "-t", "-g", "-u", "-k", "-O", "-G"}
_BINARY = {"=", "!=", "-eq", "-ne", "-lt", "-le", "-gt", "-ge", "<", ">"}


def _test(a: list[str]) -> bool:
    n = len(a)
    if n == 0:
        return False
    if n == 1:
        return a[0] != ""
    if n == 2:
        if a[0] == "!":
            return a[1] == ""
        if a[0] in _UNARY:
            return _unary(a[0], a[1])
        raise _TestError(f"{a[0]}: unexpected operator")
    if n == 3:
        if a[1] in _BINARY:
            return _binary(a[0], a[1], a[2])
        if a[0] == "!":
            return not _test(a[1:])
        if a[0] == "(" and a[2] == ")":
            return a[1] != ""
    if n == 4 and a[0] == "!":
        return not _test(a[1:])
    if n == 4 and a[0] == "(" and a[3] == ")":
        return _test(a[1:3])
    return _expr(a)


def _expr(a: list[str]) -> bool:
    """General parser: or-expr with -o, and-expr with -a, !, ( )."""
    pos = 0

    def primary():
        nonlocal pos
        if pos >= len(a):
            raise _TestError("argument expected")
        t = a[pos]
        if t == "!":
            pos += 1
            return not primary()
        if t == "(":
            pos += 1
            v = or_()
            if pos >= len(a) or a[pos] != ")":
                raise _TestError("closing paren expected")
            pos += 1
            return v
        if pos + 2 < len(a) + 0 and a[pos + 1] in _BINARY:
            v = _binary(t, a[pos + 1], a[pos + 2])
            pos += 3
            return v
        if t in _UNARY and pos + 1 < len(a):
            pos += 2
            return _unary(t, a[pos - 1])
        pos += 1
        return t != ""

    def and_():
        nonlocal pos
        v = primary()
        while pos < len(a) and a[pos] == "-a":
            pos += 1
            v = primary() and v
        return v

    def or_():
        nonlocal pos
        v = and_()
        while pos < len(a) and a[pos] == "-o":
            pos += 1
            v = and_() or v
        return v

    v = or_()
    if pos != len(a):
        raise _TestError(f"{a[pos]}: unexpected operator")
    return v


def _unary(op: str, x: str) -> bool:
    if op == "-n":
        return x != ""
    if op == "-z":
        return x == ""
    import os
    if op == "-e":
        return os.path.exists(x)
    if op == "-f":
        return os.path.isfile(x)
    if op == "-d":
        return os.path.isdir(x)
    if op == "-s":
        return os.path.exists(x) and os.path.getsize(x) > 0
    if op in ("-h", "-L"):
        return os.path.islink(x)
    if op == "-r":
        return os.access(x, os.R_OK)
    if op == "-w":
        return os.access(x, os.W_OK)
    if op == "-x":
        return os.access(x, os.X_OK)
    if op == "-t":
        return False
    return False


def _num(s: str) -> int:
    t = s.strip()
    if not re.fullmatch(r"[-+]?[0-9]+", t):
        raise _TestError(f"Illegal number: {s}")
    return int(t)


def _binary(x: str, op: str, y: str) -> bool:
    if op == "=":
        return x == y
    if op == "!=":
        return x != y
    if op == "<":
        return x < y
    if op == ">":
        return x > y
    a, b = _num(x), _num(y)
    return {"-eq": a == b, "-ne": a != b, "-lt": a < b, "-le": a <= b, "-gt": a > b,
            "-ge": a >= b}[op]


BUILTINS = {
    ":": b_colon, "true": b_colon, "false": b_false, "exit": b_exit, "return": b_return,
    "break": b_break, "continue": b_continue, "set": b_set, "shift": b_shift,
    "unset": b_unset, "export": b_export, "local": b_local, "eval": b_eval, "echo": b_echo,
    "printf": b_printf, "test": b_test, "[": b_test,
}
