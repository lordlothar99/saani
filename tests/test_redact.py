"""saani/redact.py: what a server prints, redacted before a model reads it. Every value here is invented; token shapes are built
from pieces so that no scanner takes this file for a leak."""
import time

import pytest

from saani import redact as r
from saani.redact import RedactError, redact

GHP = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
GHO = "gh" + "o_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
GHS = "gh" + "s_" + "Q1w2E3r4T5y6U7i8O9p0A1s2D3f4G5h6J7k8"
PAT = "github" + "_pat_" + "11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOPQRSTU"
AKIA = "AK" + "IA" + "Q3EXAMPLE7WEBSHP"
SLACK = "xo" + "xb-" + "1234567890-0987654321-AbCdEfGhIjKlMnOpQrStUvWx"
JWT = "ey" + "JhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiJhY21lLXdlYnNob3AifQ" + ".c2lnbmF0dXJlLW9mLWFjbWUtd2Vic2hvcA"
KEY_BODY = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7xY4mQ9rT2vLp", "Zm9yLXRlc3RzLW9ubHktbm90LWEtcmVhbC1rZXk="]
KEY_BLOCK = "-----BEGIN " + "PRIVATE KEY-----\n" + "\n".join(KEY_BODY) + "\n-----END PRIVATE KEY-----"
RANDOM = "Xq7Lp2Rv9Tz4Kw1Nb8Hc5Jd3Mf6Gs0Ya"


def lines(text):
    return len(text.splitlines())


def leaks(value, out, size=4):
    """True when a piece of `size` characters of the value shows in the output."""
    return any(value[i:i + size] in out for i in range(len(value) - size + 1))


# --- always redacted -----------------------------------------------------------------------------------------------------------

def test_private_key_block_several_lines():
    text = "deploy of acme/webshop\n" + KEY_BLOCK + "\nnext line"
    out = redact(text)
    assert out.splitlines() == ["deploy of acme/webshop"] + ["[redacted:private_key]"] * 4 + ["next line"]
    for part in KEY_BODY:
        assert not leaks(part, out)


def test_private_key_kinds_and_truncated_block():
    rsa = "-----BEGIN RSA " + "PRIVATE KEY-----\nAAAAB3NzaC1yc2EAAAADAQABAAABAQ\n-----END RSA PRIVATE KEY-----\ntail"
    assert redact(rsa) == "[redacted:private_key]\n" * 3 + "tail"
    cut = "head\n-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmU\nb3BlbnNz"
    assert redact(cut) == "head\n" + "\n".join(["[redacted:private_key]"] * 3)


def test_a_key_block_on_one_line_and_a_public_block():
    inline = '{"key": "-----BEGIN ' + 'PRIVATE KEY-----\\nMIIEvQIBADAN\\n-----END PRIVATE KEY-----\\n"}'
    assert "MIIEvQ" not in redact(inline)
    cert = "-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ\n-----END CERTIFICATE-----"
    assert redact(cert, entropy=False) == cert


@pytest.mark.parametrize("line, kept", [
    ("Authorization: Basic YWNtZTpzM2NyM3Q=", "Authorization: "),
    ("> authorization: token abc123", "> authorization: "),
    ("Proxy-Authorization: Basic Zm9vOmJhcg==", "Proxy-Authorization: "),
    ("Cookie: session=4f2a9c; cart=acme", "Cookie: "),
    ("Set-Cookie: sid=31d4d96e407aad42; Path=/; Secure", "Set-Cookie: "),
    ('{"Authorization": "Bearer abc.def"}', '{"Authorization": '),
    ("HTTP_AUTHORIZATION=Basic YWNtZTpzM2NyM3Q=", "HTTP_AUTHORIZATION="),
    ("HTTP_COOKIE=sessionid=4f2a9c", "HTTP_COOKIE="),
])
def test_header_values(line, kept):
    assert redact(line) == kept + "[redacted:header]"


def test_password_in_a_url():
    text = "connecting to postgres://webshop:s3cr3t-Pass@db.example.com:5432/shop"
    out = redact(text, hosts=False)
    assert out == "connecting to postgres://webshop:[redacted:password]@db.example.com:5432/shop"
    assert redact("https://acme:p@ss@example.com/x", hosts=False, paths=False) == "https://acme:[redacted:password]@example.com/x"


@pytest.mark.parametrize("emails", [True, False])
def test_password_with_a_slash_in_a_url(emails):
    out = redact("postgres://webshop:ab/cd+ef@db.example.com/shop", emails=emails)
    assert out == "postgres://webshop:[redacted:password]@[redacted:host][redacted:path]"


@pytest.mark.parametrize("text, out", [
    ("DB_PASSWORD=hunter2", "DB_PASSWORD=[redacted:secret]"),
    ("passwd: hunter2", "passwd: [redacted:secret]"),
    ("ssh passphrase = correct horse", "ssh passphrase = [redacted:secret]"),
    ("client_secret=abc", "client_secret=[redacted:secret]"),
    ("GITHUB_TOKEN=abc", "GITHUB_TOKEN=[redacted:secret]"),
    ("api_key: abc", "api_key: [redacted:secret]"),
    ("X-ApiKey: abc", "X-ApiKey: [redacted:secret]"),
    ("credential=abc", "credential=[redacted:secret]"),
    ("private_key=abc", "private_key=[redacted:secret]"),
    ('{"password": "hunter2", "user": "acme"}', '{"password": "[redacted:secret]", "user": "acme"}'),
    ("{'token': 'abc', 'n': 1}", "{'token': '[redacted:secret]', 'n': 1}"),
    ("Server=db;User Id=acme;Password=hunter2;", "Server=db;User Id=acme;Password=[redacted:secret]"),
    ("--token=abc", "--token=[redacted:secret]"),
])
def test_value_after_a_secret_key(text, out):
    assert redact(text, hosts=False) == out


def test_a_plain_key_is_kept_and_a_secret_after_it_found():
    assert redact("user=acme status: ok") == "user=acme status: ok"
    assert redact("user: acme password=hunter2") == "user: acme password=[redacted:secret]"


@pytest.mark.parametrize("token", [GHP, GHO, GHS, PAT, AKIA, SLACK, JWT])
def test_known_token_shapes(token):
    out = redact(f"2026-11-29 12:00:01 INFO webshop using {token} for the sync")
    assert out == "2026-11-29 12:00:01 INFO webshop using [redacted:token] for the sync"


def test_bearer_run():
    assert redact("curl -H 'X: Bearer 9f86d081884c7d659a2feaa0c55ad015' x", entropy=False) == "curl -H 'X: Bearer [redacted:token]' x"
    assert redact("Bearer authentication failed") == "Bearer authentication failed"
    assert redact("Bearer Authentication failed") == "Bearer Authentication failed"
    assert redact("Bearer AbCdEfGhIjKlMnOpQrStUvWx", entropy=False) == "Bearer [redacted:token]"


def test_secret_at_the_end_with_no_newline():
    assert redact("ok\ntoken: " + GHP) == "ok\ntoken: [redacted:secret]"
    assert redact("ok\nusing " + GHP) == "ok\nusing [redacted:token]"


def test_secrets_ignore_the_switches():
    off = dict(emails=False, ips=False, phones=False, hosts=False, paths=False, entropy=False)
    text = f"password=hunter2\nAuthorization: Basic Zm9v\n{GHP}\n{KEY_BLOCK}"
    out = redact(text, **off)
    assert "hunter2" not in out and "Zm9v" not in out and GHP not in out and "MIIE" not in out


# --- the switches --------------------------------------------------------------------------------------------------------------

def test_emails():
    text = "order 42 for shopper@example.com shipped"
    assert redact(text) == "order 42 for [redacted:email] shipped"
    assert redact(text, emails=False) == text


def test_ips():
    text = "from 203.0.113.7:8443 and 2001:db8::7 and [2001:db8::1]:80 via ip:2001:db8:0:0:0:0:0:1"
    assert redact(text) == "from [redacted:ip]:8443 and [redacted:ip] and [[redacted:ip]]:80 via ip:[redacted:ip]"
    assert redact(text, ips=False, paths=False) == text


@pytest.mark.parametrize("text, out", [
    ("[IPv6:2001:db8::7]", "[IPv6:[redacted:ip]]"),
    ("ipv6:2001:db8::7", "ipv6:[redacted:ip]"),
    ("remote:2001:db8::7 up", "remote:[redacted:ip] up"),
    ("src:2001:db8::7", "src:[redacted:ip]"),
    ("node:fe80::1.", "node:[redacted:ip]."),
    ("prefix 2001:db8::", "prefix [redacted:ip]"),
    ("route 2001:db8:abcd::/48", "route [redacted:ip]/48"),
])
def test_ipv6_after_a_word_and_ending_in_two_colons(text, out):
    assert redact(text, paths=False) == out


@pytest.mark.parametrize("text, out", [
    ("client 2001:db8::1:54321 closed", "client [redacted:ip]:54321 closed"),
    ("old 2001:db8:0:0:0:0:0:1:443 x", "old [redacted:ip]:443 x"),
    ("peer remote:2001:db8:1234:5678:9abc:def0:1234:5678:65535.", "peer remote:[redacted:ip]:65535."),
    ("at [2001:db8::1]:80", "at [[redacted:ip]]:80"),
    ("at 2001:db8::1:8080", "at [redacted:ip]"),                  # itself a valid address: all of it goes
])
def test_ipv6_with_a_port_without_brackets(text, out):
    assert redact(text, paths=False) == out


def test_ip_like_values_that_are_not_ips():
    text = "version 1.2.3.4.5 at 12:30:45, mac aa:bb:cc:dd:ee:ff, 999.1.1.1"
    assert redact(text) == text


@pytest.mark.parametrize("number", [                           # ranges kept for fiction: US 555-01xx, UK 020 7946 0xxx and
    "+1 555 555 0123", "+15555550123", "(555) 555-0123", "555-555-0123", "555.555.0123", "555-0123",   # 07700 900xxx, Sweden
    "+46 70 174 06 05", "+46 (0)70 174 06 05", "070-174 06 05", "0701740605", "08-465 004 05",           # 070-174 06 xx and
    "+44 20 7946 0958", "+44 (0)20 7946 0958", "020 7946 0958", "07700 900123", "+44 7700 900123",       # 08-465 004 xx, France
    "06 39 98 12 34",                                                                                       # 06 39 98 xx xx
])
def test_phones(number):
    assert redact(f"call {number} today") == "call [redacted:phone] today"
    assert redact(f"call {number} today", phones=False) == f"call {number} today"


def test_numbers_that_are_not_phones():
    text = "on 2026-11-29 at 12:00, order 123456789, took 1732838400123 ms, id 4f2a-1234-5678, 29-11-2026, rows 01 02 03"
    assert redact(text) == text


def test_hosts():
    text = "GET https://api.example.com:443 from cdn.example.org, internal db01.webshop.internal"
    assert redact(text) == "GET https://[redacted:host]:443 from [redacted:host], internal [redacted:host]"
    assert redact(text, hosts=False) == text


def test_names_that_are_not_hosts():
    text = "see README.md, main.py, config.json, map.html, os.path.join, self.id, logging.handlers, v1.2"
    assert redact(text) == text


@pytest.mark.parametrize("path", [
    "/var/www/webshop/releases/42", "~/webshop/.env.example", "./run.sh", "../shared/log", "C:\\srv\\acme\\webshop",
    "C:/srv/acme/webshop", "\\\\fileserver\\share\\webshop", "D:\\",
])
def test_paths(path):
    assert redact(f"open {path} failed", hosts=False) == "open [redacted:path] failed"
    assert redact(f"open {path} failed", paths=False, hosts=False, entropy=False) == f"open {path} failed"


def test_file_url_and_url_path():
    assert redact("read file:///etc/webshop.conf") == "read file:[redacted:path]"
    assert redact('"GET /api/orders/42 HTTP/1.1" 500') == '"GET [redacted:path] HTTP/1.1" 500'


def test_slashes_that_are_not_paths():
    text = "and/or 1/2 km/h 29/11/2026 a / b"
    assert redact(text) == text


def test_entropy():
    text = f"cache key {RANDOM} expired; sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    assert redact(text) == "cache key [redacted:entropy] expired; sha256 [redacted:entropy]"
    assert redact(text, entropy=False) == text


@pytest.mark.parametrize("text, out", [
    (f"APP_KEY={RANDOM}", "APP_KEY=[redacted:entropy]"),
    (f"ENCRYPTION_KEY={RANDOM}==", "ENCRYPTION_KEY=[redacted:entropy]"),
    (f"GET ?sig={RANDOM}&x=1", "GET ?sig=[redacted:entropy]&x=1"),
])
def test_entropy_right_after_an_equals_sign(text, out):
    assert redact(text) == out


def test_entropy_keeps_ordinary_strings():
    text = ("id 550e8400-e29b-41d4-a716-446655440000, Base64EncoderV2Factory, a_long_snake_case_identifier_here, "
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ, 12345678901234567890123, aaaaaaaaaaaaaaaaaaaaaaaa, commit 4f2a9c1")
    assert redact(text) == text


def test_extra():
    text = "order ORD-000123 for Jane Doe"
    out = redact(text, extra=[r"ORD-\d+", r"Jane Doe"])
    assert out == "order [redacted:custom] for [redacted:custom]"
    assert redact(text, extra=()) == text


def test_extra_reads_line_by_line():
    text = "begin\nsecret-a\nsecret-b\nend"
    assert redact(text, extra=[r"secret-a\nsecret-b"]) == text
    assert redact(text, extra=[r"secret-\w\s*"]) == "begin\n[redacted:custom]\n[redacted:custom]\nend"


def test_extra_redacts_a_long_line_whole():
    text = "short ORD-1\n" + "x" * 3000 + " ORD-2\nend"
    assert redact(text, extra=[r"ORD-\d+"], entropy=False) == "short [redacted:custom]\n[redacted:custom]\nend"


@pytest.mark.parametrize("pattern", [r"\w+@\w+", r"\d+-\d+", r".*id=.*;"])
def test_extra_quadratic_pattern_on_a_long_line_ends(pattern):
    line = ("a1" * 1023 + "\n") * 10 + "x" * 100_000                # lines just under the cap, then one far over it
    start = time.monotonic()
    out = redact(line, extra=[pattern], entropy=False)
    assert time.monotonic() - start < 30
    assert lines(out) == lines(line)


def test_bad_extra_names_its_position_never_the_pattern_or_text():
    with pytest.raises(RedactError) as e:
        redact("Jane Doe shopper@example.com", extra=[r"ok", r"Jane(Doe"])
    message = str(e.value)
    assert "extra pattern 2" in message and "Jane" not in message and "shopper" not in message
    assert e.value.__context__ is None and e.value.__cause__ is None


@pytest.mark.parametrize("pattern", [r"(a+)+$", r"(?:\d*)*x", r"(a|aa)*b", r"(x)\1", r"(?P<n>x)(?P=n)", r"([a-z]+){2,}"])
def test_extra_that_backtracks_without_end_is_refused(pattern):
    with pytest.raises(RedactError, match="extra pattern 1"):
        redact("text", extra=[pattern])


# Each would hang on "a" * 40 + "!" if taken; the text here is short, so even a pattern let through by mistake ends at once.
@pytest.mark.parametrize("pattern", [r"(?x)(a+) +$", "(?x)(?:a+ #)\n)+", r"(?x:(a+) +)$", r"(?ix)(a+) +$", r"(?i:(?x:a+) +)"])
def test_extra_with_the_verbose_flag_is_refused(pattern):
    with pytest.raises(RedactError, match="extra pattern 2: the verbose flag") as e:
        redact("a!", extra=[r"ORD-\d+", pattern])
    assert "a+" not in str(e.value)


@pytest.mark.parametrize("pattern", [r"(?-x:a b)", r"(?i)x\(?x\)", r"[(?x)]+"])
def test_extra_that_only_looks_verbose_is_taken(pattern):
    redact("text", extra=[pattern])


@pytest.mark.parametrize("pattern", [r"ORD-\d+", r"(?i)jane doe", r"(?:cust|client)-\d{6}", r"[A-Z]{2}\d{4}", r"(?P<id>x)-\d+"])
def test_extra_with_a_fine_shape_is_taken(pattern):
    redact("text", extra=[pattern])


@pytest.mark.parametrize("extra", [r"ORD-\d+", None, 42])
def test_extra_must_be_a_list(extra):
    with pytest.raises(RedactError, match="list"):
        redact("text", extra=extra)


@pytest.mark.parametrize("pattern", [r"a{4294967296}", "(" * 10000 + ")" * 10000])
def test_extra_that_breaks_the_compiler_is_refused(pattern):
    with pytest.raises(RedactError, match="extra pattern 1"):
        redact("text", extra=[pattern])


# --- structure -----------------------------------------------------------------------------------------------------------------

SAMPLE = "\r\n".join([                                          # no word of a value elsewhere: the leak check reads 4 characters
    "2026-11-29T12:00:01Z deploy of release 42",
    "env: DB_PASSWORD=hunter2 API_KEY='abc def'",
    f"push with {GHP} as shopper@example.com from 203.0.113.7",
    "Authorization: Bearer " + JWT,
    KEY_BLOCK.replace("\n", "\r\n"),
    "url https://acme:p4ss@api.example.com/v1/orders?id=42",
    f"call +1 555 555 0123, path /srv/shop/current, key {RANDOM}",
    "",
    "order ORD-000123 done",
])


def test_idempotent():
    once = redact(SAMPLE, extra=[r"ORD-\d+"])
    assert redact(once, extra=[r"ORD-\d+"]) == once
    for kind in ("token", "email", "ip", "header", "secret", "private_key", "password", "host", "path", "phone", "entropy", "custom"):
        assert f"[redacted:{kind}]" in once


def test_line_count_kept():
    out = redact(SAMPLE, extra=[r"ORD-\d+"])
    assert lines(out) == lines(SAMPLE)
    assert out.count("\r\n") == SAMPLE.count("\r\n")


def test_no_placeholder_shows_its_value():
    out = redact(SAMPLE, extra=[r"ORD-\d+"])
    for value in ["hunter2", "abc def", GHP, "shopper@example.com", "203.0.113.7", JWT, *KEY_BODY, "p4ss", "api.example.com",
                  "/srv/shop/current", "555 555 0123", RANDOM, "ORD-000123"]:
        assert not leaks(value, out), value


def test_placeholder_does_not_depend_on_the_value():
    short, long = redact("password=a"), redact("password=" + "Zq9" * 40)
    assert short == long == "password=[redacted:secret]"
    assert redact("x " + GHP) == redact("x " + GHO)


# --- fail closed ---------------------------------------------------------------------------------------------------------------

def test_bytes_are_decoded():
    assert redact("mail shopper@example.com".encode()) == "mail [redacted:email]"


@pytest.mark.parametrize("data", [b"ELF\x00\x01\x02 shopper@example.com", "text\x00with a NUL", bytes(range(128, 256)) * 4,
                                  "ok " + "\ufffd" * 5 + " shopper@example.com"])
def test_binary_input_is_refused(data):
    with pytest.raises(RedactError) as e:
        redact(data)
    assert "shopper" not in str(e.value)


def test_a_little_bad_utf8_is_taken():
    assert redact(b"caf\xe9 " + b"x" * 200) == "caf\ufffd " + "x" * 200


def test_not_text_is_refused():
    with pytest.raises(RedactError):
        redact(42)


def test_too_long_gives_no_output():
    with pytest.raises(RedactError, match="too long"):
        redact("shopper@example.com", timeout=-1)


class Broken:
    def sub(self, repl, text):
        raise ValueError(f"cannot read {text}")


def test_a_pattern_that_raises_gives_no_output(monkeypatch):
    monkeypatch.setattr(r, "EMAIL", Broken())
    with pytest.raises(RedactError) as e:
        redact("mail shopper@example.com")
    assert "shopper" not in str(e.value) and "ValueError" in str(e.value)
    assert e.value.__context__ is None


MB = 1_000_000


@pytest.mark.parametrize("unit", [
    "a", "a.", "a@", "1.", "0", "+1", "+12345678 ", "eyJ", "/a", "C:\\", "a:", "f:", "1:", "token=", "-----BEGIN PRIVATE KEY-----",
    "Bearer ", "x://", "[redacted:x]", "aA1+", "555-", "(555) ", "ab.ab", "ghp_", "\\\\a", "~/", "a b ", "password",
    "http://a:b", "AKIAAAAA", "a-a-", "\"", "=", "%",
])
def test_one_megabyte_line_is_linear(unit):
    line = unit * (MB // len(unit))
    start = time.monotonic()
    out = redact(line, extra=[r"ORD-\d+"])
    assert time.monotonic() - start < 20
    assert lines(out) == lines(line)
