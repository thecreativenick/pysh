"""POSIX shell grammar (XCU 2.3 token recognition and 2.10 grammar) -> AST.

Words keep their quoting structure, because expansion needs to know which characters were
quoted:
    Lit(text)            unquoted literal text
    Quoted(text)         text that is literal and quoted ('...', backslash escapes)
    DQ(parts)            "..." with expansions inside
    Param(name, op, arg, colon)   $x ${x} ${x:-word} ${#x} ${x%pat} ...
    CmdSub(source)       $(...) or `...`
    Arith(parts)         $((...))
"""

from __future__ import annotations

from dataclasses import dataclass, field


class ShellSyntaxError(Exception):
    def __init__(self, msg: str, line: int):
        super().__init__(f"line {line}: syntax error: {msg}")
        self.line = line


# word parts


@dataclass
class Lit:
    text: str


@dataclass
class Quoted:
    text: str


@dataclass
class DQ:
    parts: list


@dataclass
class Param:
    name: str
    op: str | None = None  # None, "#len", "-", "=", "?", "+", "%", "%%", "#", "##"
    arg: list | None = None  # word parts
    colon: bool = False


@dataclass
class CmdSub:
    source: str
    line: int = 0


@dataclass
class Arith:
    parts: list


@dataclass
class Word:
    parts: list

    def literal(self) -> str | None:
        """The text if the word is a plain unquoted literal, else None."""
        if all(isinstance(p, Lit) for p in self.parts):
            return "".join(p.text for p in self.parts)
        return None


# commands


@dataclass
class Redirect:
    fd: int | None
    op: str  # < > >> <> >| <& >& << <<-
    target: Word | None
    heredoc: Word | None = None


@dataclass
class Simple:
    assigns: list  # [(name, Word)]
    words: list  # [Word]
    redirects: list = field(default_factory=list)
    line: int = 0


@dataclass
class Pipeline:
    commands: list
    negate: bool = False


@dataclass
class AndOr:
    first: object
    rest: list  # [("&&" | "||", Pipeline)]


@dataclass
class Seq:
    items: list  # [(AndOr, background: bool)]


@dataclass
class Brace:
    body: Seq
    redirects: list = field(default_factory=list)


@dataclass
class Subshell:
    body: Seq
    redirects: list = field(default_factory=list)


@dataclass
class If:
    branches: list  # [(cond Seq, body Seq)]
    other: Seq | None
    redirects: list = field(default_factory=list)


@dataclass
class Loop:
    until: bool
    cond: Seq
    body: Seq
    redirects: list = field(default_factory=list)


@dataclass
class For:
    name: str
    words: list | None  # None means "$@"
    body: Seq
    redirects: list = field(default_factory=list)


@dataclass
class Case:
    word: Word
    items: list  # [([pattern Word], body Seq | None)]
    redirects: list = field(default_factory=list)


@dataclass
class FuncDef:
    name: str
    body: object


RESERVED = {"if", "then", "else", "elif", "fi", "do", "done", "case", "esac", "while",
            "until", "for", "{", "}", "!", "in"}
OPERATORS = ["&&", "||", ";;", "<<-", "<<", ">>", "<&", ">&", "<>", ">|", "&", ";", "|", "(",
             ")", "<", ">"]
SPECIAL_PARAMS = "@*#?-$!0"


def is_name(s: str) -> bool:
    return bool(s) and (s[0].isalpha() or s[0] == "_") and s.isascii() and \
        all(c.isalnum() or c == "_" for c in s)


@dataclass
class Tok:
    kind: str  # "word", "op", "newline", "eof"
    value: object  # Word for words, str for operators
    raw: str
    line: int


class _Lexer:
    def __init__(self, src: str):
        self.src = src
        self.i = 0
        self.line = 1
        self.pending_heredocs: list[tuple[Redirect, str, bool]] = []

    def error(self, msg):
        raise ShellSyntaxError(msg, self.line)

    def peek(self, k=0) -> str:
        j = self.i + k
        return self.src[j] if j < len(self.src) else ""

    def next_token(self) -> Tok:
        src = self.src
        while True:
            ch = self.peek()
            if ch in (" ", "\t"):
                self.i += 1
            elif ch == "\\" and self.peek(1) == "\n":
                self.i += 2
                self.line += 1
            elif ch == "#":
                while self.peek() not in ("", "\n"):
                    self.i += 1
            else:
                break
        line = self.line
        if self.i >= len(src):
            return Tok("eof", None, "", line)
        ch = src[self.i]
        if ch == "\n":
            self.i += 1
            self.line += 1
            if self.pending_heredocs:
                self.read_heredocs()
            return Tok("newline", "\n", "\n", line)
        for op in OPERATORS:
            if src.startswith(op, self.i):
                self.i += len(op)
                return Tok("op", op, op, line)
        start = self.i
        parts = self.word_parts(stop=" \t\n;&|<>()")
        raw = src[start:self.i]
        return Tok("word", Word(parts), raw, line)

    # words

    def word_parts(self, stop: str) -> list:
        parts: list = []
        buf: list[str] = []

        def flush():
            if buf:
                parts.append(Lit("".join(buf)))
                buf.clear()

        while self.i < len(self.src):
            ch = self.src[self.i]
            if ch in stop:
                break
            if ch == "\\":
                nxt = self.peek(1)
                if nxt == "\n":
                    self.i += 2
                    self.line += 1
                    continue
                flush()
                self.i += 2 if nxt else 1
                parts.append(Quoted(nxt))
            elif ch == "'":
                flush()
                end = self.src.find("'", self.i + 1)
                if end < 0:
                    self.error("unterminated quoted string")
                text = self.src[self.i + 1:end]
                self.line += text.count("\n")
                parts.append(Quoted(text))
                self.i = end + 1
            elif ch == '"':
                flush()
                self.i += 1
                parts.append(DQ(self.dq_parts()))
            elif ch == "$":
                flush()
                parts.append(self.dollar(in_dq=False))
            elif ch == "`":
                flush()
                parts.append(self.backquote())
            else:
                if ch == "\n":
                    self.line += 1
                buf.append(ch)
                self.i += 1
        flush()
        return parts

    def dq_parts(self) -> list:
        parts: list = []
        buf: list[str] = []

        def flush():
            if buf:
                parts.append(Quoted("".join(buf)))
                buf.clear()

        while True:
            if self.i >= len(self.src):
                self.error('unterminated quoted string')
            ch = self.src[self.i]
            if ch == '"':
                self.i += 1
                break
            if ch == "\\":
                nxt = self.peek(1)
                if nxt == "\n":
                    self.i += 2
                    self.line += 1
                    continue
                if nxt in ('$', '`', '"', "\\"):
                    buf.append(nxt)
                    self.i += 2
                    continue
                buf.append("\\")
                self.i += 1
            elif ch == "$":
                flush()
                parts.append(self.dollar(in_dq=True))
            elif ch == "`":
                flush()
                parts.append(self.backquote())
            else:
                if ch == "\n":
                    self.line += 1
                buf.append(ch)
                self.i += 1
        flush()
        return parts

    def dollar(self, in_dq: bool):
        src = self.src
        self.i += 1  # past $
        ch = self.peek()
        if src.startswith("((", self.i):
            save = self.i
            end = self._find_arith_end(self.i + 2)
            if end is not None:
                inner = src[self.i + 2:end]
                sub = _Lexer(inner)
                sub.line = self.line
                parts = sub.arith_parts()
                self.line += inner.count("\n")
                self.i = end + 2
                return Arith(parts)
            self.i = save
        if ch == "(":
            end = self._find_paren_end(self.i + 1)
            text = src[self.i + 1:end]
            line = self.line
            self.line += text.count("\n")
            self.i = end + 1
            return CmdSub(text, line)
        if ch == "{":
            return self.braced_param(in_dq)
        if ch and (ch.isdigit() or ch in SPECIAL_PARAMS):
            self.i += 1
            return Param(ch)
        if ch and (ch.isalpha() or ch == "_") and ch.isascii():
            j = self.i
            while j < len(src) and (src[j].isalnum() or src[j] == "_") and src[j].isascii():
                j += 1
            name = src[self.i:j]
            self.i = j
            return Param(name)
        return Quoted("$") if in_dq else Lit("$")

    def braced_param(self, in_dq: bool) -> Param:
        src = self.src
        self.i += 1  # past {
        length = False
        if self.peek() == "#" and self.peek(1) not in ("}", ""):
            # ${#name} is a length; otherwise "#" is the parameter $# itself
            save = self.i
            self.i += 1
            ch = self.peek()
            j = self.i
            if ch.isdigit():
                while j < len(src) and src[j].isdigit():
                    j += 1
            elif ch in SPECIAL_PARAMS:
                j += 1
            elif ch.isalpha() or ch == "_":
                while j < len(src) and (src[j].isalnum() or src[j] == "_") and src[j].isascii():
                    j += 1
            if j > self.i and src[j:j + 1] == "}":
                length = True
            else:
                self.i = save
        ch = self.peek()
        if ch.isdigit():
            j = self.i
            while j < len(src) and src[j].isdigit():
                j += 1
            name = src[self.i:j]
        elif ch in SPECIAL_PARAMS and ch:
            name = ch
            j = self.i + 1
        elif ch and (ch.isalpha() or ch == "_"):
            j = self.i
            while j < len(src) and (src[j].isalnum() or src[j] == "_") and src[j].isascii():
                j += 1
            name = src[self.i:j]
        else:
            self.error("bad substitution")
        self.i = j
        if length:
            if self.peek() != "}":
                self.error("bad substitution")
            self.i += 1
            return Param(name, "#len")
        if self.peek() == "}":
            self.i += 1
            return Param(name)
        colon = False
        if self.peek() == ":":
            colon = True
            self.i += 1
        ch = self.peek()
        if ch in "-=?+" and ch:
            op = ch
            self.i += 1
        elif not colon and ch in "%#" and ch:
            op = ch
            self.i += 1
            if self.peek() == ch:
                op += ch
                self.i += 1
        else:
            self.error("bad substitution")
        # the pattern in ${x%pat} is a pattern even inside double quotes
        arg = self.param_word(in_dq and op not in ("%", "%%", "#", "##"))
        return Param(name, op, arg, colon)

    def param_word(self, in_dq: bool) -> list:
        """The word inside ${x-word}, up to the matching }."""
        parts: list = []
        buf: list[str] = []

        def flush():
            if buf:
                parts.append((Quoted if in_dq else Lit)("".join(buf)))
                buf.clear()

        while True:
            if self.i >= len(self.src):
                self.error("missing }")
            ch = self.src[self.i]
            if ch == "}":
                self.i += 1
                break
            if ch == "\\":
                flush()
                nxt = self.peek(1)
                if in_dq and nxt not in ('$', '`', '"', "\\", "}"):
                    parts.append(Quoted("\\"))
                    self.i += 1
                    continue
                parts.append(Quoted(nxt))
                self.i += 2
            elif ch == "'" and not in_dq:
                flush()
                end = self.src.find("'", self.i + 1)
                if end < 0:
                    self.error("unterminated quoted string")
                parts.append(Quoted(self.src[self.i + 1:end]))
                self.i = end + 1
            elif ch == '"':
                flush()
                self.i += 1
                parts.append(DQ(self.dq_parts()))
            elif ch == "$":
                flush()
                parts.append(self.dollar(in_dq))
            elif ch == "`":
                flush()
                parts.append(self.backquote())
            else:
                buf.append(ch)
                self.i += 1
        flush()
        return parts

    def backquote(self) -> CmdSub:
        self.i += 1
        out = []
        line = self.line
        while True:
            if self.i >= len(self.src):
                self.error("unterminated backquote")
            ch = self.src[self.i]
            if ch == "`":
                self.i += 1
                break
            if ch == "\\" and self.peek(1) in ("$", "`", "\\"):
                out.append(self.peek(1))
                self.i += 2
                continue
            if ch == "\n":
                self.line += 1
            out.append(ch)
            self.i += 1
        return CmdSub("".join(out), line)

    def arith_parts(self) -> list:
        """Inside $(( )): expansions are allowed, quotes are removed."""
        return self.word_parts(stop="")

    def _skip_quoted(self, j: int) -> int:
        """j at a quote or backslash: return the index after the quoted section."""
        src = self.src
        ch = src[j]
        if ch == "\\":
            return j + 2
        if ch == "'":
            end = src.find("'", j + 1)
            if end < 0:
                self.error("unterminated quoted string")
            return end + 1
        if ch == '"':
            k = j + 1
            while k < len(src) and src[k] != '"':
                if src[k] == "\\":
                    k += 1
                elif src.startswith("$(", k):
                    k = self._find_paren_end(k + 2)
                k += 1
            if k >= len(src):
                self.error("unterminated quoted string")
            return k + 1
        if ch == "`":
            k = j + 1
            while k < len(src) and src[k] != "`":
                k += 2 if src[k] == "\\" else 1
            if k >= len(src):
                self.error("unterminated backquote")
            return k + 1
        return j + 1

    def _find_paren_end(self, j: int) -> int:
        """j just after "$(": index of the matching ")"."""
        depth = 1
        src = self.src
        while j < len(src):
            ch = src[j]
            if ch in "\\'\"`":
                j = self._skip_quoted(j)
                continue
            if ch == "#" and (j == 0 or src[j - 1] in " \t\n;&|()"):
                while j < len(src) and src[j] != "\n":
                    j += 1
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return j
            j += 1
        self.error("unterminated command substitution")

    def _find_arith_end(self, j: int) -> int | None:
        depth = 0
        src = self.src
        while j < len(src):
            ch = src[j]
            if ch in "\\'\"`":
                j = self._skip_quoted(j)
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    return j if src.startswith("))", j) else None
                depth -= 1
            j += 1
        return None

    # here-documents

    def read_heredocs(self):
        for redir, delim, strip in self.pending_heredocs:
            quoted = any(c in delim for c in "'\"\\")
            delim_text = _unquote(delim)
            lines = []
            while True:
                if self.i >= len(self.src):
                    break  # dash accepts EOF as the end
                end = self.src.find("\n", self.i)
                end = len(self.src) if end < 0 else end
                line = self.src[self.i:end]
                self.i = min(end + 1, len(self.src))
                self.line += 1
                check = line.lstrip("\t") if strip else line
                if check == delim_text:
                    break
                lines.append(check + "\n")
            body = "".join(lines)
            if quoted:
                redir.heredoc = Word([Quoted(body)])
            else:
                sub = _Lexer(body)
                redir.heredoc = Word(sub.heredoc_parts())
        self.pending_heredocs = []

    def heredoc_parts(self) -> list:
        """Unquoted here-doc body: $ and ` expand, \\ escapes only $ ` \\ newline."""
        parts: list = []
        buf: list[str] = []
        while self.i < len(self.src):
            ch = self.src[self.i]
            if ch == "\\" and self.peek(1) in ("$", "`", "\\", "\n"):
                if self.peek(1) != "\n":
                    buf.append(self.peek(1))
                self.i += 2
            elif ch == "$":
                if buf:
                    parts.append(Quoted("".join(buf)))
                    buf.clear()
                parts.append(self.dollar(in_dq=True))
            elif ch == "`":
                if buf:
                    parts.append(Quoted("".join(buf)))
                    buf.clear()
                parts.append(self.backquote())
            else:
                buf.append(ch)
                self.i += 1
        if buf:
            parts.append(Quoted("".join(buf)))
        return [DQ(parts)]


def _unquote(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            out.append(s[i + 1])
            i += 2
        elif ch in "'\"":
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


class Parser:
    def __init__(self, src: str):
        self.lx = _Lexer(src)
        self.tok = self.lx.next_token()

    def advance(self) -> Tok:
        t = self.tok
        self.tok = self.lx.next_token()
        return t

    def error(self, msg: str | None = None):
        t = self.tok
        what = {"eof": "end of file", "newline": "newline"}.get(t.kind, t.raw)
        raise ShellSyntaxError(msg or f'"{what}" unexpected', t.line)

    def is_op(self, op: str) -> bool:
        return self.tok.kind == "op" and self.tok.value == op

    def is_reserved(self, word: str) -> bool:
        return self.tok.kind == "word" and self.tok.value.literal() == word

    def linebreak(self):
        while self.tok.kind == "newline":
            self.advance()

    def expect_reserved(self, word: str):
        if not self.is_reserved(word):
            self.error(f'"{self.tok.raw or self.tok.kind}" unexpected (expecting "{word}")')
        self.advance()

    # program

    def program(self) -> Seq:
        self.linebreak()
        seq = self.list_(top=True)
        if self.tok.kind != "eof":
            self.error()
        return seq

    def list_(self, top=False, terminators=()) -> Seq:
        items = []
        while True:
            self.linebreak()
            if self.tok.kind == "eof" or self.at_terminator(terminators):
                break
            node = self.and_or()
            bg = False
            if self.is_op("&"):
                bg = True
                self.advance()
            elif self.is_op(";"):
                self.advance()
            elif self.tok.kind == "newline":
                pass
            elif self.tok.kind == "eof" or self.at_terminator(terminators):
                items.append((node, bg))
                break
            else:
                self.error()
            items.append((node, bg))
        return Seq(items)

    def at_terminator(self, terminators) -> bool:
        if self.tok.kind == "op" and self.tok.value in terminators:
            return True
        return self.tok.kind == "word" and self.tok.value.literal() in terminators

    def compound_list(self, *terminators) -> Seq:
        seq = self.list_(terminators=terminators)
        if not seq.items:
            self.error()
        return seq

    def and_or(self) -> AndOr:
        first = self.pipeline()
        rest = []
        while self.tok.kind == "op" and self.tok.value in ("&&", "||"):
            op = self.advance().value
            self.linebreak()
            rest.append((op, self.pipeline()))
        return AndOr(first, rest)

    def pipeline(self) -> Pipeline:
        negate = False
        if self.is_reserved("!"):
            negate = True
            self.advance()
        cmds = [self.command()]
        while self.is_op("|"):
            self.advance()
            self.linebreak()
            cmds.append(self.command())
        return Pipeline(cmds, negate)

    def command(self):
        t = self.tok
        if t.kind == "op" and t.value == "(":
            self.advance()
            body = self.compound_list(")")
            if not self.is_op(")"):
                self.error()
            self.advance()
            return Subshell(body, self.redirects())
        if t.kind == "word":
            w = t.value.literal()
            if w == "{":
                self.advance()
                body = self.compound_list("}")
                self.expect_reserved("}")
                return Brace(body, self.redirects())
            if w == "if":
                return self.if_()
            if w in ("while", "until"):
                self.advance()
                cond = self.compound_list("do")
                self.expect_reserved("do")
                body = self.compound_list("done")
                self.expect_reserved("done")
                return Loop(w == "until", cond, body, self.redirects())
            if w == "for":
                return self.for_()
            if w == "case":
                return self.case()
            if w in RESERVED and w not in ("{", "!"):
                self.error()
            # function definition: name ( )
            if w is not None and is_name(w) and self.lx.src.startswith("(", self._after_ws()):
                save = (self.lx.i, self.lx.line, self.tok)
                self.advance()
                if self.is_op("("):
                    self.advance()
                    if self.is_op(")"):
                        self.advance()
                        self.linebreak()
                        body = self.command()
                        if isinstance(body, (Simple, FuncDef)):
                            self.error("function body must be a compound command")
                        return FuncDef(w, body)
                self.lx.i, self.lx.line, self.tok = save
        return self.simple()

    def _after_ws(self) -> int:
        j = self.lx.i
        while j < len(self.lx.src) and self.lx.src[j] in " \t":
            j += 1
        return j

    def if_(self) -> If:
        self.advance()
        branches = []
        cond = self.compound_list("then")
        self.expect_reserved("then")
        body = self.compound_list("elif", "else", "fi")
        branches.append((cond, body))
        other = None
        while True:
            if self.is_reserved("elif"):
                self.advance()
                cond = self.compound_list("then")
                self.expect_reserved("then")
                body = self.compound_list("elif", "else", "fi")
                branches.append((cond, body))
            elif self.is_reserved("else"):
                self.advance()
                other = self.compound_list("fi")
                self.expect_reserved("fi")
                break
            else:
                self.expect_reserved("fi")
                break
        return If(branches, other, self.redirects())

    def for_(self) -> For:
        self.advance()
        if self.tok.kind != "word" or not is_name(self.tok.value.literal() or ""):
            self.error("bad for loop variable")
        name = self.advance().value.literal()
        words = None
        self.linebreak()
        if self.is_reserved("in"):
            self.advance()
            words = []
            while self.tok.kind == "word":
                words.append(self.advance().value)
            if self.is_op(";") or self.tok.kind == "newline":
                self.advance()
            else:
                self.error()
        elif self.is_op(";"):
            self.advance()
        self.linebreak()
        self.expect_reserved("do")
        body = self.compound_list("done")
        self.expect_reserved("done")
        return For(name, words, body, self.redirects())

    def case(self) -> Case:
        self.advance()
        if self.tok.kind != "word":
            self.error()
        word = self.advance().value
        self.linebreak()
        self.expect_reserved("in")
        items = []
        while True:
            self.linebreak()
            if self.is_reserved("esac"):
                self.advance()
                break
            if self.is_op("("):
                self.advance()
            patterns = []
            while True:
                if self.tok.kind != "word":
                    self.error()
                patterns.append(self.advance().value)
                if self.is_op("|"):
                    self.advance()
                    continue
                break
            if not self.is_op(")"):
                self.error()
            self.advance()
            body = self.list_(terminators=(";;", "esac"))
            items.append((patterns, body if body.items else None))
            if self.is_op(";;"):
                self.advance()
                continue
            self.linebreak()
            self.expect_reserved("esac")
            break
        return Case(word, items, self.redirects())

    def redirects(self) -> list:
        out = []
        while True:
            r = self.redirect()
            if r is None:
                return out
            out.append(r)

    def redirect(self) -> Redirect | None:
        fd = None
        t = self.tok
        # an IO number is a word of digits directly followed by < or >
        if t.kind == "word" and t.raw.isdigit() and self.lx.peek() in ("<", ">")                 and self.lx.peek():
            fd = int(t.raw)
            self.advance()
            t = self.tok
        if t.kind != "op" or t.value not in ("<", ">", ">>", "<>", ">|", "<&", ">&", "<<",
                                              "<<-"):
            if fd is not None:
                self.error()
            return None
        op = self.advance().value
        if self.tok.kind != "word":
            self.error()
        target = self.tok
        r = Redirect(fd, op, target.value)
        if op in ("<<", "<<-"):
            # register before the lexer reads past the next newline, where the body starts
            self.lx.pending_heredocs.append((r, target.raw, op == "<<-"))
        self.advance()
        return r

    def simple(self) -> Simple:
        line = self.tok.line
        assigns, words, redirects = [], [], []
        while True:
            r = self.redirect()
            if r is not None:
                redirects.append(r)
                continue
            if self.tok.kind != "word":
                break
            t = self.tok
            if not words:
                eq = t.raw.find("=")
                if eq > 0 and is_name(t.raw[:eq]) and isinstance(t.value.parts[0], Lit) \
                        and "=" in t.value.parts[0].text:
                    first = t.value.parts[0].text
                    k = first.index("=")
                    rest_parts = ([Lit(first[k + 1:])] if first[k + 1:] else []) + \
                        t.value.parts[1:]
                    assigns.append((first[:k], Word(rest_parts)))
                    self.advance()
                    continue
            words.append(self.advance().value)
        if not assigns and not words and not redirects:
            self.error()
        return Simple(assigns, words, redirects, line)


def parse(src: str) -> Seq:
    return Parser(src).program()
