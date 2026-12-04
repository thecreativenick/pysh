# pysh

A POSIX shell in pure Python. The reference is dash, the shell that runs `/bin/sh` scripts on
Debian and Ubuntu: the same script run on pysh and on dash must print the same output and
exit with the same status.

## Status

Early scaffold. Done so far:

- A parser for the POSIX shell grammar: quoting, `$( )`, backquotes, `${ }` with nesting,
  `$(( ))`, here-documents (`<<` and `<<-`, quoted and unquoted), comments, line
  continuations, and every compound command (if, while, until, for, case, `{ }`, `( )`,
  functions), pipelines, `&&`/`||` lists and redirections.
- Word expansion: tilde, every parameter expansion form (`${x:-w}`, `${x:=w}`, `${x:?w}`,
  `${x:+w}`, `${#x}`, `${x%p}` `${x%%p}` `${x#p}` `${x##p}`), `$@`/`$*` in all their
  quoting cases, command substitution, arithmetic, field splitting with every IFS rule, and
  quote removal.
- dash-style arithmetic: 64-bit integers, C operators, assignments, and `&&`/`||`/`?:` that
  skip the side not taken.
- An executor for control flow, functions with `local` and `return`, `break n`/`continue n`,
  subshells as state copies, and builtins (printf, echo, test/[, set, shift, unset, export,
  eval, exit, true, false, `:`).
- Differential tests: random scripts built from expansion forms and IFS settings run in both
  shells. 10,000 random scripts give the same output and status as dash.

## Planned milestones

1. Real processes: external commands with fork/exec, environment export, PATH search, exit
   statuses and signals.
2. Redirections (all forms, including `2>&1`, `<>` and here-docs to commands), real pipes
   between processes, and `exec`.
3. Pathname expansion (globbing) with POSIX sorting, `read`, `cd`/`pwd`, `trap`, `wait`,
   background jobs and `$!`.
4. `set -e`, `-u`, `-x`, `-f`, `-n` with all their POSIX special cases.
5. Run real-world scripts, a configure script among them, and a localhost page that shows the
   parse tree and each expansion step for a line.

## Success bar

On 100,000 random scripts (expansions, control flow, redirections and pipelines with real
commands) pysh and dash print the same output and exit status. A real autoconf-generated
`configure` script runs to completion under pysh and writes the same files as under dash.

## Development

```bash
pip install -e .[dev]
pytest
```

The differential tests need `dash` on the PATH and are skipped without it.
