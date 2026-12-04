"""Scripts run in pysh and in dash; stdout and exit status must be the same."""

import random
import shutil
import subprocess

import pytest

from pysh import run

DASH = shutil.which("dash")
needs_dash = pytest.mark.skipif(DASH is None, reason="dash is not installed")


def dash(script: str) -> tuple[int, str]:
    r = subprocess.run([DASH, "-c", script, "pysh"], capture_output=True, timeout=30)
    return r.returncode, r.stdout.decode("utf-8", "surrogateescape")


def same(script: str):
    want = dash(script)
    got = run(script)
    assert got == want, script


VALUES = ["", "a", "a b", " a  b ", "x:y", ":x::y:", "a\tb", "it's", 'say "hi"', "-n",
          "a\\nb", "%s", "end ", " lead", "abcabc", "a.b.c", "01", "007", "42", "-3"]


def q(s: str) -> str:
    """Single-quote a value for the script."""
    return "'" + s.replace("'", "'\\''") + "'"


def expansion(rng) -> str:
    v = rng.choice(["v", "w", "unset_var"])
    word = rng.choice(["dflt", '"two words"', "''", "$w", '"$v"', "x$v", "${w:-in}"])
    pat = rng.choice(["a", "a*", "*b", "?", "*.", ".*", "[ab]", "[!a]*", '"a"', "\\*", "*"])
    forms = [
        f"${v}", f'"${v}"', f"${{{v}}}", f"x${v}y", f'x"${v}"y', f"''${v}", f'"${v}"""',
        f"${{{v}:-{word}}}", f"${{{v}-{word}}}", f'"${{{v}:-{word}}}"', f"${{{v}:+{word}}}",
        f"${{{v}+{word}}}", f"${{#{v}}}", f"${{{v}%{pat}}}", f"${{{v}%%{pat}}}",
        f"${{{v}#{pat}}}", f"${{{v}##{pat}}}", f'"${{{v}##{pat}}}"',
        "$@", '"$@"', "$*", '"$*"', "$#", '"x$@y"', "${#}", "$1", '"$2"', "${3:-none}",
        f"$(printf %s \"${v}\")", f"$(printf %s ${v})", f"`printf %s \"${v}\"`",
        f'"$(printf "%s\\n\\n" a)"', f"$(({rng.randint(-9, 9)} {rng.choice('+-*/%')} "
                                     f"{rng.choice(['3', '-2', '7', '010', '0x1f'])}))",
        f"$(( ${{#{v}}} * 2 + 1 ))", "~", "~/x", '"~"', f"${{{v}:=set_now}}",
    ]
    return rng.choice(forms)


def random_script(rng) -> str:
    lines = [f"v={q(rng.choice(VALUES))}", f"w={q(rng.choice(VALUES))}", "HOME=/home/test"]
    if rng.random() < 0.5:
        lines.append(f"IFS={q(rng.choice(['', ':', ' :', ' ', 'ab', ' \t\n', ':x']))}")
    elif rng.random() < 0.2:
        lines.append("unset IFS")
    args = " ".join(q(rng.choice(VALUES)) for _ in range(rng.randint(0, 4)))
    lines.append(f"set -- {args}")
    for _ in range(rng.randint(1, 4)):
        words = " ".join(expansion(rng) for _ in range(rng.randint(1, 3)))
        lines.append(f"printf '<%s>' {words}; printf '\\n'")
    return "\n".join(lines) + "\n"


@needs_dash
@pytest.mark.parametrize("seed", range(40))
def test_random_expansions(seed):
    rng = random.Random(seed)
    for _ in range(10):
        same(random_script(rng))


CONTROL = [
    "for i in 1 2 3; do printf '%s,' $i; done; echo",
    "for i in a b c; do for j in 1 2 3; do [ $j = 2 ] && continue; [ $i = b ] && break 2; "
    "printf '%s%s ' $i $j; done; done; echo end",
    "i=0; while [ $i -lt 5 ]; do i=$((i+1)); [ $i = 3 ] && continue; printf '%d ' $i; done; "
    "echo; echo $?",
    "i=5; until [ $i -le 0 ]; do printf '%s' $i; i=$((i-2)); done; echo",
    "x=abc.tar.gz; case $x in *.zip) echo zip;; *.tar.*) echo tar;; *) echo other;; esac",
    "case '' in '') echo empty;; esac; case a in [!a]) echo no;; [a-c]) echo yes;; esac",
    "case 'a*b' in 'a*b') echo literal;; esac; case 'axb' in a\\*b) echo bad;; *) echo ok;; esac",
    "f() { local x; x=inner; printf '%s %s %s\\n' \"$1\" \"$#\" \"$x\"; return 3; }; x=outer; "
    "f a b; echo $? $x",
    "f() { echo \"$@\"; }; set -- 1 2; f x y z; echo \"$@\"",
    "if false; then echo a; elif [ 1 -eq 1 ]; then echo b; else echo c; fi",
    "if ! true; then echo no; fi; echo $?",
    "true && echo y || echo n; false && echo y || echo n; ! false; echo $?",
    "(x=sub; echo $x); echo ${x-unset}",
    "x=$(echo in; exit 3); echo $? $x",
    "echo $(echo $(echo nested))",
    "set -- a 'b c' d; for x; do printf '[%s]' \"$x\"; done; echo",
    "set -- a b c d e; shift 2; echo $# $1; shift; echo $*",
    "x=1; y=$((x += 2, 0)) 2>/dev/null; echo done",
    "a=3 b=4; echo $(( a * b + (a << 2) - b % 3 )) $(( a > b ? a : b )) $(( !a || b && 0 ))",
    "x=0; echo $(( 0 && (x = 5) )) $x $(( 1 || (x = 6) )) $x $(( 1 ? 2 : (x = 7) )) $x",
    "echo $(( 7 / -2 )) $(( -7 % 2 )) $(( 1 << 62 )) $(( ~5 )) $(( 0x10 + 010 ))",
    "echo $((1/0)); echo after",
    "unset x; echo ${x?custom message}; echo after",
    "echo ${x:=dflt} $x",
    "printf '%5s|%-5s|%.2s|%05d|%x|%o|%c|%%\\n' ab cd xyz 42 255 8 hello",
    "printf '%s-%s\\n' a b c; printf 'x\\n' extra args",
    "printf '%d %d\\n' 12abc 3; echo $?",
    "printf '%b|%s\\n' 'a\\tb\\n' 'a\\tb'",
    "echo -n no-newline; echo; echo 'a\\nb'; echo 'stop\\cnot shown'",
    "eval 'x=1; y=2'; echo $x$y; eval echo '$x'",
    "[ -n '' ]; echo $?; [ -z '' ]; echo $?; [ a = a -a b != c ]; echo $?; [ ! a ]; echo $?",
    "test 3 -gt 2 -o 1 -eq 0; echo $?; test x; echo $?; test; echo $?; [ 1 -lt x ]; echo $?",
    "f() { return; }; false; f; echo $?",
    "x='a b'; set -- $x \"$x\"; echo $#",
    "IFS=:; x='a::b:'; set -- $x; echo $#; for i in $x; do printf '[%s]' $i; done; echo",
    "echo a\\\nb 'c\nd'",
    "cat_like() { while :; do break; done; echo out; }; cat_like",
    "for i in 1 2; do (exit 4); done; echo $?",
    "exit 7; echo never",
    "x=5; f() { x=6; }; f; echo $x",
    "notacommand; echo $?",
]


@needs_dash
@pytest.mark.parametrize("script", CONTROL, ids=range(len(CONTROL)))
def test_control_flow_and_builtins(script):
    same(script)


def test_without_dash():
    assert run("x='a  b'; printf '<%s>' $x \"$x\"") == (0, "<a><b><a  b>")
    assert run("set -- 1 2 3; echo $(( $# * 10 ))") == (0, "30\n")
    assert run("f() { echo \"$1-$2\"; }; f a 'b c'") == (0, "a-b c\n")
    assert run("x=file.tar.gz; echo ${x%.*} ${x%%.*} ${x#*.} ${x##*.}") == \
        (0, "file.tar file tar.gz gz\n")
    assert run("echo ${x?oops}; echo no")[0] == 2
    assert run("if then") [0] == 2
