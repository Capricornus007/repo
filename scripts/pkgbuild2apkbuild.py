#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PKGBUILD (Arch/Artix pacman) -> APKBUILD (Alpine apk/abuild) 轉換器。

用法：
    python3 pkgbuild2apkbuild.py --repo <repo 根目錄> [--out-dir <輸出目錄>] [--report <json>]

設計原則：
  * 保留原 PKGBUILD 的註解、順序與函式本體（build/check/prepare/package/自訂函式一律原樣搬）。
  * 只轉換 abuild 認得的欄位；轉不了的 Arch 專屬欄位一律改成註解並寫明原因，不默默丟掉。
  * 所有 metadata 都會展開成靜態字面值（版本、依賴、來源、校驗和），避免 APKBUILD 被 abuild
    source 時才展開而受執行期環境影響。
  * 轉換前會先掃過整份 PKGBUILD，依賴與衝突、來源與校驗和、split 套件與 install script
    都對齊後才輸出。
  * APKBUILD 必須能被 busybox ash（abuild 的 /bin/sh）解析：bash 專屬語法（陣列、`+=` 陣列、
    `${arr[@]}`、`<<<`、`mapfile`、`${var@Q}`/`${var@U}`、`(( ))`、extglob `!(...)`）
    會轉成 POSIX 寫法；Arch split 套件在 package_*() 內動態設定的 depends/provides/
    conflicts/replaces 等 metadata 則註解保留（abuild 不支援動態設定）。
  * pkgver 會正規化成 apk 合法版本且不含提交哈希（例：1.2.3.r4.gabcdef ->
    1.2.3_p4）；原值寫在 APKBUILD 註解與轉換報告中。
  * 若 PKGBUILD 頂層有 shell 程式碼（例如 mpv-git 用 for/case 擴充 depends），需要系統有
    `bash` 才會在轉換時實際求值；找不到 bash 時保留註解並警告。
  * 依賴版本／校驗和對齊與否用系統的 `apk version --check` 判斷（有 apk 工具時）。
"""
import argparse
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

# Arch 架構名 -> apk 架構名（alpine 只認 x86, x86_64, aarch64, armhf, armv7, ppc64le,
# riscv64, loongarch64, s390x, all）
ARCH_MAP = {
    "any": "all",
    "x86_64": "x86_64",
    "aarch64": "aarch64",
    "armv7h": "armv7",
    "armv7": "armv7",
    "armv6h": "armhf",
    "armhf": "armhf",
    "i686": "x86",
    "pentium4": "x86",
    "loong64": "loongarch64",
    "loongarch64": "loongarch64",
    "riscv64": "riscv64",
    "ppc64le": "ppc64le",
    "s390x": "s390x",
    "x86": "x86",
}

TARGET_CARCH = "x86_64"
TARGET_CARCH_SHORT = "x64"   # qoder/crave 的 _case_arch x86_64 值

DEFAULT_MAINTAINER = "Capricornus007 <capricornus007@users.noreply.github.com>"

FUNC_RE = re.compile(
    r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_.@+-]*)\s*\(\s*\)\s*(\{|\()?\s*(?:#.*)?$"
)
FUNC_KW_RE = re.compile(
    r"^\s*function\s+([A-Za-z_][A-Za-z0-9_.@+-]*)\s*(\{|\()?\s*(?:#.*)?$"
)
ASSIGN_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$")

SUM_VARS = ["sha512sums", "sha256sums", "b2sums", "md5sums", "sha1sums"]
ARCH_SUFFIXES = ["x86_64", "aarch64", "loong64", "armv7h"]
DEP_ARCH_FIELDS = ("depends", "makedepends", "checkdepends", "provides", "replaces", "conflicts", "optdepends")

# Arch 的 .install 函式 -> apk install script 後綴
PHASE_MAP = {
    "pre_install": "pre-install",
    "post_install": "post-install",
    "pre_upgrade": "pre-upgrade",
    "post_upgrade": "post-upgrade",
    "pre_remove": "pre-deinstall",
    "post_remove": "post-deinstall",
}

# Arch options -> abuild options
OPTION_MAP = {
    "!strip": "!strip",
    "!debug": "!dbg",
    "!check": "!check",
    "!libtool": None,        # abuild 預設就會刪 .la
    "libtool": "libtool",
    "emptydirs": "keepdirs",
    "!tracedeps": "!tracedeps",
    "!staticlibs": None,
}
# 在 abuild 沒有對應（或不需要）的 Arch options
OPTION_IGNORE = {
    "debug", "strip", "staticlibs", "!emptydirs", "lto", "!lto", "zipman",
    "!zipman", "purge", "optipng", "!optipng", "upx", "!upx", "symlinks",
    "!symlinks", "!ccache", "!distcc", "!makeflags", "!buildflags", "docs",
    "!docs",
}


FUNC_META_VARS = {
    "depends", "makedepends", "checkdepends", "provides", "replaces", "conflicts",
    "optdepends", "optdepends_x86_64", "groups", "backup", "options", "arch",
    "license", "pkgver", "pkgrel", "pkgdesc", "url", "install", "source",
    "epoch", "noextract", "validpgpkeys",
}

ARRAY_ASSIGN_SEARCH = re.compile(
    r"(?:(local|declare|export)\s+(?:-\w+\s+)*)?"
    r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=\("
)


def _find_array_assign(line):
    """找出不在引號內的第一個 shell 陣列指派（name=(...)、name+=(...)、local name=(...)）。"""
    for m in ARRAY_ASSIGN_SEARCH.finditer(line):
        before = line[:m.start()]
        q = None
        i = 0
        while i < len(before):
            c = before[i]
            if q:
                if c == "\\" and q == '"':
                    i += 2
                    continue
                if c == q:
                    q = None
            else:
                if c in "'\"":
                    q = c
            i += 1
        if q is None:
            return m
    return None


def apk_valid(v):
    return apk_version_valid(v + '-r0')

def _drop_hash(prefix):
    def f(m):
        body=m.group(1)
        if re.search(r'[a-fA-F]', body):
            return ''
        return m.group(0)
    return f

def apk_version_valid(v):
    """檢查 apk 的完整版本字串（可含 -rN）。"""
    if shutil.which('apk'):
        return subprocess.run(['apk', 'version', '--check', '--quiet', '--', v],
                               capture_output=True).returncode == 0
    return bool(re.match(r'^[0-9][0-9A-Za-z._+-]*$', v))


def sanitize_dep(dep):
    """正規化依賴字串裡的版本號（Arch 1.19.3-2 -> apk 1.19.3-r2；含哈希的版本會正規化）。"""
    m = re.match(r'^(!?)([^<>=~]+)([<>=~]+)(.+)$', dep)
    if not m:
        return dep
    neg, name, sep, ver = m.groups()
    v2 = ver
    if re.match(r'^\d', v2) and re.search(r'-\d+$', v2) and not re.search(r'-r\d+$', v2):
        v2 = re.sub(r'-(\d+)$', r'-r\1', v2)
    if not apk_version_valid(v2):
        v2 = sanitize(v2)
        if not apk_version_valid(v2):
            v2 = sanitize(v2)
    if v2 != ver:
        return f"{neg}{name}{sep}{v2}"
    return dep


def sanitize(v):
    orig=v
    v=v.strip()
    v=re.sub(r'^v(?=\d)','',v)
    # 去掉 git 提交哈希：+gHASH / .gHASH / .gANY / +HASH / .HASH / _HASH（需含 a-f，避免吃掉純數字分段）
    v=re.sub(r'(?:\+|\.)g[A-Za-z0-9]+$','',v)
    v=re.sub(r'\.g[0-9a-fA-F]{6,}','',v)
    v=re.sub(r'\+g[0-9a-fA-F]{6,}','',v)
    v=re.sub(r'[._+]([0-9a-fA-F]{7,})$', _drop_hash(''), v)
    # 前導 rN（例如 r427.33f9097）
    v=re.sub(r'^r(\d+)', r'0_p\1', v)
    # +rN / .rN / _rN -> _pN
    v=re.sub(r'[._+]r(\d+)',r'_p\1',v)
    # github +N -> _pN
    v=re.sub(r'\+(\d+)',r'_p\1',v)
    v=re.sub(r'\+kde','',v)
    # .postN / .uN / _N
    v=re.sub(r'\.post(\d+)',r'_p\1',v)
    v=re.sub(r'\.u(\d+)',r'_p\1',v)
    v=re.sub(r'_(\d+)$',r'_p\1',v)
    # 名稱型後綴
    v=re.sub(r'\.b\.(\d+)',r'_beta\1',v)
    v=re.sub(r'\.alpha',r'_alpha',v)
    v=re.sub(r'\.beta',r'_beta',v)
    v=re.sub(r'\.dev',r'_git',v)
    v=re.sub(r'\.nightly\.(\d+)',r'_git\1',v)
    v=re.sub(r'\.nightly',r'_git',v)
    v=re.sub(r'(\d)pre(\d+)',r'\1_pre\2',v)
    v=v.rstrip('.')
    if not v or not v[0].isdigit():
        v='0_'+v
    if not apk_valid(v):
        cand=v
        while cand:
            if apk_valid(cand):
                v=cand; break
            pos=max(cand.rfind('.'),cand.rfind('_'),cand.rfind('+'))
            if pos<=0:
                v='0'; break
            cand=cand[:pos]
    return v


def _raw_word_to_dq(word):
    """把一個原始 shell 字詞轉成可以安全放進雙引號字串的內容（保留 $ 展開）。"""
    if len(word) >= 2 and word[0] == '"' and word[-1] == '"':
        return word[1:-1]
    if len(word) >= 2 and word[0] == "'" and word[-1] == "'":
        inner = word[1:-1]
        return (inner.replace("\\", "\\\\").replace('"', '\\"')
                .replace("$", "\\$").replace("`", "\\`"))
    return word.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`")


def _rewrite_herestring(line):
    """把 bash 的 <<< WORD 換成 busybox ash 支援的 < <(printf '%s\\n' WORD)。"""
    idx = line.find("<<<")
    if idx == -1:
        return line
    k = idx + 3
    n = len(line)
    while k < n and line[k] in " \t":
        k += 1
    st = k
    if k < n and line[k] in "'\"":
        q = line[k]
        k += 1
        while k < n:
            if line[k] == "\\" and q == '"':
                k += 2
                continue
            if line[k] == q:
                k += 1
                break
            k += 1
    else:
        while k < n and line[k] not in " \t\r\n);|&":
            k += 1
    word = line[st:k]
    return line[:idx] + "< <(printf '%s\\n' " + word + ")" + line[k:]


class ConversionError(Exception):
    pass


# ---------------------------------------------------------------------------
# shell 字詞切分與展開
# ---------------------------------------------------------------------------

def _match_paren(text, start, open_ch="(", close_ch=")"):
    """找對應括號；會忽略引號內的字元與 shell 註解（# 在字首或空白後到行尾）。"""
    depth = 0
    i = start
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _match_brace(text, start):
    depth = 0
    i = start
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top_commas(s):
    parts = []
    depth = 0
    cur = []
    quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            cur.append(c)
            if i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            i += 1
            continue
        if c in "'\"":
            quote = c
            cur.append(c)
            i += 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _brace_expand(word):
    """支援 shell 的大括號展開：a{b,c}d -> [abd, acd]。"""
    i = 0
    n = len(word)
    quote = None
    while i < n:
        c = word[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c == "{":
            end = _match_brace(word, i)
            if end != -1:
                inner = word[i + 1:end]
                parts = _split_top_commas(inner)
                if len(parts) > 1:
                    result = []
                    for p in parts:
                        for rest in _brace_expand(word[:i] + p + word[end + 1:]):
                            result.append(rest)
                    return result
                i = end + 1
                continue
        i += 1
    return [word]


def split_raw_words(text):
    """把一段 shell 字詞序列（陣列括號內）切成原始字詞（保留引號）。"""
    words = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if text[i] == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        buf = []
        quote = None
        while i < n:
            c = text[i]
            if quote:
                buf.append(c)
                if c == "\\" and quote == '"' and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                if c == quote:
                    quote = None
                i += 1
                continue
            if c in " \t\r\n":
                break
            if c == "#" and not buf:
                break
            if c == "\\" and i + 1 < n:
                buf.append(c)
                buf.append(text[i + 1])
                i += 2
                continue
            if c in "'\"":
                quote = c
                buf.append(c)
                i += 1
                continue
            if c == "$" and i + 1 < n and text[i + 1] == "(":
                end = _match_paren(text, i + 1)
                if end == -1:
                    raise ConversionError("未閉合的 $(")
                buf.append(text[i:end + 1])
                i = end + 1
                continue
            if c == "$" and i + 1 < n and text[i + 1] == "{":
                end = _match_brace(text, i + 1)
                if end == -1:
                    raise ConversionError("未閉合的 ${")
                buf.append(text[i:end + 1])
                i = end + 1
                continue
            if c == "`":
                j = text.find("`", i + 1)
                if j == -1:
                    raise ConversionError("未閉合的反引號")
                buf.append(text[i:j + 1])
                i = j + 1
                continue
            buf.append(c)
            i += 1
        words.append("".join(buf))
    return words


def _glob_to_re(pat):
    # fnmatch.translate 產生 (?s:...)\Z，取出中間的 regex
    t = fnmatch.translate(pat)
    m = re.match(r"^\(\?s:(.*)\)\\Z$", t, re.S)
    body = m.group(1) if m else re.escape(pat)
    return re.compile("^(?:%s)$" % body, re.S)


class Env:
    def __init__(self, initial=None):
        self.vars = dict(initial or {})

    def get(self, name):
        return self.vars.get(name)

    def set(self, name, value):
        self.vars[name] = value


def _param_expand(spec, env, double_quoted):
    """展開 ${...} 內容（不含 ${ } 本身）。"""
    if not spec:
        return ""
    if spec.startswith("#") and len(spec) > 1:
        v = env.get(spec[1:])
        if isinstance(v, list):
            return str(len(v))
        return str(len(v or ""))
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*|[0-9]+)(.*)$", spec, re.S)
    if not m:
        return "${" + spec + "}"
    name, rest = m.group(1), m.group(2)
    val = env.get(name)
    if rest == "":
        if isinstance(val, list):
            return val[0] if val else ""
        return "" if val is None else val
    if rest in ("[@]", "[*]"):
        if isinstance(val, list):
            return " ".join(val)
        return val or ""
    m2 = re.match(r"^\[([^\]]+)\](.*)$", rest, re.S)
    if m2:
        idx, rest2 = m2.group(1), m2.group(2)
        if isinstance(val, list) and idx in ("@", "*"):
            # 陣列整批操作：${arr[@]/#/prefix}、${arr[@]/%suffix}、${arr[@]/pat/repl}
            if rest2.startswith("/#/"):
                return " ".join(rest2[3:] + str(x) for x in val)
            if rest2.startswith("/%/"):
                return " ".join(str(x) + rest2[3:] for x in val)
            if rest2.startswith("//") or rest2.startswith("/"):
                replace_all = rest2.startswith("//")
                body = rest2[2:] if replace_all else rest2[1:]
                if "/" in body:
                    pat, repl = body.split("/", 1)
                else:
                    pat, repl = body, ""
                reg = _glob_to_re(pat)
                result = []
                for x in val:
                    if replace_all:
                        result.append(reg.sub(repl, str(x)))
                    else:
                        result.append(reg.sub(repl, str(x), count=1))
                return " ".join(result)
            return " ".join(str(x) for x in val)
        if isinstance(val, list):
            try:
                val = val[int(idx)]
            except (ValueError, IndexError):
                val = ""
        if not rest2:
            return val or ""
        rest = rest2
    for op in (":-", ":=", ":+", ":?", "-", "=", "+", "?"):
        if rest.startswith(op):
            arg = rest[len(op):]
            arg_val = expand_string(arg, env, double_quoted)
            is_set = val is not None and (not isinstance(val, str) or val != "")
            if isinstance(val, list):
                is_set = len(val) > 0
            if op in (":-", "-"):
                if op == ":-":
                    return val if is_set else arg_val
                return val if val is not None else arg_val
            if op in (":=", "="):
                if op == ":=":
                    if not is_set:
                        env.set(name, arg_val)
                        return arg_val
                    return val
                if val is None:
                    env.set(name, arg_val)
                    return arg_val
                return val
            if op in (":+", "+"):
                if op == ":+":
                    return arg_val if is_set else ""
                return arg_val if val is not None else ""
            if op in (":?", "?"):
                return val or ""
    if rest.startswith("%%"):
        pat = rest[2:]
        s = val if isinstance(val, str) else ""
        reg = _glob_to_re(pat)
        for k in range(0, len(s) + 1):
            if reg.match(s[k:]):
                return s[:k]
        return s
    if rest.startswith("%"):
        pat = rest[1:]
        s = val if isinstance(val, str) else ""
        reg = _glob_to_re(pat)
        for k in range(len(s), -1, -1):
            if reg.match(s[k:]):
                return s[:k]
        return s
    if rest.startswith("##"):
        pat = rest[2:]
        s = val if isinstance(val, str) else ""
        reg = _glob_to_re(pat)
        for k in range(len(s), -1, -1):
            if reg.match(s[:k]):
                return s[k:]
        return s
    if rest.startswith("#"):
        pat = rest[1:]
        s = val if isinstance(val, str) else ""
        reg = _glob_to_re(pat)
        for k in range(0, len(s) + 1):
            if reg.match(s[:k]):
                return s[k:]
        return s
    if rest.startswith("//") or rest.startswith("/"):
        replace_all = rest.startswith("//")
        body = rest[2:] if replace_all else rest[1:]
        if "/" in body:
            pat, repl = body.split("/", 1)
        else:
            pat, repl = body, ""
        s = val if isinstance(val, str) else ""
        reg = _glob_to_re(pat)
        out = []
        i = 0
        while i < len(s):
            matched = False
            for j in range(len(s), i, -1):
                if reg.match(s[i:j]):
                    out.append(repl)
                    i = j
                    matched = True
                    break
            if not matched:
                out.append(s[i])
                i += 1
            if matched and not replace_all:
                out.append(s[i:])
                break
        return "".join(out)
    if rest.startswith(":"):
        spec2 = rest[1:]
        parts = spec2.split(":")
        s = val if isinstance(val, str) else ""
        try:
            off = int(parts[0])
        except ValueError:
            return s
        if len(parts) > 1:
            try:
                length = int(parts[1])
            except ValueError:
                length = None
            return s[off:off + length] if length is not None else s[off:]
        return s[off:]
    return "${" + spec + "}"


def _eval_cmdsubst(cmd, env):
    c = cmd.strip()
    if c in ("getconf LONG_BIT", "getconf LONG_BIT 2>/dev/null"):
        return "64"
    if "_case_arch" in c:
        # crave/qoder 的 _case_arch：x86_64 -> amd64 或 x64，aarch64 -> aarch64/arm64
        return env.get("__CASE_ARCH__") or TARGET_CARCH_SHORT
    return "__UNKNOWN_CMDSUBST__"


def _find_dquote_end(text, start):
    """從雙引號起始位置 start 找出對應的結束雙引號（會跳過 \\、$(...)、反引號）；
    找不到回傳 -1。單引號在雙引號內是普通字元，不用處理。"""
    i = start + 1
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "$" and i + 1 < n and text[i + 1] == "(":
            end = _match_paren(text, i + 1)
            if end == -1:
                return -1
            i = end + 1
            continue
        if c == "`":
            j = text.find("`", i + 1)
            if j == -1:
                return -1
            i = j + 1
            continue
        if c == '"':
            return i
        i += 1
    return -1


def expand_string(text, env, double_quoted=False):
    """展開一段 shell 字串（可能是雙引號內或裸字），回傳字串。"""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 < n:
                nxt = text[i + 1]
                if nxt == "\n":
                    i += 2
                    continue
                out.append(nxt)
                i += 2
                continue
            i += 1
            continue
        if c == "'" and not double_quoted:
            j = text.find("'", i + 1)
            if j == -1:
                j = n - 1
            out.append(text[i + 1:j])
            i = j + 1
            continue
        if c == '"' and not double_quoted:
            j = _find_dquote_end(text, i)
            if j == -1:
                raise ConversionError("未閉合的雙引號")
            buf = text[i + 1:j]
            out.append(expand_string(buf, env, double_quoted=True))
            i = j + 1
            continue
        if c == "$":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == "{":
                end = _match_brace(text, i + 1)
                if end == -1:
                    raise ConversionError("未閉合的 ${")
                spec = text[i + 2:end]
                out.append(_param_expand(spec, env, double_quoted))
                i = end + 1
                continue
            if nxt == "(":
                end = _match_paren(text, i + 1)
                if end == -1:
                    raise ConversionError("未閉合的 $(")
                cmd = text[i + 2:end]
                out.append(_eval_cmdsubst(cmd, env))
                i = end + 1
                continue
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]", text[i + 1:])
            if m:
                name = m.group(0)
                val = env.get(name)
                if isinstance(val, list):
                    out.append(val[0] if val else "")
                else:
                    out.append("" if val is None else val)
                i += 1 + len(name)
                continue
            out.append("$")
            i += 1
            continue
        if c == "`":
            j = text.find("`", i + 1)
            if j == -1:
                raise ConversionError("未閉合的反引號")
            out.append(_eval_cmdsubst(text[i + 1:j], env))
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def eval_words(raw_words, env):
    """原始字詞清單 -> 展開後的字串清單（含大括號展開）。"""
    result = []
    for w in raw_words:
        w = w.replace("\\\n", "")
        for part in _brace_expand(w):
            val = expand_string(part, env, double_quoted=False)
            result.append(val)
    return result


# ---------------------------------------------------------------------------
# PKGBUILD 切段
# ---------------------------------------------------------------------------

def _strip_comment(text):
    """逐行移除以 # 開頭的註解（引號外、# 在行首或空白後，一直到行尾）。回傳 (code, "")]
    與單行版不同：跨行字串（例如 seahorse 的雙行 pkgdesc）不會被誤切。"""
    out = []
    i = 0
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(c)
            out.append(text[i + 1])
            i += 2
            continue
        if c in "'\"":
            quote = c
            out.append(c)
            i += 1
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out), ""


def _line_brace_delta(line, state):
    delta = 0
    quote = state.get("quote")
    heredoc = state.get("heredoc")
    if heredoc is not None:
        if line.strip() == heredoc:
            state["heredoc"] = None
        return 0
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < n:
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        if c in "'\"":
            quote = c
            i += 1
            continue
        if c == "<" and i + 1 < n and line[i + 1] == "<":
            j = i + 2
            if j < n and line[j] == "-":
                j += 1
            while j < n and line[j] in " \t":
                j += 1
            tok = []
            while j < n and line[j] not in " \t\r\n;|&()":
                if line[j] in "'\"":
                    q = line[j]
                    j += 1
                    while j < n and line[j] != q:
                        tok.append(line[j])
                        j += 1
                    j += 1
                    continue
                if line[j] == "\\" and j + 1 < n:
                    tok.append(line[j + 1])
                    j += 2
                    continue
                tok.append(line[j])
                j += 1
            delim = "".join(tok)
            if delim:
                state["heredoc"] = delim
                break
        if c == "{":
            delta += 1
        elif c == "}":
            delta -= 1
        i += 1
    state["quote"] = quote
    return delta



def _quotes_open(text):
    """回傳 True 若字串中有未閉合的單／雙引號（粗略即可，處理多行字串）。"""
    quote = None
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\":
            i += 2
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in "'\"":
            quote = c
        i += 1
    return quote is not None


def _code_block_delta(line):
    """估算一行 shell 程式碼讓複合指令（if/for/while/until/case）的巢狀深度增減多少。
    引號內與 # 註解不算。"""
    s, _ = _strip_comment(line)
    cleaned = []
    quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(s):
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "'\"":
            quote = c
            i += 1
            continue
        cleaned.append(c)
        i += 1
    delta = 0
    for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", "".join(cleaned)):
        if tok in ("if", "for", "while", "until", "case"):
            delta += 1
        elif tok in ("fi", "done", "esac"):
            delta -= 1
    return delta


def split_items(text):
    """把 PKGBUILD 切成 top-level 項目清單：
    ('blank'|'comment'|'assign'|'func'|'code', payload)"""
    lines = text.splitlines(keepends=True)
    items = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if stripped == "":
            items.append(("blank", [line]))
            i += 1
            continue
        if line.lstrip().startswith("#"):
            items.append(("comment", [line]))
            i += 1
            continue
        mf = FUNC_RE.match(line) or FUNC_KW_RE.match(line)
        if mf and "=" not in line.split("(")[0].split("{")[0]:
            name = mf.group(1)
            opener = mf.group(2)
            if opener == "(":
                # 子 shell 形式的函式：name() ( ... )
                buf = [line]
                idx = line.find("(", line.find(")"))
                joined = line[idx:]
                while _match_paren(joined, 0) == -1:
                    if i + 1 >= n:
                        break
                    i += 1
                    buf.append(lines[i])
                    joined += lines[i]
                items.append(("func", {"name": name, "lines": buf, "subshell": True}))
                i += 1
                continue
            buf = []
            st = {"quote": None, "heredoc": None}
            depth = 0
            started = False
            while i < n:
                l = lines[i]
                buf.append(l)
                d = _line_brace_delta(l, st)
                depth += d
                if "{" in l:
                    started = True
                i += 1
                if started and depth <= 0:
                    break
            if not started:
                while i < n:
                    l = lines[i]
                    buf.append(l)
                    d = _line_brace_delta(l, st)
                    depth += d
                    if "{" in l:
                        started = True
                    i += 1
                    if started and depth <= 0:
                        break
            items.append(("func", {"name": name, "lines": buf}))
            continue
        ma = ASSIGN_RE.match(line)
        if ma:
            name, plus, rhs = ma.group(1), ma.group(2), ma.group(3)
            buf = [line]
            rhs_l = rhs.lstrip()
            if rhs_l.startswith("("):
                joined = rhs_l + "\n"
                while _match_paren(joined, 0) == -1:
                    if i + 1 >= n:
                        break
                    i += 1
                    buf.append(lines[i])
                    joined += lines[i]
            else:
                while True:
                    joined = "".join(buf)
                    if _quotes_open(joined) or joined.rstrip("\n").endswith("\\"):
                        if i + 1 >= n:
                            break
                        i += 1
                        buf.append(lines[i])
                    else:
                        break
            items.append(("assign", {
                "name": name, "op": "+=" if plus else "=", "raw": "".join(buf)
            }))
            i += 1
            continue
        buf = [line]
        while buf[-1].rstrip("\n").endswith("\\") and i + 1 < n:
            i += 1
            buf.append(lines[i])
        depth = sum(_code_block_delta(l) for l in buf)
        while depth > 0 and i + 1 < n:
            i += 1
            buf.append(lines[i])
            depth += _code_block_delta(lines[i])
        items.append(("code", buf))
        i += 1
    return items


# ---------------------------------------------------------------------------
# 轉換
# ---------------------------------------------------------------------------

class PackageConverter:
    def __init__(self, pkgdir):
        self.pkgdir = pkgdir
        self.path = os.path.join(pkgdir, "PKGBUILD")
        self.text = open(self.path, encoding="utf-8", errors="replace").read()
        self.items = split_items(self.text)
        self.env = Env({"CARCH": TARGET_CARCH, "CHOST": "x86_64-pc-linux-gnu"})
        self.values = {}
        self.func_names = set()
        self.func_items = {}
        self.pkgname_main = None
        self.pkgname_list = None
        self.pkgbase = None
        self.install_files = {}
        self.custom_arrays = set()
        self.eval_arrays = set()
        self.arch_only_fields = set()
        self.code_evaluated = False
        self.code_evaluated_vars = set()
        self.report = {"pkgdir": os.path.basename(pkgdir), "notes": [], "warnings": []}

    def warn(self, msg):
        self.report["warnings"].append(msg)

    def note(self, msg):
        self.report["notes"].append(msg)

    # ---- 第一遍：解出所有 top-level 賦值與函式 ----
    def evaluate_top_level(self):
        for kind, payload in self.items:
            if kind == "func":
                name = payload["name"]
                self.func_names.add(name)
                self.func_items[name] = payload
                continue
            if kind != "assign":
                continue
            try:
                a = parse_assignment(payload)
            except ConversionError as e:
                raise ConversionError(f"{self.path}: {e}")
            name = a["name"]
            val = self._eval_assignment(a)
            if a["op"] == "+=":
                old = self.env.get(name)
                if isinstance(val, list):
                    new = (old if isinstance(old, list) else ([old] if old else [])) + val
                else:
                    new = ("" if old is None else (old if isinstance(old, str) else " ".join(old))) + val
                val = new
            self.env.set(name, val)
            self.values[name] = val
            # Arch 的 <欄位>_<架構>（例如 makedepends_x86_64）：對本轉換目標（x86_64）併入主欄位，
            # 輸出的時候會跳過這個原始賦值（否則 abuild 的 ash 會因 bash 陣列語法而出錯）。
            for base in DEP_ARCH_FIELDS:
                for sfx in ARCH_SUFFIXES:
                    if name == base + "_" + sfx:
                        self.arch_only_fields.add(name)
                        if sfx == TARGET_CARCH:
                            old = self.env.get(base)
                            old_list = old if isinstance(old, list) else ([old] if old else [])
                            add_list = val if isinstance(val, list) else ([val] if val else [])
                            merged = old_list + add_list
                            self.env.set(base, merged)
                            self.values[base] = merged
                        break
        self._eval_top_level_code()
        pn = self.values.get("pkgname")
        pb = self.values.get("pkgbase")
        self.pkgbase = pb if isinstance(pb, str) else None
        if isinstance(pn, list):
            self.pkgname_list = pn
            if self.pkgbase and self.pkgbase in pn:
                self.pkgname_main = self.pkgbase
            else:
                self.pkgname_main = pn[0]
        elif isinstance(pn, str):
            self.pkgname_list = [pn]
            self.pkgname_main = pn
        else:
            self.pkgname_list = [os.path.basename(self.pkgdir)]
            self.pkgname_main = os.path.basename(self.pkgdir)
        self.report["pkgname"] = self.pkgname_main
        self.report["subpackages"] = [x for x in self.pkgname_list if x != self.pkgname_main]

    def _eval_top_level_code(self):
        """PKGBUILD 頂層可能有 shell 程式碼（例如 mpv-git 用 for／case 擴充 depends）。
        abuild 的 ash 不支援 bash 陣列，所以轉換時用 bash 實際執行一次所有頂層賦值與程式碼，
        把最終變數值（含陣列）取回來；輸出的 APKBUILD 只保留求值後的靜態值。"""
        code_items = [payload for kind, payload in self.items if kind == "code"]
        if not code_items:
            return
        bash = shutil.which("bash")
        if not bash:
            for payload in code_items:
                self.warn("頂層指令未求值（找不到 bash）：" + payload[0].strip()[:80])
            return
        before = {}
        for k, v in self.values.items():
            before[k] = list(v) if isinstance(v, list) else v
        script = []
        for kind, payload in self.items:
            if kind == "assign":
                script.append(payload["raw"])
            elif kind == "code":
                script.extend(payload)
        names = list(self.values.keys())
        for payload in code_items:
            for m in re.finditer(r"(?:^|[;&\s])([A-Za-z_1][a-zA-Z0-9_]*)\+?=", "".join(payload)):
                if m.group(1) not in names:
                    names.append(m.group(1))
        if not script:
            return
        script.append("\n# ---- 轉換器：輸出變數最終值 ----\n")
        script.append("__conv_names=(" + " ".join(shlex.quote(x) for x in names) + ")\n")
        script.append(
            'for __v in "${__conv_names[@]}"; do\n'
            '  if declare -p "$__v" >/dev/null 2>&1; then\n'
            '    if [[ $(declare -p "$__v") == "declare -a"* ]]; then\n'
            '      eval "__len=\\${#$__v[@]}"\n'
            "      printf 'VAR\\0%s\\0ARRAY\\0%s\\0' \"$__v\" \"$__len\"\n"
            '      eval "for __x in \\"\\${$__v[@]}\\"; do printf \'%s\\0\' \\"\\$__x\\"; done"\n'
            '    else\n'
            "      printf 'VAR\\0%s\\0SCALAR\\0%s\\0' \"$__v\" \"${!__v}\"\n"
            '    fi\n'
            '  fi\n'
            'done\n'
        )
        try:
            p = subprocess.run([bash, "-c", "".join(script)], cwd=self.pkgdir,
                                capture_output=True, timeout=120)
        except Exception as e:
            self.warn("頂層指令以 bash 求值失敗，維持註解：" + str(e))
            return
        if p.returncode != 0:
            err = p.stderr.decode(errors="replace").strip().replace("\n", " ")[:200]
            self.warn("頂層指令以 bash 求值失敗，維持註解：" + err)
            return
        parts = p.stdout.split(b"\0")
        idx = 0
        updated = set()
        while idx < len(parts):
            if parts[idx] != b"VAR":
                idx += 1
                continue
            if idx + 3 >= len(parts):
                break
            name = parts[idx + 1].decode("utf-8", "replace")
            typ = parts[idx + 2].decode("utf-8", "replace")
            if typ == "ARRAY":
                count = int(parts[idx + 3] or b"0")
                idx += 4
                vals = [parts[idx + k].decode("utf-8", "replace") for k in range(count)]
                idx += count
            else:
                vals = parts[idx + 3].decode("utf-8", "replace")
                idx += 4
            if before.get(name) != vals:
                updated.add(name)
            self.env.set(name, vals)
            self.values[name] = vals
        self.code_evaluated = True
        self.code_evaluated_vars = updated
        if updated:
            self.note("頂層指令求值後變動的變數：" + " ".join(sorted(updated)))

    def _eval_assignment(self, a):
        rhs = a["rhs"].strip()
        if a["kind"] == "array":
            return eval_words(a["raw_words"], self.env)
        return expand_string(rhs, self.env, double_quoted=False)

    # ---- 第二遍：產生 APKBUILD ----
    def convert(self):
        self.evaluate_top_level()
        out = []
        rep = self.report

        # 1. 標頭：補上 abuild 需要的合法 Maintainer 行
        out.append("# 由 PKGBUILD 自動轉換為 APKBUILD（scripts/pkgbuild2apkbuild.py）。\n")
        maintainer_done = False
        for kind, payload in self.items:
            if kind == "comment" and re.match(r"^\s*#\s*Maintainer", payload[0], re.I):
                line = payload[0].rstrip("\n")
                m = re.match(r"^\s*#\s*Maintainer\s*:\s*(.+)$", line)
                val = m.group(1).strip() if m else ""
                ok = bool(re.match(r"^[^<>\s][^<>]*\s<[^<> ]+@[^<> ]+\.[^<> ]+>$", val))
                if ok and not maintainer_done:
                    out.append(f"# Maintainer: {val}\n")
                    maintainer_done = True
                else:
                    out.append("# 原 Maintainer（Arch 上游，格式 abuild 不接受或重複）：" + val + "\n")
        if not maintainer_done:
            out.append(f"# Maintainer: {DEFAULT_MAINTAINER}\n")

        # 2. split package 函式對應
        subpkg_funcs = {}
        main_func = None
        if len(self.pkgname_list) > 1:
            self.report["subpackages_mode"] = True
            for nm in self.pkgname_list:
                cand = "package_" + nm
                if cand in self.func_names:
                    subpkg_funcs[nm] = cand
                elif nm == self.pkgname_main and "package" in self.func_names:
                    subpkg_funcs[nm] = "package"
            if self.pkgname_main in subpkg_funcs and subpkg_funcs[self.pkgname_main] != "package":
                main_func = subpkg_funcs[self.pkgname_main]
            for nm in self.pkgname_list:
                if nm != self.pkgname_main and nm not in subpkg_funcs:
                    self.warn(f"split 套件 {nm} 找不到 package_{nm}()")
        else:
            self.report["subpackages_mode"] = False
        if main_func is None and "package" not in self.func_names:
            cand = "package_" + self.pkgname_main
            if cand in self.func_names:
                main_func = cand

        # 補上 abuild validate 必要的頂層欄位（原 PKGBUILD 可能只在 split package() 內設定）
        if not str(self.values.get("pkgdesc", "")).strip():
            desc = self._fallback_pkgdesc(main_func)
            out.append("# 原 PKGBUILD 沒有頂層 pkgdesc；abuild 需要，以下為轉換器補上的值：\n")
            out.append(f"pkgdesc={sh_quote(desc)}\n")
            self.warn("缺少頂層 pkgdesc，已補上：" + desc)
        if not str(self.values.get("license", "")).strip():
            out.append("# 原 PKGBUILD 沒有 license；abuild 需要，以下為轉換器補上的值：\n")
            out.append('license="custom"\n')
            self.warn("缺少 license，已補 custom")
        if not str(self.values.get("url", "")).strip():
            out.append("# 原 PKGBUILD 沒有 url；abuild 需要，以下為轉換器補上的值：\n")
            out.append('url="https://github.com/Capricornus007/repo"\n')
            self.warn("缺少 url，已補 https://github.com/Capricornus007/repo")

        # 3. 先算出 conflicts 與 git 來源
        conflicts = self._get_list("conflicts")
        depends = self._get_list("depends")
        base_src, arch_src, other_src = self._raw_sources()
        git_sources = []
        for raw in base_src + arch_src:
            ev = eval_words([raw], self.env)[0]
            url = ev.split("::", 1)[1] if "::" in ev else ev
            if url.startswith("git+"):
                git_sources.append(ev)

        # 4. 逐項輸出
        emitted_sources = False
        emitted_install = False
        emitted_git_note = False
        for kind, payload in self.items:
            if kind == "blank":
                out.extend(payload)
                continue
            if kind == "comment":
                if re.match(r"^\s*#\s*Maintainer", payload[0], re.I):
                    continue  # 已在標頭處理
                out.extend(payload)
                continue
            if kind == "code":
                if self.code_evaluated:
                    out.append("# [Arch 頂層指令，已在轉換時以 bash 求值並展開到相依套件等欄位] \n")
                    for l in payload:
                        out.append("# " + l if not l.startswith("#") else l)
                else:
                    out.append("# [Arch 頂層指令，abuild 的 ash 可能不支援，已註解] \n")
                    for l in payload:
                        out.append("# " + l if not l.startswith("#") else l)
                    self.warn("頂層指令已註解：" + payload[0].strip()[:80])
                continue
            if kind == "func":
                name = payload["name"]
                lines = self._convert_func_lines(payload["lines"], name)
                if name == "pkgver":
                    out.append("# 原 PKGBUILD 的 pkgver()：abuild 不會自動呼叫，版本請手動更新 pkgver。\n")
                    out.extend(lines)
                    continue
                if main_func and name == main_func:
                    lines[0] = re.sub(
                        r"^(\s*(?:function\s+)?)" + re.escape(name) + r"(\s*\(\s*\))",
                        r"\1package\2", lines[0], count=1)
                    out.append(f"# 原 {name}() -> package()（abuild 主套件的 split 函式必須叫 package）\n")
                    out.extend(lines)
                    continue
                if name == "prepare" and git_sources:
                    out.append("# 原 PKGBUILD 的 prepare()（已插入 git clone 區塊）\n")
                    out.extend(self._inject_git_prepare(lines, git_sources))
                    continue
                out.extend(lines)
                continue

            # ---- 賦值 ----
            a = parse_assignment(payload)
            name = a["name"]
            if name == "pkgbase":
                val = self.values.get(name, "")
                out.append("# pkgbase（Arch 用；abuild 的主套件就是 pkgname）\n")
                out.append(f"pkgbase={sh_quote(str(val))}\n")
                continue
            if name == "epoch":
                val = self.values.get(name, "")
                out.append(f"# Arch 的 epoch={val}：abuild/apk 無 epoch 欄位，不參與版本比較。\n")
                out.append(f"epoch={sh_quote(str(val))}\n")
                continue
            if name == "pkgname":
                if len(self.pkgname_list) > 1:
                    subs = [nm for nm in self.pkgname_list if nm != self.pkgname_main]
                    sub_str = " ".join(
                        f"{nm}:{subpkg_funcs.get(nm, 'package_' + nm)}" for nm in subs)
                    out.append("# 原 pkgname 陣列：" + " ".join(self.pkgname_list) + "\n")
                    out.append(f"pkgname={sh_quote(self.pkgname_main)}\n")
                    out.append(f"subpackages={sh_quote(sub_str)}\n")
                else:
                    out.append(f"pkgname={sh_quote(self.pkgname_main)}\n")
                continue
            if name == "pkgver":
                v = str(self.values.get(name, ""))
                sv = sanitize(v)
                self.report["pkgver_original"] = v
                self.report["pkgver_apk"] = sv
                if sv != v:
                    out.append(f"# 原 Arch pkgver={v}；apk 版本格式不允許（且不得含提交哈希），已正規化：\n")
                    out.append(f"pkgver={sh_quote(sv)}\n")
                    self.warn(f"pkgver 已正規化：{v} -> {sv}")
                else:
                    out.append(f"pkgver={sh_quote(v)}\n")
                continue
            if name == "pkgrel":
                v = str(self.values.get(name, ""))
                out.append(f"pkgrel={sh_quote(v)}\n")
                continue
            if name == "pkgdesc":
                v = str(self.values.get(name, ""))
                v = " ".join(v.split())
                vb = v.encode("utf-8")
                if len(vb) > 127:
                    v = vb[:127].decode("utf-8", "ignore")
                    self.warn("pkgdesc 超過 abuild 的 127 bytes 上限，已截斷")
                out.append(f"pkgdesc={sh_quote(v)}\n")
                continue
            if name == "url":
                out.append(f"url={sh_quote(str(self.values.get(name, '')))}\n")
                continue
            if name == "arch":
                v = self.values.get(name)
                elems = v if isinstance(v, list) else [v]
                mapped = []
                for e in elems:
                    e = (e or "").strip()
                    if not e:
                        continue
                    if e == "$CARCH":
                        mapped.append(TARGET_CARCH)
                    elif e in ARCH_MAP:
                        mapped.append(ARCH_MAP[e])
                    else:
                        mapped.append(e)
                        self.warn(f"未知 arch 值：{e}")
                if "all" in mapped:
                    mapped = ["all"]
                out.append(f"arch={sh_quote(' '.join(dict.fromkeys(mapped)))}\n")
                continue
            if name == "license":
                v = self.values.get(name)
                elems = v if isinstance(v, list) else ([v] if v else [])
                out.append(f"license={sh_quote(' '.join(elems))}\n")
                continue
            if name in ("depends", "makedepends", "checkdepends", "provides", "replaces"):
                elems = self._get_list(name)
                if name == "provides":
                    own = set(self.pkgname_list or [])
                    kept, removed = [], []
                    for e in elems:
                        if re.split(r'[<>=~]', e, maxsplit=1)[0] in own:
                            removed.append(e)
                        else:
                            kept.append(e)
                    elems = kept
                    if removed:
                        out.append("# abuild 不允許 provides 包含本套件自己的名字，已移除："
                                   + " ".join(removed) + "\n")
                        self.warn("provides 已移除本套件自己的名字：" + " ".join(removed))
                elems = [sanitize_dep(e) for e in elems]
                if name == "depends" and conflicts:
                    extra = [sanitize_dep(c if c.startswith("!") else "!" + c) for c in conflicts if c]
                    out.append("# Arch 的 conflicts 已轉成 depends 的 !包名（abuild 不支援 $conflicts）："
                               + " ".join(conflicts) + "\n")
                    elems = elems + extra
                if name == "makedepends" and git_sources and not any(x == "git" or x.startswith("git=") for x in elems):
                    if any("git+" in x for x in git_sources):
                        elems = elems + ["git"]
                        out.append("# 原 git+ source 需要在 prepare() 裡 git clone，已補 makedepends=git\n")
                    if any("hg+" in x for x in git_sources):
                        elems = elems + ["mercurial"]
                        out.append("# 原 hg+ source 需要在 prepare() 裡 hg clone，已補 makedepends=mercurial\n")
                out.append(f"{name}={sh_quote(' '.join(elems))}\n" if elems else f'{name}=""\n')
                continue
            if name in ("optdepends", "groups", "backup", "validpgpkeys", "noextract"):
                elems = self._get_list(name)
                out.append(f"# Arch 的 {name}（abuild/apk 無此欄位，原樣記錄）：\n")
                for e in elems:
                    out.append(f"#   {e}\n")
                continue
            if name == "conflicts":
                # 已併入 depends 的 !包名（見 depends 分支）
                continue
            if name in self.arch_only_fields:
                elems = self._get_list(name)
                out.append(f"# Arch 的 {name}（架構專屬欄位）：" + " ".join(elems) + "\n")
                continue
            if name == "options":
                elems = self._get_list(name)
                mapped = []
                ignores = []
                for e in elems:
                    if e in OPTION_MAP:
                        if OPTION_MAP[e]:
                            mapped.append(OPTION_MAP[e])
                        else:
                            ignores.append(e)
                    elif e in OPTION_IGNORE:
                        ignores.append(e)
                    else:
                        ignores.append(e)
                out.append(f"options={sh_quote(' '.join(mapped))}\n" if mapped else 'options=""\n')
                if ignores:
                    out.append("# 以下 Arch options 在 abuild 沒有對應，已忽略：" + " ".join(ignores) + "\n")
                continue
            if name == "source" or any(name == "source_" + s for s in ARCH_SUFFIXES):
                if not emitted_sources:
                    out.extend(self._emit_sources_and_sums(git_sources))
                    emitted_sources = True
                continue
            if name in SUM_VARS or any(name == s + "_" + sfx for s in SUM_VARS for sfx in ARCH_SUFFIXES):
                if not emitted_sources:
                    out.extend(self._emit_sources_and_sums(git_sources))
                    emitted_sources = True
                continue
            if name == "install":
                if not emitted_install:
                    out.extend(self._emit_install())
                    emitted_install = True
                continue
            # 其他自訂變數
            val = self.values.get(name)
            if isinstance(val, list):
                joined = " ".join(str(x) for x in val)
                self.custom_arrays.add(name)
                out.append("# 原為 bash 陣列（POSIX sh 不支援），已轉成以空白分隔的字串：\n")
                out.append(f"{name}={sh_quote(joined)}\n")
                continue
            if self.code_evaluated and name in self.code_evaluated_vars:
                out.append("# 已由頂層指令求值展開：\n")
                out.append(f"{name}={sh_quote(str(val))}\n")
                continue
            # 原樣保留
            out.extend(payload["raw"].splitlines(keepends=True))
            if not payload["raw"].endswith("\n"):
                out.append("\n")

        if not emitted_sources:
            out.extend(self._emit_sources_and_sums(git_sources))
        if not emitted_install:
            out.extend(self._emit_install())

        # git source 但原 PKGBUILD 沒有 prepare() → 補一個 prepare()
        if git_sources and "prepare" not in self.func_names:
            out.extend(self._git_prepare_only(git_sources))
        elif not git_sources and "prepare" not in self.func_names and \
                any(w.endswith(".patch") or ".patch::" in w for w in base_src + arch_src):
            out.append(
                "# 原 PKGBUILD 沒有 prepare()，而 abuild 預設的 default_prepare 會自動套用 source 裡的\n"
                "# *.patch（與原 PKGBUILD 行為不同），因此明確定義空的 prepare()；\n"
                "# 若要改用自動套用，請把本函式內容改成 default_prepare。\n"
                "prepare() {\n\t:\n}\n"
            )

        self.report["git_sources"] = git_sources
        self.report["install_files"] = sorted(os.path.basename(x) for x in self.install_files)
        return "".join(out)

    def _fallback_pkgdesc(self, main_func):
        candidates = []
        if main_func:
            candidates.append(main_func)
        if "package" in self.func_names:
            candidates.append("package")
        for fn in candidates:
            for l in self.func_items[fn]["lines"]:
                m = re.match(r"^\s*pkgdesc=(.*)$", l)
                if not m:
                    continue
                raw, _ = _strip_comment(m.group(1).strip())
                try:
                    val = expand_string(raw.strip(), self.env, double_quoted=False)
                except ConversionError:
                    val = raw.strip("'\"")
                val = " ".join(val.split())
                if val and val != "__UNKNOWN_CMDSUBST__":
                    return val[:127]
        return f"{self.pkgname_main}（由 Arch PKGBUILD 轉換）"

    def _convert_func_lines(self, lines, func_name):
        """把函式本體裡的 bash 專屬語法改成 busybox ash 能解析的 POSIX 寫法：
        * Arch split metadata（depends／provides／conflicts／replaces…）的陣列指派：註解掉（abuild 不支援動態設定）。
        * 其他 local／自訂陣列：轉成以空白分隔的純量字串（`"${arr[@]}"` 後處理改成 `$arr`）。
        * 含空白元素的陣列：轉成 eval 樣式（保留元素邊界）。
        * `<<<`：改成 `< <(printf '%s\n' ...)`。
        * `mapfile -t NAME < <(cmd)`：改成 `NAME=$(cmd)`。
        * `${var@Q}`／`${var@U}`：改成 ash 支援的寫法。
        """
        # 先拆解 `local a b=(...)`（ash 不支援一行宣告多個 local 又帶陣列）
        expanded_lines = []
        for l in lines:
            ml = re.match(
                r"^(\s*)(local|declare)\s+((?:[A-Za-z_][A-Za-z0-9_]*\s+)+)"
                r"([A-Za-z_][A-Za-z0-9_]*)=\((.*)$", l)
            if ml:
                indent0, kw0, extras, name0, rest0 = ml.groups()
                if not rest0.startswith("-"):
                    for ex in extras.split():
                        expanded_lines.append(f"{indent0}{kw0} {ex}\n")
                    expanded_lines.append(f"{indent0}{kw0} {name0}=({rest0}")
                    continue
            expanded_lines.append(l)
        lines = expanded_lines
        # 收集函式內 local 與 for 迴圈的變數名稱（判斷陣列元素是否引用執行期變數）
        local_vars = set()
        for l in lines:
            for mm in re.finditer(
                    r"(?:\blocal\b|\bfor\b)\s+([A-Za-z_][A-Za-z0-9_]*(?:\s+[A-Za-z_][A-Za-z0-9_]*)*)", l):
                for tok in mm.group(1).split():
                    local_vars.add(tok)
            for mm in re.finditer(
                    r"\blocal\b\s+((?:[A-Za-z_][A-Za-z0-9_]*\s+)*[A-Za-z_][A-Za-z0-9_]*)=\(", l):
                for tok in mm.group(1).split():
                    local_vars.add(tok)
        out = []
        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            m = _find_array_assign(line)
            if m:
                prefix = line[:m.start()]
                decl = m.group(1)
                name = m.group(2)
                op = "+=" if m.group(3) else "="
                paren_pos = m.end() - 1
                joined = line[paren_pos:]
                j = i
                while _match_paren(joined, 0) == -1 and j + 1 < n:
                    j += 1
                    joined += lines[j]
                close = _match_paren(joined, 0)
                block = lines[i:j + 1]
                if close == -1:
                    out.extend(block)
                    i = j + 1
                    continue
                inner = joined[1:close]
                tail = joined[close + 1:]
                prefix_kw = ((decl + " ") if decl else "")
                if name in FUNC_META_VARS or name.startswith("source_") or name in SUM_VARS or name.endswith("sums"):
                    out.append("# [Arch split 套件 metadata，abuild 不支援在函式內動態設定，已註解] "
                               + block[0].split("\n", 1)[0] + "\n")
                    for bl in block[1:]:
                        out.append("# " + bl if not bl.startswith("#") else bl)
                    self.warn(f"函式 {func_name}() 內的 Arch metadata 已註解：{name}")
                    indent0 = re.match(r"^\s*", block[0]).group(0)
                    out.append(f"{indent0}:  # 佔位：避免分支被註解後變成空分支\n")
                    i = j + 1
                    continue
                stripped = inner.strip()
                if stripped.startswith("$(") and _match_paren(stripped, 1) == len(stripped) - 1:
                    if op == "+=":
                        out.append(f'{prefix}{prefix_kw}{name}="${{{name}}} {stripped}"{tail}')
                    else:
                        out.append(f"{prefix}{prefix_kw}{name}={stripped}{tail}")
                    self.custom_arrays.add(name)
                    self.warn(f"函式 {func_name}() 內動態陣列已轉成純量：{name}")
                    i = j + 1
                    continue
                raw_words = split_raw_words(inner)
                uses_local = False
                for w in raw_words:
                    for vm in re.finditer(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", w):
                        if vm.group(1) in local_vars:
                            uses_local = True
                if uses_local:
                    text_dq = " ".join(_raw_word_to_dq(w) for w in raw_words)
                    self.custom_arrays.add(name)
                    if op == "+=":
                        out.append(f'{prefix}{prefix_kw}{name}="${{{name}}} {text_dq}"{tail}')
                    else:
                        out.append(f'{prefix}{prefix_kw}{name}="{text_dq}"{tail}')
                    i = j + 1
                    continue
                try:
                    values = eval_words(raw_words, self.env)
                except ConversionError:
                    values = [w.strip("'\"") for w in raw_words]
                if any(re.search(r"\s", v) for v in values):
                    esc = " ".join(v.replace("\\", "\\\\").replace(" ", "\\ ") for v in values)
                    self.eval_arrays.add(name)
                    self.custom_arrays.add(name)
                    self.warn(f"函式 {func_name}() 內陣列 {name} 含空白元素，已轉成 eval 樣式純量")
                    if op == "+=":
                        out.append(f'{prefix}{prefix_kw}{name}="${{{name}}} {esc}"{tail}')
                    else:
                        out.append(f"{prefix}{prefix_kw}{name}={shlex.quote(esc)}{tail}")
                else:
                    joined_vals = " ".join(values)
                    self.custom_arrays.add(name)
                    if op == "+=":
                        out.append(f'{prefix}{prefix_kw}{name}="${{{name}}} {joined_vals}"{tail}')
                    else:
                        out.append(f"{prefix}{prefix_kw}{name}={shlex.quote(joined_vals)}{tail}")
                i = j + 1
                continue
            out.append(line)
            i += 1
        res = self._postprocess_lines(out)
        return [l if l.endswith("\n") else l + "\n" for l in res]

    def _postprocess_lines(self, lines):
        out = []
        heredoc = None
        heredoc_quoted = False
        for raw in lines:
            line = raw
            if heredoc is not None:
                if not heredoc_quoted:
                    line = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)@Q\}",
                                  lambda mm: "'${" + mm.group(1) + "}'", line)
                    line = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)@U\}",
                                  lambda mm: "$(printf '%s' \"${" + mm.group(1) + "}\" | tr '[:lower:]' '[:upper:]')", line)
                out.append(line)
                if line.strip() == heredoc:
                    heredoc = None
                continue
            if line.lstrip().startswith("#"):
                out.append(line)
                continue
            if "<<<" in line:
                line = _rewrite_herestring(line)
            me = re.match(r"^(\s*)rm\s+(-[rf]+\s+)?([^\s]+)/!\(([^)]+)\)\s*$", line)
            if me:
                ind, _opts, dirp, pat = me.groups()
                line = (f'{ind}for __x in {dirp}/*; do '
                        f'case "${{__x##*/}}" in {pat}) ;; *) rm -rf "$__x" ;; esac; done\n')
            m = re.match(r"^(\s*)mapfile\s+-t\s+([A-Za-z_][A-Za-z0-9_]*)\s+<\s+<\((.*)\)\s*$", line)
            if m:
                line = f"{m.group(1)}{m.group(2)}=$({m.group(3)})\n"
            line = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)@Q\}",
                          lambda mm: "'${" + mm.group(1) + "}'", line)
            line = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)@U\}",
                          lambda mm: "$(printf '%s' \"${" + mm.group(1) + "}\" | tr '[:lower:]' '[:upper:]')", line)
            need_eval = [False]

            def arr_repl(mm):
                name = mm.group(1) or mm.group(2)
                if name in self.eval_arrays:
                    need_eval[0] = True
                return "$" + name
            line = re.sub(
                r'"\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}"|\$\{([A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}',
                arr_repl, line)
            if need_eval[0] and not re.match(r"^\s*eval\b", line):
                line = re.sub(r"^(\s*)", r"\1eval ", line, count=1)
            # bash 的 (( expr )) 算術指令：busybox ash 不支援，改成 [ $((expr)) -ne 0 ]
            if "((" in line:
                line = re.sub(r"(?<!\$)\(\((.*?)\)\)", lambda mm: "[ $(( " + mm.group(1) + " )) -ne 0 ]", line)
            hm = re.search(r"<<(?!<)\s*-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", line)
            if hm:
                heredoc = hm.group(2)
                heredoc_quoted = bool(hm.group(1))
            out.append(line)
        return out

    def _get_list(self, name):
        v = self.values.get(name)
        if isinstance(v, list):
            return [x for x in v if x != ""]
        if isinstance(v, str):
            return [x for x in v.split() if x]
        return []

    def _raw_sources(self):
        base_raw = []
        arch_raw = []
        other = {}
        for kind, payload in self.items:
            if kind != "assign":
                continue
            a = parse_assignment(payload)
            if a["name"] == "source":
                base_raw = a["raw_words"] or []
            elif a["name"] == "source_" + TARGET_CARCH:
                arch_raw = a["raw_words"] or []
            elif a["name"].startswith("source_"):
                other[a["name"]] = a["raw_words"] or []
        return base_raw, arch_raw, other

    def _eval_sources(self):
        base_raw, arch_raw, other = self._raw_sources()
        base_eval = eval_words(base_raw, self.env)
        arch_eval = eval_words(arch_raw, self.env)
        other_eval = {k: eval_words(v, self.env) for k, v in other.items()}
        return base_eval, arch_eval, other_eval

    def _split_git(self, evals):
        normal = []
        gits = []
        for w in evals:
            url = w.split("::", 1)[1] if "::" in w else w
            if re.match(r'^(git|hg|svn|bzr)\+', url):
                gits.append(w)
            else:
                normal.append(w)
        return normal, gits

    def _name_of(self, w):
        if "::" in w:
            return w.split("::", 1)[0]
        u = re.sub(r'^[A-Za-z0-9]+\+', '', w)
        u = u.split("#", 1)[0]
        if "://" in u:
            return u.rstrip("/").rsplit("/", 1)[-1]
        return w

    def _emit_sources_and_sums(self, git_sources):
        out = []
        base_eval, arch_eval, other_eval = self._eval_sources()
        base_normal, base_git = self._split_git(base_eval)
        arch_normal, arch_git = self._split_git(arch_eval)
        all_normal = base_normal + arch_normal
        all_git = base_git + arch_git

        if all_git:
            out.append("# 原 Arch 的 VCS 來源（abuild 不支援 git+ 來源，改在 prepare() 內 git clone）：\n")
            for g in all_git:
                out.append(f"#   {g}\n")
        for k in sorted(other_eval):
            out.append(f"# 原 Arch 的非 {TARGET_CARCH} 專屬來源 {k}（未轉換）：\n")
            for w in other_eval[k]:
                out.append(f"#   {w}\n")

        out.append(f"source={sh_quote(' '.join(all_normal))}\n" if all_normal else 'source=""\n')

        # 校驗和：先找 base / x86_64 的 sums 陣列
        sums_by_name = {}
        for kind, payload in self.items:
            if kind != "assign":
                continue
            a = parse_assignment(payload)
            if a["name"] in SUM_VARS or any(a["name"] == s + "_" + TARGET_CARCH for s in SUM_VARS):
                sums_by_name[a["name"]] = a["raw_words"] or []

        base_names = [self._name_of(w) for w in base_eval]
        arch_names = [self._name_of(w) for w in arch_eval]
        normal_names = [self._name_of(w) for w in all_normal]

        def sums_ok(algo):
            b = sums_by_name.get(algo)
            a = sums_by_name.get(algo + "_" + TARGET_CARCH)
            if b is not None and len(b) != len(base_names):
                return None
            if a is not None and len(a) != len(arch_names):
                return None
            if b is None and a is None:
                return None
            ev_b = eval_words(b, self.env) if b else []
            ev_a = eval_words(a, self.env) if a else []
            pairs = list(zip(ev_b, base_names)) + list(zip(ev_a, arch_names))
            return pairs

        chosen = None
        pairs = None
        for algo in ("sha512sums", "sha256sums"):
            p = sums_ok(algo)
            if p is not None:
                chosen, pairs = algo, p
                break
        if chosen is None:
            for algo in ("b2sums", "md5sums", "sha1sums"):
                p = sums_ok(algo)
                if p is not None:
                    chosen, pairs = algo, p
                    break

        if pairs is not None:
            kept = [(h, nm) for (h, nm) in pairs if nm in normal_names]
            if chosen in ("sha512sums", "sha256sums") and len(kept) == len(all_normal):
                flat = "\n".join(f"{h}  {nm}" for h, nm in kept)
                out.append(f"{chosen}=\"{flat}\"\n")
            elif len(kept) == len(all_normal):
                out.append(f"# 原 PKGBUILD 使用 {chosen}；abuild 只支援 sha256sums／sha512sums，\n")
                out.append("# 無法由現有摘要換算，請在能取得來源的環境執行 abuild checksum 更新以下佔位值：\n")
                flat = "\n".join(f"SKIP  {nm}" for _, nm in kept)
                out.append(f'sha256sums="{flat}"\n')
                self.warn(f"原校驗和為 {chosen}，已放 SKIP 佔位，需 abuild checksum")
            else:
                out.append("# 原始 " + chosen + " 無法對齊轉換後的 source（含 git+ 來源或 arch 專屬來源），請執行 abuild checksum\n")
                out.append('sha256sums=""\n')
                self.warn(f"{chosen} 對不上 source，需 abuild checksum")
        else:
            fallback_done = False
            for algo in SUM_VARS:
                b = sums_by_name.get(algo)
                a = sums_by_name.get(algo + "_" + TARGET_CARCH)
                evs = (eval_words(b, self.env) if b else []) + (eval_words(a, self.env) if a else [])
                if evs and all(x == "SKIP" for x in evs) and all_normal:
                    out.append(f"# 原 PKGBUILD 的 {algo} 數量與 source 不符（全為 SKIP）；\n")
                    out.append("# 已為轉換後的 source 產生 SKIP 佔位，請在能取得來源的環境執行 abuild checksum：\n")
                    flat = "\n".join(f"SKIP  {nm}" for nm in normal_names)
                    out.append(f'sha256sums="{flat}"\n')
                    self.warn(f"原校驗和為 {algo} 且數量與 source 不符（全為 SKIP），已放 SKIP 佔位，需 abuild checksum")
                    fallback_done = True
                    break
            if not fallback_done:
                out.append("# 找不到可對齊的校驗和，請執行 abuild checksum\n")
                out.append('sha256sums=""\n')
                self.warn("找不到可用的校驗和")
        return out

    def _parse_git_source(self, w):
        """回傳 (別名, 完整URL, 目錄名, 額外 checkout 指令)"""
        url = w
        alias = None
        if "::" in w:
            alias, url = w.split("::", 1)
        vcs = "git"
        m_vcs = re.match(r'^(git|hg|svn|bzr)\+', url)
        if m_vcs:
            vcs = m_vcs.group(1)
            url = url[len(vcs) + 1:]
        frag = ""
        if "#" in url:
            url, frag = url.split("#", 1)
        # mkepkg 風格 dir 名：alias 優先，否則 URL basename 去掉 .git
        if alias:
            dirname = alias
            # alias 可能帶 .git?
            if dirname.endswith(".git"):
                dirname = dirname[:-4]
        else:
            base = url.rstrip("/").rsplit("/", 1)[-1]
            dirname = base[:-4] if base.endswith(".git") else base
        # fragment 可能多個，以逗號或 & 分隔？
        checkout = ""
        if frag:
            # 支援 branch=、tag=、commit=
            parts = re.split(r"[,&]", frag)
            for p in parts:
                p = p.strip()
                if p.startswith("branch="):
                    checkout = p.split("=", 1)[1]
                elif p.startswith("tag="):
                    checkout = p.split("=", 1)[1]
                elif p.startswith("commit="):
                    checkout = p.split("=", 1)[1]
                elif p.startswith("signed"):
                    continue
                elif p and "=" not in p:
                    checkout = p
        return alias, url, dirname, checkout, vcs

    def _git_clone_lines(self, git_sources):
        lines = []
        lines.append("\t# ===== 由 PKGBUILD 轉換：abuild 不支援 git+ 來源，仿 makepkg clone 到 $srcdir/<目錄> =====\n")
        for w in git_sources:
            alias, url, dirname, checkout, vcs = self._parse_git_source(w)
            lines.append(f"\t# 原 source：{w}\n")
            if vcs == "hg":
                lines.append(f"\tif [ ! -d \"$srcdir/{dirname}/.hg\" ]; then\n")
                lines.append(f"\t\thg clone {sh_quote(url)} \"$srcdir/{dirname}\" || return 1\n")
                lines.append("\telse\n")
                lines.append(f"\t\thg -R \"$srcdir/{dirname}\" pull || return 1\n")
                lines.append("\tfi\n")
                if checkout:
                    lines.append(f"\thg -R \"$srcdir/{dirname}\" update -q -r {sh_quote(checkout)} || return 1\n")
                else:
                    lines.append(f"\thg -R \"$srcdir/{dirname}\" update -q || return 1\n")
            else:
                lines.append(f"\tif [ ! -d \"$srcdir/{dirname}/.git\" ]; then\n")
                lines.append(f"\t\tgit clone --no-progress {sh_quote(url)} \"$srcdir/{dirname}\" || return 1\n")
                lines.append("\telse\n")
                lines.append(f"\t\tgit -C \"$srcdir/{dirname}\" fetch --all -p || return 1\n")
                lines.append("\tfi\n")
                if checkout:
                    lines.append(f"\tgit -C \"$srcdir/{dirname}\" checkout -q {sh_quote(checkout)} || return 1\n")
                else:
                    # 仿 makepkg：回到預設分支 HEAD
                    lines.append(f"\tgit -C \"$srcdir/{dirname}\" checkout -q HEAD || return 1\n")
        lines.append("\t# ===== 以下為原 PKGBUILD 的 prepare() =====\n")
        return lines

    def _inject_git_prepare(self, lines, git_sources):
        # 找到 function 的開頭大括號行，在其後插入
        result = []
        inserted = False
        for idx, l in enumerate(lines):
            result.append(l)
            if not inserted and "{" in l:
                result.extend(self._git_clone_lines(git_sources))
                inserted = True
        if not inserted:
            result.extend(self._git_clone_lines(git_sources))
        return result

    def _git_prepare_only(self, git_sources):
        lines = ["# 原 PKGBUILD 沒有 prepare()；這裡補上 git+ 來源的 clone 區塊\n", "prepare() {\n"]
        lines.extend(self._git_clone_lines(git_sources))
        lines.append("\t:\n}\n")
        return lines

    def fix_initd_shebangs(self):
        """Alpine 的 openrc-run 在 /sbin/openrc-run；Arch/Artix 的 initd 用 /usr/bin/openrc-run。
        回傳已修正的檔名清單。"""
        fixed = []
        try:
            base_eval, arch_eval, _ = self._eval_sources()
        except Exception:
            return fixed
        for w in base_eval + arch_eval:
            nm = self._name_of(w)
            if not nm.endswith(".initd"):
                continue
            fp = os.path.join(self.pkgdir, nm)
            if not os.path.isfile(fp):
                continue
            txt = open(fp, encoding="utf-8", errors="replace").read()
            if txt.startswith("#!/usr/bin/openrc-run"):
                txt = "#!/sbin/openrc-run" + txt[len("#!/usr/bin/openrc-run"):]
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(txt)
                fixed.append(nm)
        if fixed:
            self.report["initd_shebang_fixed"] = fixed
        return fixed

    def _emit_install(self):
        out = []
        inst = self.values.get("install")
        if not inst:
            return out
        fname = str(inst).strip()
        path = os.path.join(self.pkgdir, fname)
        if not os.path.isfile(path):
            self.warn(f"install 檔不存在：{fname}")
            out.append(f"# 原 install={fname} 檔案不存在，未轉換\n")
            return out
        content = open(path, encoding="utf-8", errors="replace").read()
        funcs = re.findall(r"(?m)^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{", content)
        phases = [f for f in funcs if f in PHASE_MAP]
        if not phases:
            self.warn(f"{fname} 沒有認得的 install 函式（{funcs}）")
            out.append(f"# 原 Arch install 檔 {fname} 沒有認得的階段函式，未轉換\n")
            return out
        scripts = []
        for ph in phases:
            apk_ph = PHASE_MAP[ph]
            script_name = f"{self.pkgname_main}.{apk_ph}"
            target = os.path.join(self.pkgdir, script_name)
            body = content
            if body.startswith("#!"):
                body = "#" + body
            script = (
                "#!/bin/sh\n"
                f"# 由 Arch 的 {fname} 的 {ph}() 轉換成 apk 的 {apk_ph} script。\n"
                "# apk 會直接執行整個 script；這裡保留原 .install 全文（含輔助變數與函式），最後呼叫原函式。\n"
                + body.rstrip("\n") + "\n\n"
                + f'{ph} "$@"\n'
            )
            self.install_files[target] = script
            scripts.append(script_name)
        out.append("# Arch 的 install 檔 " + fname + " 已轉成 apk install scripts：\n")
        out.append("#   " + " ".join(f"{ph}() -> {self.pkgname_main}.{PHASE_MAP[ph]}" for ph in phases) + "\n")
        out.append(f"install={sh_quote(' '.join(scripts))}\n")
        return out


def sh_quote(s):
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return '"' + s + '"'


def parse_assignment(item):
    name = item["name"]
    op = item["op"]
    raw = item["raw"]
    first_line = raw.split("\n", 1)[0]
    m = re.match(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\+?=(.*)$", first_line)
    rhs = m.group(1)
    lines = raw.splitlines(keepends=True)
    if len(lines) > 1:
        rhs = rhs + "\n" + "".join(lines[1:])
    code, comment = _strip_comment(rhs)
    rhs_code = code
    kind = "scalar"
    raw_words = None
    if rhs_code.lstrip().startswith("("):
        start = rhs_code.index("(")
        end = _match_paren(rhs_code, start)
        if end == -1:
            raise ConversionError(f"{name}: 陣列括號未閉合")
        kind = "array"
        inner = rhs_code[start + 1:end]
        raw_words = split_raw_words(inner)
    return {
        "name": name, "op": op, "kind": kind,
        "rhs": rhs_code, "raw_words": raw_words, "comment": comment,
    }


def find_pkgbuilds(root):
    result = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        if "PKGBUILD" in filenames:
            result.append(dirpath)
    return sorted(result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--report", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default=None)
    args = ap.parse_args()
    dirs = find_pkgbuilds(args.repo)
    if args.only:
        only = set(args.only.split(","))
        dirs = [d for d in dirs if os.path.basename(d) in only]
    report = []
    for d in dirs:
        try:
            conv = PackageConverter(d)
            text = conv.convert()
            rep = conv.report
            rep["ok"] = True
            rep["text_len"] = len(text)
            if not args.dry_run:
                with open(os.path.join(d, "APKBUILD"), "w", encoding="utf-8") as f:
                    f.write(text)
                for target, content in conv.install_files.items():
                    with open(target, "w", encoding="utf-8") as f:
                        f.write(content)
                    os.chmod(target, 0o755)
                os.remove(os.path.join(d, "PKGBUILD"))
                fixed = conv.fix_initd_shebangs()
                if fixed:
                    print("FIXED initd shebang:", d, fixed)
        except Exception as e:
            rep = {"pkgdir": os.path.basename(d), "ok": False, "error": f"{type(e).__name__}: {e}"}
        report.append(rep)
    ok = sum(1 for r in report if r.get("ok"))
    print(f"converted {ok}/{len(report)}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    for r in report:
        if not r.get("ok"):
            print("FAIL", r.get("pkgdir"), r.get("error"))
        elif r.get("warnings"):
            print("WARN", r.get("pkgdir"), "; ".join(r["warnings"]))
    return 0 if ok == len(report) else 1


if __name__ == "__main__":
    sys.exit(main())
