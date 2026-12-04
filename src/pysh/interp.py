"""The shell: variables, functions, control flow and builtins.

Everything runs inside this process. A subshell (pipelines, "( )", "$( )") works on a copy of
the shell state, so changes inside it do not leak out, like a fork would.
External commands, redirections to files and background jobs come in later milestones.
"""

from __future__ import annotations

import copy

from . import builtins as B
from .expand import ExpansionError, Expander, pattern_match
from .parser import (AndOr, Brace, Case, For, FuncDef, If, Loop, Pipeline, Seq, ShellSyntaxError,
                     Simple, Subshell, parse)


class ControlFlow(Exception):
    pass


class BreakLoop(ControlFlow):
    def __init__(self, n):
        self.n = n


class ContinueLoop(ControlFlow):
    def __init__(self, n):
        self.n = n


class ReturnFromFunction(ControlFlow):
    def __init__(self, status):
        self.status = status


class ExitShell(ControlFlow):
    def __init__(self, status):
        self.status = status


SPECIAL_BUILTINS = {":", "break", "continue", "eval", "exit", "export", "readonly", "return",
                    "set", "shift", "unset"}


class Shell:
    def __init__(self, script_name: str = "pysh"):
        self.vars: dict[str, str] = {"IFS": " \t\n", "PS1": "$ ", "PS2": "> ", "PS4": "+ ",
                                     "OPTIND": "1"}
        self.exported: set[str] = set()
        self.positional: list[str] = []
        self.funcs: dict[str, object] = {}
        self.status = 0
        self.out: list[str] = []
        self.err: list[str] = []
        self.stdin = ""
        self.script_name = script_name
        self.pid = 4242
        self.loop_depth = 0
        self.func_depth = 0
        self.locals_stack: list[dict] = []
        self.expander = Expander(self)

    # variables

    def get_var(self, name: str) -> str | None:
        return self.vars.get(name)

    def set_var(self, name: str, value: str) -> None:
        self.vars[name] = value

    def unset_var(self, name: str) -> None:
        self.vars.pop(name, None)

    def error(self, msg: str) -> None:
        self.err.append(f"{self.script_name}: {msg}\n")

    # running

    def run(self, source: str) -> int:
        try:
            tree = parse(source)
        except ShellSyntaxError as e:
            self.error(str(e))
            self.status = 2
            return 2
        try:
            self.exec_seq(tree)
        except ExitShell as e:
            self.status = e.status
        except ExpansionError as e:
            self.error(str(e))
            self.status = e.status
        except (BreakLoop, ContinueLoop):
            pass
        except ReturnFromFunction as e:
            self.status = e.status
        return self.status

    def subshell(self) -> "Shell":
        child = copy.copy(self)
        child.vars = dict(self.vars)
        child.exported = set(self.exported)
        child.positional = list(self.positional)
        child.funcs = dict(self.funcs)
        child.out = []
        child.err = self.err
        child.locals_stack = [dict(d) for d in self.locals_stack]
        child.expander = Expander(child)
        return child

    def run_subshell(self, body, stdin: str = "") -> tuple[int, str]:
        child = self.subshell()
        child.stdin = stdin
        try:
            child.exec_any(body)
        except ExitShell as e:
            child.status = e.status
        except ExpansionError as e:
            child.error(str(e))
            child.status = e.status
        except ControlFlow:
            pass
        return child.status, "".join(child.out)

    def command_substitution(self, source: str) -> str:
        try:
            tree = parse(source)
        except ShellSyntaxError as e:
            raise ExpansionError(str(e)) from None
        status, text = self.run_subshell(tree)
        self.last_cmdsub_status = status
        return text.rstrip("\n")

    # commands

    def exec_any(self, node) -> int:
        if isinstance(node, Seq):
            return self.exec_seq(node)
        if isinstance(node, AndOr):
            return self.exec_and_or(node)
        if isinstance(node, Pipeline):
            return self.exec_pipeline(node)
        return self.exec_command(node)

    def exec_seq(self, seq: Seq) -> int:
        for node, _background in seq.items:  # background jobs run in the foreground for now
            self.exec_and_or(node)
        return self.status

    def exec_and_or(self, node: AndOr) -> int:
        self.exec_pipeline(node.first)
        for op, pipe in node.rest:
            if (op == "&&") == (self.status == 0):
                self.exec_pipeline(pipe)
        return self.status

    def exec_pipeline(self, pipe: Pipeline) -> int:
        if len(pipe.commands) == 1:
            self.exec_command(pipe.commands[0])
        else:
            data = self.stdin
            for i, cmd in enumerate(pipe.commands):
                status, data = self.run_subshell(cmd, stdin=data)
            self.out.append(data)
            self.status = status
        if pipe.negate:
            self.status = int(self.status == 0)
        return self.status

    def exec_command(self, node) -> int:
        if getattr(node, "redirects", None):
            raise ExpansionError("redirections are not supported yet")
        if isinstance(node, Simple):
            return self.exec_simple(node)
        if isinstance(node, Brace):
            return self.exec_seq(node.body)
        if isinstance(node, Subshell):
            status, text = self.run_subshell(node.body)
            self.out.append(text)
            self.status = status
            return status
        if isinstance(node, If):
            for cond, body in node.branches:
                self.exec_seq(cond)
                if self.status == 0:
                    return self.exec_seq(body)
            if node.other is not None:
                return self.exec_seq(node.other)
            self.status = 0
            return 0
        if isinstance(node, Loop):
            return self.exec_loop(node)
        if isinstance(node, For):
            return self.exec_for(node)
        if isinstance(node, Case):
            return self.exec_case(node)
        if isinstance(node, FuncDef):
            self.funcs[node.name] = node.body
            self.status = 0
            return 0
        raise TypeError(node)

    def _loop_body(self, body) -> str | None:
        """Run one iteration. Returns "break" or None; re-raises outer break/continue."""
        self.loop_depth += 1
        try:
            self.exec_seq(body)
        except BreakLoop as e:
            if e.n > 1:
                e.n -= 1
                raise
            return "break"
        except ContinueLoop as e:
            if e.n > 1:
                e.n -= 1
                raise
        finally:
            self.loop_depth -= 1
        return None

    def exec_loop(self, node: Loop) -> int:
        last = 0
        while True:
            self.exec_seq(node.cond)
            if (self.status == 0) == node.until:
                break
            if self._loop_body(node.body) == "break":
                last = self.status
                break
            last = self.status
        self.status = last
        return last

    def exec_for(self, node: For) -> int:
        if node.words is None:
            items = list(self.positional)
        else:
            items = [f for w in node.words for f in self.expander.fields(w)]
        self.status = 0
        for item in items:
            self.set_var(node.name, item)
            if self._loop_body(node.body) == "break":
                break
        return self.status

    def exec_case(self, node: Case) -> int:
        word = self.expander.to_string(node.word.parts, in_dq=False)
        for patterns, body in node.items:
            for p in patterns:
                if pattern_match(word, self.expander.pattern(p.parts)):
                    if body is None:
                        self.status = 0
                        return 0
                    return self.exec_seq(body)
        self.status = 0
        return 0

    def exec_simple(self, node: Simple) -> int:
        self.last_cmdsub_status = None
        argv = [f for w in node.words for f in self.expander.fields(w)]
        assigned = []
        for name, word in node.assigns:
            assigned.append((name, self.expander.to_string(word.parts, in_dq=False)))
            if not argv:
                self.set_var(*assigned[-1])
        if not argv:
            self.status = self.last_cmdsub_status or 0
            return self.status
        name = argv[0]
        saved = {}
        if assigned and name not in SPECIAL_BUILTINS:
            saved = {n: self.get_var(n) for n, _ in assigned}
        for n, v in assigned:
            self.set_var(n, v)
        try:
            if name in self.funcs and name not in SPECIAL_BUILTINS:
                self.status = self.call_function(name, argv[1:])
            elif name in B.BUILTINS:
                self.status = B.BUILTINS[name](self, argv)
            else:
                self.error(f"{name}: not found")
                self.status = 127
        finally:
            for n, v in saved.items():
                if v is None:
                    self.unset_var(n)
                else:
                    self.set_var(n, v)
        return self.status

    def call_function(self, name: str, args: list[str]) -> int:
        saved_pos = self.positional
        self.positional = list(args)
        self.func_depth += 1
        self.locals_stack.append({})
        try:
            self.exec_command(self.funcs[name])
        except ReturnFromFunction as e:
            self.status = e.status
        finally:
            for var, old in self.locals_stack.pop().items():
                if old is None:
                    self.unset_var(var)
                else:
                    self.set_var(var, old)
            self.func_depth -= 1
            self.positional = saved_pos
        return self.status


def run(source: str, args: list[str] | None = None) -> tuple[int, str]:
    """Run a script. Returns (exit status, standard output)."""
    sh = Shell()
    sh.positional = list(args or [])
    status = sh.run(source)
    return status, "".join(sh.out)
