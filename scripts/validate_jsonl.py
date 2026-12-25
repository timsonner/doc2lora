#!/usr/bin/env python3
"""Fail-closed pre-train hygiene gate for the daily conversation-to-LoRA pipeline.

Gate version: 2.0.0

Default mode is STRICT and FAIL-CLOSED:
  * The local denylist (default ./denylist.local.json, next to this script) must load,
    unless --no-denylist is passed explicitly (synthetic CI testing only).
  * Malformed JSON or an unreadable input aborts the whole run (exit 2), no approved output.
  * Any pair failing any check is QUARANTINED. If >= 1 pair is quarantined, exit 1 and
    no approved file / PASS receipt is written, unless --allow-partial is given
    (then only clean pairs are written and the receipt says PARTIAL).
  * The input file is never modified.
  * Reports never contain raw matched values, only [REDACTED:CATEGORY] markers.

Exit codes: 0 = all pairs passed (or receipt verified), 1 = >= 1 pair quarantined
(or receipt verification failed), 2 = gate could not run safely (missing denylist,
unreadable/corrupt input, bad arguments, output path collision).

Usage:
  python3 validate_jsonl.py INPUT.jsonl [--denylist PATH | --no-denylist]
        [--approved-out clean.jsonl] [--allow-partial]
        [--quarantine-out quarantine_report.json] [--report-out quarantine_report.md]
        [--types taxonomy.json] [--allow-doc-ips] [--min-quality 0.7]
  python3 validate_jsonl.py --verify-receipt clean.jsonl
"""
import argparse
import datetime
import hashlib
import ipaddress
import json
import math
import os
import re
import sys
from collections import Counter

GATE_VERSION = "2.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DENYLIST = os.path.join(HERE, "denylist.local.json")

REQUIRED = {
    "id": str, "source_type": str, "quality_score": (int, float), "captured_date": str,
    "pii_scrubbed": bool, "has_verified_outcome": bool, "messages": list,
}
DEFAULT_TYPES = {"software_dev", "cyber_security", "homelab_ops", "model_training",
                 "content", "research", "genealogy", "finance"}

DOC_V4 = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
DOC_V6 = [ipaddress.ip_network("2001:db8::/32")]

# ---------------------------------------------------------------- generic rules
# Each rule: (rule_id, category, compiled regex). Denylist rules are added at runtime.
RULES = [
    # PII
    ("PII_EMAIL", "EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    ("PII_PHONE", "PHONE", re.compile(r"(?<![\w.])(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\w)")),
    ("PII_SSN", "SSN", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    ("PII_CARD", "CARD", re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")),
    ("PII_ACCOUNT_NUMBER", "ACCOUNT", re.compile(r"(?i)\b(?:account|acct|routing|iban)\b[^\n]{0,20}?\d[\d -]{5,}\d")),
    ("PII_IBAN", "ACCOUNT", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")),
    ("PII_BALANCE", "BALANCE", re.compile(r"[$€£]\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP)\b")),
    ("PII_DOB", "DOB", re.compile(r"(?i)\b(?:dob|date of birth|born on)\b\s*[:\-]?\s*\d")),
    ("PII_STREET_ADDRESS", "ADDRESS", re.compile(r"\b\d{1,6}\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl)\b\.?")),
    # Hostnames / internal domains (generic)
    ("HOST_INTERNAL_SUFFIX", "HOSTNAME", re.compile(r"(?i)\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:local|lan|home\.arpa|internal|corp|intranet|home|ts\.net)\b")),
    ("HOST_USER_AT_HOST", "HOSTNAME", re.compile(r"(?<![\w.+-])[a-z_][a-z0-9_.-]{0,31}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?!\.[A-Za-z0-9-])(?![\w-])")),
    ("HOST_SSH_TARGET", "HOSTNAME", re.compile(r"\b(?:ssh|scp|sftp|rsync)\b(?:\s+-\S+(?:\s+\S+)?)*\s+(?:[a-z_][a-z0-9_.-]*@)?([A-Za-z][A-Za-z0-9-]{1,62})(?=[\s:'\"]|$)")),
    # MAC addresses
    ("MAC_COLON", "MAC", re.compile(r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Za-z:])")),
    ("MAC_COLON_EUI64", "MAC", re.compile(r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{2}:){7}[0-9A-Fa-f]{2}(?![0-9A-Za-z:])")),
    ("MAC_HYPHEN", "MAC", re.compile(r"(?<![0-9A-Za-z-])(?:[0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}(?![0-9A-Za-z-])")),
    ("MAC_HYPHEN_EUI64", "MAC", re.compile(r"(?<![0-9A-Za-z-])(?:[0-9A-Fa-f]{2}-){7}[0-9A-Fa-f]{2}(?![0-9A-Za-z-])")),
    ("MAC_CISCO_DOT", "MAC", re.compile(r"(?<![0-9A-Za-z.])(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}(?![0-9A-Za-z.])")),
    # Tailnet / overlay identifiers
    ("OVERLAY_IFACE", "TAILNET", re.compile(r"(?i)\b(?:tailscale0|tailscale\d+|(?:zt0|zt[a-z0-9]{6,})|wg\d+)\b")),
    ("OVERLAY_MAGICDNS", "TAILNET", re.compile(r"(?i)\bmagicdns\b|\b[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b")),
    ("OVERLAY_WG_KEYS", "TAILNET", re.compile(r"(?i)\b(?:PrivateKey|PublicKey|PresharedKey)\s*=\s*\S+|\bEndpoint\s*=\s*\S+:\d+")),
    # Secrets / credentials
    ("SECRET_OPENAI_SK", "SECRET", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("SECRET_HF", "SECRET", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("SECRET_GITHUB", "SECRET", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("SECRET_AWS", "SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("SECRET_GOOGLE", "SECRET", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("SECRET_SLACK", "SECRET", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("SECRET_JWT", "SECRET", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")),
    ("SECRET_BEARER", "SECRET", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("SECRET_BASIC_AUTH", "SECRET", re.compile(r"(?i)\bAuthorization\s*:\s*Basic\s+[A-Za-z0-9+/=]{4,}|\bBasic\s+[A-Za-z0-9+/]{8,}={0,2}(?=\s|$)")),
    ("SECRET_PRIVATE_KEY", "SECRET", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")),
    ("SECRET_URL_CREDS", "SECRET", re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]+:[^\s/@]+@")),
    ("SECRET_ASSIGNMENT", "SECRET", re.compile(r"(?i)\b(?:[A-Z0-9_]*(?:password|passwd|pwd|api[_-]?key|apikey|token|secret|private[_-]?key|access[_-]?key|client[_-]?secret)[A-Z0-9_]*)\s*[:=]\s*['\"]?[^\s'\"]{4,}")),
    ("SECRET_NPM_PYPI", "SECRET", re.compile(r"\bnpm_[A-Za-z0-9]{30,}|\bpypi-[A-Za-z0-9_-]{16,}")),
    # Internal path structures
    ("PATH_HOME_USER", "INTERNAL_PATH", re.compile(r"(?<![\w/])/home/[^\s\x60'\"<>|]+")),
    ("PATH_MAC_USERS", "INTERNAL_PATH", re.compile(r"(?<![\w/])/Users/[^\s\x60'\"<>|]+")),
    ("PATH_WIN_USERS", "INTERNAL_PATH", re.compile(r"(?i)\b[A-Z]:\\+Users\\+[^\s\x60'\"<>|]+")),
    ("PATH_MNT", "INTERNAL_PATH", re.compile(r"(?<![\w/])/mnt/[^\s\x60'\"<>|]+")),
    ("PATH_CURSOR", "INTERNAL_PATH", re.compile(r"(?<![\w/])/cursor(?:/[^\s\x60'\"<>|]+)?(?![\w-])")),
    ("PATH_WORKSPACE", "INTERNAL_PATH", re.compile(r"(?<![\w/])/workspace(?:/[^\s\x60'\"<>|]+)?(?![\w-])")),
    ("PATH_OPT_CURSOR", "INTERNAL_PATH", re.compile(r"(?<![\w/])/opt/cursor(?:/[^\s\x60'\"<>|]+)?")),
    ("PATH_ROOT", "INTERNAL_PATH", re.compile(r"(?<![\w/])/root(?:/[^\s\x60'\"<>|]+)?(?![\w-])")),
    ("PATH_ETC_SENSITIVE", "INTERNAL_PATH", re.compile(r"(?<![\w/])/etc/(?:wireguard|ssh)(?:/[^\s\x60'\"<>|]+)?")),
    ("PATH_TILDE_SENSITIVE", "INTERNAL_PATH", re.compile(r"~[/\\]\.(?:ssh|hermes|opencode|aws|gnupg|config[/\\]systemd)(?:[/\\][^\s\x60'\"<>|]+)?")),
]

IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w)(?!\.\d)")
IPV6_CAND_RE = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){1,7}(?::|(?:\d{1,3}\.){3}\d{1,3}|[0-9A-Fa-f]{0,4})(?:%[A-Za-z0-9_.-]+)?(?![\w:])")
ENTROPY_TOKEN_RE = re.compile(r"(?<![\w/+=-])[A-Za-z0-9+/_-]{32,}={0,2}(?![\w/+=-])")
UUID_RE = re.compile(r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HEX_RE = re.compile(r"(?i)^[0-9a-f]+$")
PLACEHOLDER_VALUE_RE = re.compile(r"^(?:<[^>]*>|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\[REDACTED[^\]]*\]|your[_-].*|xxx+|\*+|\.\.\.)$", re.I)
REFUSAL_RE = re.compile(r"(?i)\b(i can(?:no|')t (?:help|assist)(?: with)?|i'm not able to (?:help|assist)|i cannot (?:help|assist)|as an ai(?: language model)?,? i|i must decline|i won't be able to help)\b")

MAX_PAIR_CHARS = 24000
MIN_ASSISTANT_CHARS = 2


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_denver():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("America/Denver")).isoformat(timespec="seconds")
    except Exception:
        return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def shannon(s):
    if not s:
        return 0.0
    c = Counter(s)
    n = len(s)
    return -sum(v / n * math.log2(v / n) for v in c.values())


class Finding:
    __slots__ = ("rule_id", "category", "start", "end")

    def __init__(self, rule_id, category, start, end):
        self.rule_id, self.category, self.start, self.end = rule_id, category, start, end


# ---------------------------------------------------------------- denylist
class DenylistError(Exception):
    pass


def load_denylist(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise DenylistError("denylist file missing")
    except (OSError, json.JSONDecodeError):
        raise DenylistError("denylist file unreadable or not valid JSON")
    if not isinstance(data, dict):
        raise DenylistError("denylist must be a JSON object")
    groups = {
        "hostnames": "HOSTNAME",
        "domains": "HOSTNAME",
        "usernames": "USERNAME",
        "personal_names": "PERSONAL_NAME",
        "extra_terms": "DENYLIST_TERM",
    }
    terms = []
    for key, cat in groups.items():
        vals = data.get(key, [])
        if not isinstance(vals, list) or not all(isinstance(v, str) for v in vals):
            raise DenylistError("denylist group %s must be a list of strings" % key)
        for v in vals:
            v = v.strip()
            if len(v) >= 2:
                terms.append((v, cat))
    if not terms:
        raise DenylistError("denylist contains no entries")
    mode = os.stat(path).st_mode & 0o777
    info = {
        "loaded": True,
        "entry_count": len(terms),
        "sha256": sha256_file(path),
        "mode_ok_0600": mode == 0o600,
        "mode": oct(mode),
    }
    rules = []
    for v, cat in terms:
        rx = re.compile(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])", re.I)
        rules.append(("DENYLIST_" + cat, cat, rx))
    return rules, info


# ---------------------------------------------------------------- scanning
def scan_text(text, deny_rules, allow_doc_ips):
    found = []
    for rule_id, cat, rx in RULES + deny_rules:
        for m in rx.finditer(text):
            if rule_id == "SECRET_ASSIGNMENT":
                val = re.split(r"[:=]", m.group(0), 1)[1].strip().strip("'\"")
                if PLACEHOLDER_VALUE_RE.match(val):
                    continue
            if rule_id == "HOST_SSH_TARGET":
                target = m.group(1).lower()
                if target in {"-", "help"}:
                    continue
            found.append(Finding(rule_id, cat, m.start(), m.end()))
    # IPv4 via ipaddress
    for m in IPV4_RE.finditer(text):
        try:
            ip = ipaddress.IPv4Address(m.group(0))
        except ValueError:
            continue
        if allow_doc_ips and any(ip in n for n in DOC_V4):
            continue
        cat = "IPV4"
        if ip in ipaddress.ip_network("100.64.0.0/10"):
            found.append(Finding("TAILNET_CGNAT_IPV4", "TAILNET", m.start(), m.end()))
        found.append(Finding("IPV4_ANY", cat, m.start(), m.end()))
    # IPv6 via ipaddress; timestamps (09:18:00) and C++ scope (std::cout) fail parsing
    for m in IPV6_CAND_RE.finditer(text):
        tok = m.group(0)
        core = tok.split("%")[0]
        if core.count(":") < 2:
            continue
        try:
            ip = ipaddress.IPv6Address(core)
        except ValueError:
            continue
        if allow_doc_ips and any(ip in n for n in DOC_V6):
            continue
        if ip in ipaddress.ip_network("fd7a:115c:a1e0::/48"):
            found.append(Finding("TAILNET_IPV6", "TAILNET", m.start(), m.end()))
        found.append(Finding("IPV6_ANY", "IPV6", m.start(), m.end()))
    # High-entropy tokens
    for m in ENTROPY_TOKEN_RE.finditer(text):
        tok = m.group(0)
        if UUID_RE.match(tok):
            found.append(Finding("ENTROPY_UUID", "HIGH_ENTROPY", m.start(), m.end()))
            continue
        classes = sum(bool(re.search(p, tok)) for p in (r"[a-z]", r"[A-Z]", r"\d"))
        if classes < 2:
            continue
        if HEX_RE.match(tok):
            if len(tok) >= 32:
                found.append(Finding("ENTROPY_HEX_HASH", "HIGH_ENTROPY", m.start(), m.end()))
            continue
        if "/" in tok or "+" in tok:  # base64-ish; skip filesystem/URL paths
            if tok.startswith(("/", "~", ".", "$")) or tok.count("/") >= 2 or re.search(r"\.[A-Za-z0-9]{1,5}$", tok):
                continue
            if len(tok) >= 32 and classes >= 2 and shannon(tok) >= 4.0:
                found.append(Finding("ENTROPY_BASE64", "HIGH_ENTROPY", m.start(), m.end()))
            continue
        if len(tok) >= 32 and classes == 3 and shannon(tok) >= 4.2:
            found.append(Finding("ENTROPY_MIXED_TOKEN", "HIGH_ENTROPY", m.start(), m.end()))
    # de-duplicate identical spans/rules
    uniq = {}
    for f in found:
        uniq[(f.rule_id, f.start, f.end)] = f
    return sorted(uniq.values(), key=lambda f: (f.start, f.rule_id))


def redact(text, findings):
    """Replace sensitive spans with [REDACTED:CATEGORY]; never returns raw values."""
    spans = []
    for f in sorted(findings, key=lambda f: (f.start, -(f.end - f.start))):
        if spans and f.start < spans[-1][1]:
            s, e, c = spans[-1]
            spans[-1] = (s, max(e, f.end), c)
        else:
            spans.append((f.start, f.end, f.category))
    out, pos, marks = [], 0, []
    for s, e, c in spans:
        out.append(text[pos:s])
        mark = "[REDACTED:%s]" % c
        out.append(mark)
        marks.append((sum(len(x) for x in out[:-1]), mark))
        pos = e
    out.append(text[pos:])
    red = "".join(out)
    return red, marks


def context_markers(text, findings, width=40, limit=5):
    red, marks = redact(text, findings)
    ctxs = []
    for pos, mark in marks[:limit]:
        a = max(0, pos - width)
        b = min(len(red), pos + len(mark) + width)
        snippet = red[a:b].replace("\n", " ")
        ctxs.append(("…" if a > 0 else "") + snippet + ("…" if b < len(red) else ""))
    return ctxs


def norm(s):
    return re.sub(r"\s+", " ", s.strip().lower())


def shingles(s, k=5):
    w = norm(s).split()
    if len(w) < k:
        return {" ".join(w)}
    return {" ".join(w[i:i + k]) for i in range(len(w) - k + 1)}


# ---------------------------------------------------------------- receipt
def verify_receipt(clean_path):
    rp = clean_path + ".gate.json"
    problems = []
    if not os.path.isfile(clean_path):
        problems.append("approved file missing")
    if not os.path.isfile(rp):
        problems.append("receipt missing")
    if problems:
        print("VERIFY FAIL:", "; ".join(problems))
        return 1
    try:
        rec = json.load(open(rp, encoding="utf-8"))
    except Exception:
        print("VERIFY FAIL: receipt unreadable")
        return 1
    if rec.get("status") != "PASS":
        problems.append("receipt status is %s (only PASS is trainable)" % rec.get("status"))
    if rec.get("approved_sha256") != sha256_file(clean_path):
        problems.append("approved file SHA256 does not match receipt (tampered or stale)")
    if rec.get("gate_sha256") != sha256_file(os.path.abspath(__file__)):
        problems.append("gate script SHA256 differs from receipt (gate changed since approval)")
    if rec.get("quarantine_count", 0) != 0:
        problems.append("receipt records quarantined pairs")
    dl = rec.get("denylist", {})
    if dl.get("loaded"):
        p = dl.get("path")
        if not p or not os.path.isfile(p) or sha256_file(p) != dl.get("sha256"):
            problems.append("denylist missing or changed since approval")
    if problems:
        print("VERIFY FAIL:", "; ".join(problems))
        return 1
    print("VERIFY PASS: %s matches its receipt (%d pairs, gate %s)" % (clean_path, rec.get("pass_count", -1), rec.get("gate_version")))
    return 0


# ---------------------------------------------------------------- main gate
def abort(msg):
    print("GATE ABORT (fail-closed):", msg)
    return 2


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fail-closed pre-train hygiene gate for conversation JSONL.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("input", nargs="?", help="input JSONL (never modified)")
    ap.add_argument("--denylist", default=DEFAULT_DENYLIST)
    ap.add_argument("--no-denylist", action="store_true", help="synthetic CI testing only: run without the local denylist")
    ap.add_argument("--approved-out")
    ap.add_argument("--allow-partial", action="store_true", help="write approved file with clean pairs even if some are quarantined (receipt status PARTIAL)")
    ap.add_argument("--quarantine-out")
    ap.add_argument("--report-out")
    ap.add_argument("--types")
    ap.add_argument("--allow-doc-ips", action="store_true", help="allow RFC 5737 / RFC 3849 documentation IPs")
    ap.add_argument("--min-quality", type=float, default=None)
    ap.add_argument("--verify-receipt")
    a = ap.parse_args(argv)

    if a.verify_receipt:
        return verify_receipt(a.verify_receipt)
    if not a.input:
        ap.print_help()
        return 2

    in_abs = os.path.abspath(a.input)
    for out in (a.approved_out, a.quarantine_out, a.report_out):
        if out and os.path.abspath(out) == in_abs:
            return abort("output path equals input path; refusing to modify input")
    if a.approved_out and os.path.abspath(a.approved_out) + ".gate.json" == in_abs:
        return abort("receipt path equals input path")

    # denylist (fail-closed)
    if a.no_denylist:
        deny_rules, dl_info = [], {"loaded": False, "entry_count": 0, "sha256": None, "note": "--no-denylist (synthetic testing)"}
    else:
        try:
            deny_rules, dl_info = load_denylist(a.denylist)
            dl_info["path"] = os.path.abspath(a.denylist)
        except DenylistError as e:
            return abort(str(e) + "; pass --no-denylist only for synthetic testing")

    types = DEFAULT_TYPES
    if a.types:
        try:
            types = {t["key"] for t in json.load(open(a.types))["types"] if not t["key"].startswith("_")}
        except Exception:
            return abort("taxonomy file unreadable")

    if not os.path.isfile(a.input):
        return abort("input file missing")
    try:
        raw = open(a.input, encoding="utf-8").read()
    except Exception:
        return abort("input file unreadable")
    input_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    rows = []
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return abort("line %d is malformed JSON; fix the file and re-run" % n)
        if not isinstance(obj, dict):
            return abort("line %d is not a JSON object" % n)
        rows.append((n, obj))

    results = []  # (n, obj, findings_by_field, structural list)
    ids, hashes, shs = {}, {}, []
    for n, r in rows:
        structural = []
        for k, t in REQUIRED.items():
            if k not in r:
                structural.append(("SCHEMA_MISSING_" + k.upper(), "SCHEMA"))
            elif not isinstance(r[k], t) or isinstance(r[k], bool) and t is not bool:
                structural.append(("SCHEMA_TYPE_" + k.upper(), "SCHEMA"))
        if r.get("pii_scrubbed") is not True:
            structural.append(("SCHEMA_PII_SCRUBBED_NOT_TRUE", "SCHEMA"))
        if "source_type" in r and r.get("source_type") not in types:
            structural.append(("SCHEMA_UNKNOWN_SOURCE_TYPE", "SCHEMA"))
        q = r.get("quality_score")
        if isinstance(q, (int, float)) and not isinstance(q, bool):
            if not (0 <= q <= 1):
                structural.append(("QUALITY_OUT_OF_RANGE", "QUALITY"))
            if a.min_quality is not None and q < a.min_quality:
                structural.append(("QUALITY_BELOW_MIN", "QUALITY"))
        if "captured_date" in r and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(r.get("captured_date"))):
            structural.append(("SCHEMA_BAD_DATE", "SCHEMA"))
        rid = r.get("id")
        if isinstance(rid, str):
            if rid in ids:
                structural.append(("DUP_ID", "DUPLICATE"))
            ids.setdefault(rid, n)
        msgs = r.get("messages") if isinstance(r.get("messages"), list) else []
        roles = [m.get("role") if isinstance(m, dict) else None for m in msgs]
        body = roles[1:] if roles and roles[0] == "system" else roles
        if not body or body[0] != "user" or body[-1] != "assistant":
            structural.append(("ROLE_START_END", "ROLES"))
        for i in range(1, len(body)):
            if body[i] == body[i - 1] or body[i] not in ("user", "assistant"):
                structural.append(("ROLE_ALTERNATION", "ROLES"))
                break
        fields = {}
        total_chars = 0
        for i, m in enumerate(msgs):
            if not isinstance(m, dict) or not isinstance(m.get("content"), str) or not m.get("content").strip():
                structural.append(("EMPTY_CONTENT", "ROLES"))
                continue
            total_chars += len(m["content"])
            if m.get("role") == "assistant" and len(m["content"].strip()) < MIN_ASSISTANT_CHARS:
                structural.append(("LENGTH_ASSISTANT_TOO_SHORT", "LENGTH"))
            if m.get("role") == "assistant" and REFUSAL_RE.search(m["content"]):
                structural.append(("REFUSAL_BOILERPLATE", "REFUSAL"))
            f = scan_text(m["content"], deny_rules, a.allow_doc_ips)
            if f:
                fields["messages[%d].content" % i] = (m["content"], f)
        # scan metadata string fields too (ids, notes, bot hints)
        for k in ("id", "notes", "source_bot_hint"):
            if isinstance(r.get(k), str):
                f = scan_text(r[k], deny_rules, a.allow_doc_ips)
                if f:
                    fields[k] = (r[k], f)
        if total_chars > MAX_PAIR_CHARS:
            structural.append(("LENGTH_PAIR_TOO_LONG", "LENGTH"))
        text = "\n".join(m.get("content", "") for m in msgs if isinstance(m, dict) and isinstance(m.get("content"), str))
        h = hashlib.sha256(norm(text).encode()).hexdigest()
        if h in hashes:
            structural.append(("DUP_EXACT", "DUPLICATE"))
        hashes.setdefault(h, n)
        shs.append((n, shingles(text)))
        results.append([n, r, fields, structural])

    for i in range(len(shs)):
        for j in range(i + 1, len(shs)):
            x, y = shs[i][1], shs[j][1]
            jac = len(x & y) / max(1, len(x | y))
            if jac >= 0.8:
                results[j][3].append(("DUP_NEAR", "DUPLICATE"))

    approved, quarantined = [], []
    cat_counts, rule_counts = Counter(), Counter()
    for n, r, fields, structural in results:
        if not fields and not structural:
            approved.append(r)
            continue
        cats = Counter()
        rules = Counter()
        field_reports = []
        for rule, cat in structural:
            cats[cat] += 1
            rules[rule] += 1
        if structural:
            field_reports.append({"field": "(record)", "rule_ids": sorted({s[0] for s in structural}),
                                  "categories": sorted({s[1] for s in structural}), "hit_count": len(structural),
                                  "redacted_context": []})
        for fname, (text, fs) in fields.items():
            for f in fs:
                cats[f.category] += 1
                rules[f.rule_id] += 1
            field_reports.append({"field": fname, "rule_ids": sorted({f.rule_id for f in fs}),
                                  "categories": sorted({f.category for f in fs}), "hit_count": len(fs),
                                  "redacted_context": context_markers(text, fs)})
        cat_counts.update(cats)
        rule_counts.update(rules)
        quarantined.append({
            "pair_id": r.get("id") if isinstance(r.get("id"), str) else None,
            "line_number": n,
            "data_type": r.get("source_type") if isinstance(r.get("source_type"), str) else None,
            "source_bot": r.get("source_bot_hint") if isinstance(r.get("source_bot_hint"), str) else None,
            "decision": "QUARANTINE",
            "categories": sorted(cats),
            "rule_ids": sorted(rules),
            "hit_count": sum(cats.values()),
            "fields": field_reports,
        })

    # redact source_bot/pair ids in the report if they themselves hit the denylist
    for q in quarantined:
        for k in ("pair_id", "source_bot", "data_type"):
            v = q.get(k)
            if isinstance(v, str) and scan_text(v, deny_rules, a.allow_doc_ips):
                q[k] = "[REDACTED:METADATA]"

    total = len(rows)
    status_all_pass = len(quarantined) == 0
    summary = {
        "gate_version": GATE_VERSION,
        "gate_sha256": sha256_file(os.path.abspath(__file__)),
        "generated_at": now_denver(),
        "timezone": "America/Denver",
        "input_file": os.path.basename(a.input),
        "input_sha256": input_sha,
        "denylist": {k: v for k, v in dl_info.items() if k != "path"},
        "total_input": total,
        "passed": len(approved),
        "quarantined": len(quarantined),
        "hits_per_category": dict(sorted(cat_counts.items())),
        "hits_per_rule": dict(sorted(rule_counts.items())),
        "allow_doc_ips": a.allow_doc_ips,
    }
    summary["status"] = "PASS" if status_all_pass else "FAIL"

    if a.quarantine_out:
        with open(a.quarantine_out, "w", encoding="utf-8") as f:
            f.write(json.dumps({"summary": summary}, ensure_ascii=False) + "\n")
            for q in quarantined:
                f.write(json.dumps(q, ensure_ascii=False) + "\n")
    if a.report_out:
        L = ["# Pre-train hygiene gate: quarantine report", "",
             "Generated %s (America/Denver). All matched values are redacted." % summary["generated_at"], "",
             "| Metric | Value |", "|---|---|",
             "| Gate version | %s |" % GATE_VERSION,
             "| Input | %s |" % summary["input_file"],
             "| Input SHA256 | %s |" % input_sha,
             "| Denylist loaded | %s |" % dl_info.get("loaded"),
             "| Denylist entries | %s |" % dl_info.get("entry_count"),
             "| Denylist SHA256 | %s |" % dl_info.get("sha256"),
             "| Total pairs | %d |" % total,
             "| Passed | %d |" % len(approved),
             "| Quarantined | %d |" % len(quarantined),
             "| Status | %s |" % summary["status"], "",
             "## Hits per category", ""]
        if cat_counts:
            L += ["| Category | Hits |", "|---|---|"] + ["| %s | %d |" % kv for kv in sorted(cat_counts.items())]
        else:
            L.append("None.")
        L += ["", "## Hits per rule", ""]
        if rule_counts:
            L += ["| Rule | Hits |", "|---|---|"] + ["| %s | %d |" % kv for kv in sorted(rule_counts.items())]
        else:
            L.append("None.")
        L += ["", "## Quarantined pairs", ""]
        if not quarantined:
            L.append("None.")
        for q in quarantined:
            L.append("### %s (line %s, %s) — %s" % (q["pair_id"], q["line_number"], q["data_type"], q["decision"]))
            L.append("")
            L.append("- Categories: %s" % ", ".join(q["categories"]))
            L.append("- Rules: %s" % ", ".join(q["rule_ids"]))
            L.append("- Hits: %d" % q["hit_count"])
            for fr in q["fields"]:
                L.append("- Field %s: %s" % (fr["field"], ", ".join(fr["rule_ids"])))
                for c in fr["redacted_context"]:
                    L.append("  - context: %s" % c.replace("|", "\\|"))
            L.append("")
        with open(a.report_out, "w", encoding="utf-8") as f:
            f.write("\n".join(L) + "\n")

    # approved output + receipt
    wrote_approved = False
    if a.approved_out:
        if status_all_pass or a.allow_partial:
            with open(a.approved_out, "w", encoding="utf-8") as f:
                for r in approved:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            receipt = {
                "status": "PASS" if status_all_pass else "PARTIAL",
                "timestamp": now_denver(),
                "timezone": "America/Denver",
                "gate_version": GATE_VERSION,
                "gate_sha256": summary["gate_sha256"],
                "denylist": {k: v for k, v in dl_info.items()},
                "input_file": os.path.basename(a.input),
                "input_sha256": input_sha,
                "approved_file": os.path.basename(a.approved_out),
                "approved_sha256": sha256_file(a.approved_out),
                "pass_count": len(approved),
                "quarantine_count": len(quarantined),
            }
            with open(a.approved_out + ".gate.json", "w", encoding="utf-8") as f:
                json.dump(receipt, f, indent=2)
                f.write("\n")
            wrote_approved = True
        else:
            # make sure no stale approved output from an earlier run is mistaken for this run
            for p in (a.approved_out, a.approved_out + ".gate.json"):
                if os.path.exists(p):
                    os.remove(p)

    print("gate %s | input %s | total %d | passed %d | quarantined %d | status %s" % (
        GATE_VERSION, summary["input_file"], total, len(approved), len(quarantined), summary["status"]))
    if cat_counts:
        print("hits per category:", json.dumps(dict(sorted(cat_counts.items()))))
        print("hits per rule:", json.dumps(dict(sorted(rule_counts.items()))))
    for q in quarantined:
        print("QUARANTINE line %s id %s: %s" % (q["line_number"], q["pair_id"], ", ".join(q["categories"])))
    if a.approved_out:
        print("approved output:", a.approved_out if wrote_approved else "NOT written")
    if not dl_info.get("loaded", False) and not a.no_denylist:
        return 2
    return 0 if status_all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
