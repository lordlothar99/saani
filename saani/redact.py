"""Redaction: the step the Sentinel will put between what a server prints and any model (nothing calls it yet).

`redact(text)` returns the text with each sensitive value replaced by a placeholder that names its kind, `[redacted:<kind>]`. A
placeholder never holds a character of the value, nor its length: one placeholder stands for the whole value (a value that spans
several lines, like a private key block, keeps its line breaks and gets one placeholder per line, so the line count in equals the
line count out).

Always redacted, whatever the switches:
- private key blocks, `-----BEGIN ... PRIVATE KEY-----` through `-----END ...-----` (to the end of the text when the END is missing,
  as in a truncated output) -> `private_key`;
- the value of an `Authorization:`, `Proxy-Authorization:`, `Cookie:` or `Set-Cookie:` header, also in its environment form
  (`HTTP_AUTHORIZATION=`, `HTTP_COOKIE=`), to the end of its line -> `header`;
- the password of `scheme://user:password@host` (up to the last `@` within 256 characters, so a `/` or an `@` in it is covered) ->
  `password`;
- the value after a key whose name holds password, passwd, passphrase, pwd, secret, token, api_key/apikey, access_key, auth_key,
  credential, private_key, authorization or cookie (`KEY=value`, `key: value`, `"key": "value"`): a quoted value inside its quotes,
  any other to the end of its line -> `secret`;
- known token shapes: GitHub (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`), AWS key ids (`AKIA`, `ASIA`), Slack (`xox?-`),
  JWTs (`eyJ...` in three parts), a few other well-known prefixes (`sk-`, `sk_live_`, `glpat-`, `npm_`, `pypi-`, `AIza`), and a run of
  12 or more after a `Bearer ` word, unless it is a plain word (`Bearer authentication failed`) -> `token`.

The project's own patterns, `extra` (customer and order ids, personal names...) -> `custom`. They run line by line, so a pattern never
matches across a line break, and a line longer than 2048 characters is replaced whole (see Fail closed).

On by default, each with its own switch:
- `emails` -> `email`; `ips` (IPv4 and IPv6, checked with the standard `ipaddress`, also after a `word:` as in `[IPv6:...]` or
  `remote:...`, and prefixes like `2001:db8::`; a port after it stays, `[2001:db8::1]:80` or `2001:db8::1:54321`) -> `ip`;
- `paths`: Unix paths from the root or the home (`/x`, `~/x`, `file:///x`), paths that start `./` or `../`, and Windows paths (`C:\\x`,
  `C:/x`, `\\\\server\\share`) -> `path`. A URL's path goes too once its host is redacted;
- `hosts`: dotted host names whose last label is a known top-level domain (generic ones like com, net, org, io, dev, info, internal,
  local and the two-letter country codes, less those that are also common file extensions: py, md, sh, pl, rs...) -> `host`;
- `phones`: international numbers (`+44 20 7946 0958`, `+44 (0)20 7946 0958`, `+15555550123`), `(555) 555-0123`, `555-555-0123`,
  `555-0123`, and national numbers with a leading 0 in groups (`020 7946 0958`, `06 39 98 12 34`, `08-465 004 05`, `07700 900123`)
  or in one run of ten digits (`0701740605`); 7 to 15 digits in all -> `phone`;
- `entropy`: long random-looking strings -> `entropy`. A run of 20 or more characters of `[A-Za-z0-9+/_-]` counts when it mixes at
  least two of lower case, upper case and digits, has a Shannon entropy of at least 3.5 bits per character, and switches between
  character classes at least once every 2.2 characters on average (a camelCase name switches far less often); a run of 32 or more hex
  digits counts when it has both digits and letters and at least 3 bits per character. False positives: full commit hashes and
  content digests (sha1, sha256) are redacted, and so is now and then a long generated name; UUIDs and ordinary identifiers are
  kept. Turn it off with `entropy=False` when hashes matter more than the risk.

Known limits: a path is cut at a space (`C:\\Program Files` loses only `C:\\Program`) and relative paths (`src/app.py`) are kept; a
dotted name that ends like a domain is taken for a host (`logger.info`, `foo.de`); a one-label host name (`db01`) or a person's name is
only found through `extra`.

Fail closed: input that is not text (a NUL byte, or more than 1% of U+FFFD once bytes are decoded as UTF-8 with errors="replace"),
an `extra` that is not a list of text patterns, a pattern that does not compile or has a shape that can backtrack exponentially (a
repeated group that holds a repetition or an alternation, a backreference), a pattern that raises, or a run longer than `timeout`
seconds: `RedactError`, never the raw text. Its message names the stage or the `extra` pattern's number, never a part of the text or
of a pattern. The verbose flag (`(?x)`, `(?x:...)`) is refused in `extra`: the shape check reads spaces and `#` as written. The
built-in patterns are linear (each run of characters is tried from its start only; the tests feed 1 MB lines). The time limit is checked
between stages, at each match, and before each line an `extra` pattern reads; a single regex scan cannot be stopped from inside. So an `extra` pattern reads at most 2048 characters at a time (a longer line is `[redacted:custom]` whole): a
quadratic pattern (`\\w+@\\w+`) costs at most some 4 million steps (well under a second) before the next check, but one of higher degree (`.*a.*b.*c`) can
still run long on one line; keep `extra` patterns simple.

Idempotent: redacting a redacted text changes nothing more (the stages run until the text settles, and an existing placeholder is
never matched again). Standard library only, no I/O.
"""
import ipaddress
import math
import re
import time
from collections import Counter

__all__ = ["RedactError", "redact"]

TIMEOUT = 60.0                   # seconds for one call, at most
ROUNDS = 4                       # passes until the text settles; more means a bug, and the call fails closed
MAX_BAD = 0.01                   # share of U+FFFD above which the input is not text
EXTRA_LINE_MAX = 2048           # characters an `extra` pattern reads at a time; a longer line is redacted whole


class RedactError(ValueError):
    """Redaction refused or stopped: there is no output. The message never holds a part of the text."""


EOL = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"
NON_EOL = re.compile(f"[^{EOL}]+")
PLACEHOLDER = re.compile(r"\[redacted:[a-z_]+\]")
ONLY_PLACEHOLDERS = re.compile(r"[ \t]*(?:\[redacted:[a-z_]+\][ \t]*)+")


def placeholder(kind):
    return f"[redacted:{kind}]"


def cover(value, kind):
    """The value as placeholders: one per line of it, its line breaks kept."""
    return NON_EOL.sub(placeholder(kind), value)


def only_placeholders(value):
    return ONLY_PLACEHOLDERS.fullmatch(value) is not None


class Clock:
    def __init__(self, timeout):
        self.deadline = time.monotonic() + timeout

    def tick(self):
        if time.monotonic() > self.deadline:
            raise RedactError("it took too long")


# --- input ---------------------------------------------------------------------------------------------------------------------

def as_text(text):
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="replace")
    if not isinstance(text, str):
        raise RedactError("the input is not text")
    if "\x00" in text:
        raise RedactError("the input is not text (a NUL byte)")
    if text and text.count("\ufffd") > MAX_BAD * len(text):
        raise RedactError("the input is not text (too many characters that are not UTF-8)")
    return text


# --- extra patterns ------------------------------------------------------------------------------------------------------------

QUANTIFIER = re.compile(r"[*+?]|\{\d*(?:,\d*)?\}")
FLAGS = set("aiLmsux-")


BACKTRACKS = " can backtrack without end; write it without"
VERBOSE = "the verbose flag (x) is not taken: this check reads spaces and # as literal; write it without"


def risky(pattern):
    """Why the pattern is refused (None when its shape is fine): a repeated group that holds a repetition or an alternation, or a
    backreference, may backtrack without end; the verbose flag (`(?x)`, `(?x:...)`) makes spaces and `#` comments mean nothing,
    which this reading of the shape does not follow, so it is refused too."""
    stack = [False]                      # per open group: does it hold a repetition or an alternation?
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            if i + 1 < n and pattern[i + 1] in "123456789":
                return "a backreference" + BACKTRACKS
            i += 2
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] == "^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 2 if pattern[j] == "\\" else 1
            i = j + 1
            q = QUANTIFIER.match(pattern, i)
            if q:
                stack[-1] = True
                i = q.end()
            continue
        if c == "(":
            if pattern.startswith("(?P=", i):
                return "a backreference" + BACKTRACKS
            if pattern.startswith("(?#", i):
                end = pattern.find(")", i)
                i = n if end < 0 else end + 1
                continue
            stack.append(False)
            i += 1
            if pattern.startswith("?P<", i):
                end = pattern.find(">", i)
                i = n if end < 0 else end + 1
            elif pattern.startswith(("?<=", "?<!"), i):
                i += 3
            elif pattern.startswith("?", i):
                i += 1
                flags = i
                while i < n and pattern[i] in FLAGS:
                    i += 1
                if "x" in pattern[flags:i].partition("-")[0]:
                    return VERBOSE
                if i < n and pattern[i] in ":=!>":
                    i += 1
            continue
        if c == ")":
            inner = stack.pop() if len(stack) > 1 else False
            i += 1
            q = QUANTIFIER.match(pattern, i)
            if q:
                if inner:
                    return "a repeated group that holds a repetition or an alternation" + BACKTRACKS
                i = q.end()
            if inner or q:
                stack[-1] = True
            continue
        if c == "|":
            stack[-1] = True
        else:
            q = QUANTIFIER.match(pattern, i)
            if q:
                stack[-1] = True
                i = q.end()
                continue
        i += 1
    return None


def compile_extra(extra):
    error = None
    try:
        patterns = None if isinstance(extra, (str, bytes)) else list(extra)
    except Exception:                                         # noqa: BLE001 - None, a number...
        patterns = None
    if patterns is None:
        raise RedactError("extra is a list of patterns")
    out = []
    for number, pattern in enumerate(patterns, 1):
        if not isinstance(pattern, str):
            raise RedactError(f"extra pattern {number}: not text")
        try:
            compiled = re.compile(pattern)
        except re.error as e:
            error = f"extra pattern {number}: not a valid regular expression (at character {e.pos})"
        except Exception as e:                                # noqa: BLE001 - OverflowError, RecursionError...
            error = f"extra pattern {number}: not a valid regular expression ({type(e).__name__})"
        if error:
            raise RedactError(error)
        why = VERBOSE if compiled.flags & re.VERBOSE else risky(pattern)
        if why:
            raise RedactError(f"extra pattern {number}: {why}")
        out.append(compiled)
    return out


# --- the built-in patterns -----------------------------------------------------------------------------------------------------

BEGIN_KEY = re.compile(r"-----BEGIN ([A-Z0-9 ]{0,40})-----")
END_KEY = re.compile(r"-----END [A-Z0-9 ]{0,40}-----")

HEADER = re.compile(rf"(?i)(?<![A-Za-z0-9-])(?:proxy[-_]authorization|authorization|set[-_]cookie|cookie)[\"']?[ \t]*+[:=][ \t]*+"
                    rf"([^{EOL}]+)")                          # `_` may come before: HTTP_AUTHORIZATION=, HTTP_COOKIE=

# The password runs to the last `@` within 256 characters: a bound, so a line of `x://a:` repeated stays linear.
URL_PASSWORD = re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*+://[^\s/@:\[\]]*+:)(\S{0,256})@")

KEY = re.compile(r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]++)[\"']?[ \t]*+(?:=>|:=|[:=])[ \t]*+")
SECRET_WORD = re.compile(r"password|passwd|passphrase|pwd|secret|token|api[_.-]?key|access[_.-]?key|auth[_.-]?key|credential"
                         r"|private[_.-]?key|authorization|cookie")
VALUE = re.compile(rf"\"((?:[^\"\\{EOL}]|\\[^{EOL}])*+)\"|'([^'{EOL}]*+)'|([^{EOL}]+)")

TOKENS = [
    re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}+|github_pat_[A-Za-z0-9_]{20,}+)"),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9-])xox[abposr]-[A-Za-z0-9-]{10,}+"),
    re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]++\.[A-Za-z0-9_-]++\.[A-Za-z0-9_-]*+"),
    re.compile(r"(?<![A-Za-z0-9_-])(?:sk-|sk_live_|sk_test_|rk_live_|glpat-|npm_|pypi-|AIza)[A-Za-z0-9_-]{20,}+"),
]
BEARER = re.compile(r"(?i)(?<![A-Za-z0-9_])(bearer[ \t]++)([A-Za-z0-9._~+/=-]{12,}+)")

EMAIL = re.compile(r"(?<![\w.+%-])[\w.+%-]++@[A-Za-z0-9-]++(?:\.[A-Za-z0-9-]++)++")

# A run of word characters, dots and colons with two colons or more, tried from its start only; the address is found in it.
IPV6 = re.compile(r"(?<![\w:.])(?=[\w.]*+:[\w.]*+:)[\w:.]++")
IPV6_MAX = 45                    # characters of the longest IPv6 address as text
OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
IPV4 = re.compile(rf"(?<![\w.]){OCTET}(?:\.{OCTET}){{3}}(?!\w|\.\d)")

PATH_CHAR = r"[\w.~@%+=,:-]"
WIN_CHAR = r"[^\\/\s:*?\"<>|]"
PATHS = [                                                     # Windows first: `C:/x` is not `C:` and a Unix `/x`
    re.compile(rf"(?<![\w\\/])[A-Za-z]:[\\/]{WIN_CHAR}*+(?:[\\/]{WIN_CHAR}*+)*+"),
    re.compile(rf"(?<![\w\\])\\\\[\w.$-]++(?:\\{WIN_CHAR}*+)*+"),
    re.compile(rf"(?<![\w.~/\\-])(?:~[\w.-]*+|\.\.?|(?<=:)//(?=/))?(?:/{PATH_CHAR}++)++/?"),
]

# Not the domain of an email (kept when emails=False), but the host after a URL's `user:password@`.
HOST = re.compile(r"(?<![\w.-])(?<![\w.+%-]@)(?:[A-Za-z0-9-]{1,63}\.)+([A-Za-z]{2,63})(?![\w-])")
GENERIC_TLDS = set("""
    com net org edu gov mil int info biz name pro io dev app cloud tech online site xyz top shop store blog page live news art club
    design space website email solutions services systems network digital agency world today global group company center media
    studio expert software team tools works zone link click host hosting server local localhost lan corp home internal intranet
    localdomain test example invalid onion arpa aero coop museum mobi jobs travel asia cat tel post
""".split())
COUNTRY_TLDS = set("""
    ac ad ae af ag ai al am ao aq ar as at au aw ax az ba bb bd be bf bg bh bi bj bm bn bo br bs bt bw by bz ca cc cd cf cg ch ci ck
    cl cm cn co cr cu cv cw cx cy cz de dj dk dm do dz ec ee eg er es et eu fi fj fk fm fo fr ga gd ge gf gg gh gi gl gm gn gp gq gr
    gs gt gu gw gy hk hm hn hr ht hu id ie il im in io iq ir is it je jm jo jp ke kg kh ki km kn kp kr kw ky kz la lb lc li lk lr ls
    lt lu lv ly ma mc md me mg mh mk ml mm mn mo mp mq mr ms mt mu mv mw mx my mz na nc ne nf ng ni nl no np nr nu nz om pa pe pf pg
    ph pk pl pm pn pr ps pt pw py qa re ro rs ru rw sa sb sc sd se sg sh si sk sl sm sn so sr ss st su sv sx sy sz tc td tf tg th tj
    tk tl tm tn to tr tt tv tw tz ua ug uk us uy uz va vc ve vg vi vn vu wf ws ye yt za zm zw
""".split())
FILE_LIKE_TLDS = set("py md sh pl pm rs cc so id to ps ml mk sc tf".split())     # file extensions and attribute names first
TLDS = GENERIC_TLDS | (COUNTRY_TLDS - FILE_LIKE_TLDS)

# Every group is bounded and every separator required (or the group's size fixed): a digit run splits one way only.
PHONE = re.compile(r"""(?<![\w+.-])(?:
      \+\d{7,15}+
    | \+\d{1,3}(?:[ .-]?\(0\)[ .-]?\d{1,4}+|[ .-]\(?\d{1,6}+\)?){2,6}+
    | \(\d{2,4}+\)[ .-]?\d{3,4}+[ .-]?\d{3,4}+
    | 0\d{9}
    | 0\d{1,4}+[ -]\d{5,8}+
    | 0\d{1,4}+[ -]\d{2,4}+(?:[ ]\d{2,4}+){1,3}+
    | \d{3}[ .-]\d{3}[ .-]\d{4}
    | \d{3}-\d{4}
    )(?!\w|[.-]\d)""", re.X)
PHONE_DIGITS = range(7, 16)

# Not after a letter, a digit or one of + / _ -, but after `=` (APP_KEY=..., ?sig=...); `=` after it is base64 padding.
RANDOM_RUN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}+={0,2}(?![A-Za-z0-9+/=_-])")
HEX = set("0123456789abcdefABCDEF")
MIN_BITS = 3.5                   # bits per character for a mixed run
MIN_SWITCHES = 1 / 2.2           # class switches per character for a mixed run
MIN_HEX_BITS = 3.0               # bits per character for a hex run of 32 or more


def bits(s):
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


def char_class(c):
    return "l" if c.islower() else "u" if c.isupper() else "d" if c.isdigit() else "o"


def random_looking(run):
    core = run.rstrip("=")
    if len(core) < 20:
        return False
    lower = any(c.islower() for c in core)
    upper = any(c.isupper() for c in core)
    digit = any(c.isdigit() for c in core)
    if set(core) <= HEX:
        return len(core) >= 32 and digit and (lower or upper) and bits(core) >= MIN_HEX_BITS
    if lower + upper + digit < 2:
        return False
    classes = [char_class(c) for c in core]
    switches = sum(a != b for a, b in zip(classes, classes[1:]))
    return switches >= MIN_SWITCHES * (len(core) - 1) and bits(core) >= MIN_BITS


# --- the stages ----------------------------------------------------------------------------------------------------------------

def on_segments(text, fn):
    """fn on each stretch of text between placeholders: a placeholder is never matched again."""
    out, pos = [], 0
    for m in PLACEHOLDER.finditer(text):
        if m.start() > pos:
            out.append(fn(text[pos:m.start()]))
        out.append(m.group())
        pos = m.end()
    if pos < len(text):
        out.append(fn(text[pos:]))
    return "".join(out)


def sub(text, regex, kind, clock, keep=None):
    """Each match of regex (between placeholders) as a placeholder; keep(match) says when to leave it."""
    def one(m):
        clock.tick()
        if not m.group() or (keep and keep(m)):
            return m.group()
        return cover(m.group(), kind)
    return on_segments(text, lambda s: regex.sub(one, s))


def private_keys(text, clock):
    out, pos = [], 0
    while True:
        m = BEGIN_KEY.search(text, pos)
        if not m:
            break
        clock.tick()
        if "PRIVATE KEY" not in m.group(1):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        end = END_KEY.search(text, m.end())
        stop = end.end() if end else len(text)
        out.append(text[pos:m.start()])
        out.append(cover(text[m.start():stop], "private_key"))
        pos = stop
    out.append(text[pos:])
    return "".join(out)


def headers(text, clock):
    def one(m):
        clock.tick()
        if only_placeholders(m.group(1)):
            return m.group()
        return m.group()[:m.start(1) - m.start()] + cover(m.group(1), "header")
    return HEADER.sub(one, text)


def url_passwords(text, clock):
    def one(m):
        clock.tick()
        if not m.group(2) or only_placeholders(m.group(2)):
            return m.group()
        return m.group(1) + placeholder("password") + "@"
    return URL_PASSWORD.sub(one, text)


def key_values(text, clock):
    out, pos, at = [], 0, 0
    while True:
        m = KEY.search(text, at)
        if not m:
            break
        clock.tick()
        at = m.end()
        if not SECRET_WORD.search(m.group(1).lower()):
            continue
        v = VALUE.match(text, m.end())
        if not v:
            continue
        group = next(g for g in (1, 2, 3) if v.group(g) is not None)
        value = v.group(group)
        at = v.end()
        if not value or only_placeholders(value):
            continue
        out.append(text[pos:v.start(group)])
        out.append(cover(value, "secret"))
        pos = v.end(group)
    out.append(text[pos:])
    return "".join(out)


def bearer(text, clock):
    def one(m):
        clock.tick()
        word = m.group(2)
        if word.isalpha() and (word.islower() or word.istitle()):     # "Bearer authentication failed": a word, not a token
            return m.group()
        return m.group(1) + placeholder("token")
    return on_segments(text, lambda s: BEARER.sub(one, s))


def is_ipv6(candidate):
    if candidate.count(":") < 2 or len(candidate) > IPV6_MAX:
        return False
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        return False
    return True


def find_ipv6(run):
    """(start, end) of the first IPv6 address in a run of word characters, dots and colons: the whole run, or what follows one of
    its colons (`IPv6:2001:db8::7`, `remote:fe80::1`); as written (`2001:db8::`), then without a trailing `.` or `:`, then without
    its last `:group` (a port written without brackets, `2001:db8::1:54321`, or a ninth group: the port stays, the address goes).
    Only the last characters of a long run are tried, so a run costs no more than its length."""
    n = len(run)
    starts = [0] if n <= IPV6_MAX + 8 else []
    starts += [i + 1 for i in range(max(0, n - IPV6_MAX - 9), n) if run[i] == ":" and i + 1 < n]
    for start in starts:
        tail = run[start:]
        bare = tail.rstrip(":.")
        for candidate in dict.fromkeys((tail, tail.rstrip("."), bare, bare.rpartition(":")[0])):
            if is_ipv6(candidate):
                return start, start + len(candidate)
    return None


def ipv6(text, clock):
    def one(m):
        clock.tick()
        found = find_ipv6(m.group())
        if not found:
            return m.group()
        start, end = found
        return m.group()[:start] + placeholder("ip") + m.group()[end:]
    return on_segments(text, lambda s: IPV6.sub(one, s))


def custom(text, regex, clock):
    """An `extra` pattern, line by line: a line longer than EXTRA_LINE_MAX is redacted whole, unread."""
    def one(m):
        clock.tick()
        return cover(m.group(), "custom") if m.group() else ""

    def lines(segment):
        out = []
        for line in segment.splitlines(keepends=True):
            clock.tick()
            out.append(cover(line, "custom") if len(line) > EXTRA_LINE_MAX else regex.sub(one, line))
        return "".join(out)
    return on_segments(text, lines)


def not_a_phone(m):
    return sum(c.isdigit() for c in m.group()) not in PHONE_DIGITS


def one_round(text, clock, emails, ips, phones, hosts, paths, entropy, extra):
    stages = [
        lambda t: private_keys(t, clock),
        lambda t: headers(t, clock),
        lambda t: url_passwords(t, clock),
        lambda t: key_values(t, clock),
        *[lambda t, r=r: sub(t, r, "token", clock) for r in TOKENS],
        lambda t: bearer(t, clock),
        *[lambda t, r=r: custom(t, r, clock) for r in extra],
    ]
    if emails:
        stages.append(lambda t: sub(t, EMAIL, "email", clock))
    if ips:
        stages.append(lambda t: ipv6(t, clock))
        stages.append(lambda t: sub(t, IPV4, "ip", clock))
    if paths:
        stages += [lambda t, r=r: sub(t, r, "path", clock) for r in PATHS]
    if hosts:
        stages.append(lambda t: sub(t, HOST, "host", clock, keep=lambda m: m.group(1).lower() not in TLDS))
    if phones:
        stages.append(lambda t: sub(t, PHONE, "phone", clock, keep=not_a_phone))
    if entropy:
        stages.append(lambda t: sub(t, RANDOM_RUN, "entropy", clock, keep=lambda m: not random_looking(m.group())))
    for stage in stages:
        clock.tick()
        text = stage(text)
    return text


def redact(text, *, emails=True, ips=True, phones=True, hosts=True, paths=True, entropy=True, extra=(), timeout=TIMEOUT):
    """The text with each sensitive value as `[redacted:<kind>]` (the module's docstring lists the kinds). Bytes are decoded as
    UTF-8. Raises RedactError, and gives no output, when the input is not text, an `extra` pattern is refused, a pattern fails or
    the call takes longer than `timeout` seconds."""
    text = as_text(text)
    patterns = compile_extra(extra)
    clock = Clock(timeout)
    failure = None
    try:
        for _ in range(ROUNDS):
            settled = one_round(text, clock, emails, ips, phones, hosts, paths, entropy, patterns)
            if settled == text:
                return settled
            text = settled
        failure = "the text did not settle"
    except RedactError as e:
        failure = str(e)
    except Exception as e:                                    # noqa: BLE001 - fail closed, whatever went wrong
        failure = f"a pattern failed ({type(e).__name__})"
    raise RedactError(f"redaction stopped, nothing is shown: {failure}")
