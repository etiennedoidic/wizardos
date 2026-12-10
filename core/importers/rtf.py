"""Convert RTF documents to plain text using the Python standard library.

``rtf_to_text`` walks the RTF group structure, drops destination and ignorable
groups (font tables, color tables, stylesheets, document info, pictures, field
instructions, ``{\\*...}`` groups, and similar metadata), and decodes the
remaining text. ``\\uN`` Unicode escapes honor ``\\ucN`` fallback skips,
including negative ``N``. ``\\'hh`` bytes use cp1252 unless ``\\ansicpg``
selects another code page.

List markers are kept: ``\\bullet``, and the text of ``\\pntext`` / ``\\listtext``
groups. ``\\par``, ``\\line``, ``\\sect``, and ``\\page`` become line breaks.
``\\tab`` becomes a tab. ``\\{``, ``\\}``, and ``\\\\`` are literal braces and
backslashes. ``\\-`` (optional hyphen) is omitted; ``\\_`` is a non-breaking
hyphen and ``\\~`` is a non-breaking space.
"""

from __future__ import annotations

import codecs
import os
from dataclasses import dataclass, replace
from pathlib import Path

__all__ = ["read_rtf", "rtf_to_text", "rtf_to_text_bytes"]

# Destinations whose contents are metadata or generated machinery, not prose.
# The first control word of a group names its destination. ``listtext`` and
# ``pntext`` are intentionally absent so bullet labels survive.
_SKIP_DESTINATIONS = frozenset(
    {
        "fonttbl",
        "colortbl",
        "stylesheet",
        "info",
        "pict",
        "object",
        "objdata",
        "objclass",
        "objname",
        "objalias",
        "objtime",
        "objsect",
        "oleclsid",
        "datastore",
        "themedata",
        "colorschememapping",
        "latentstyles",
        "expandedcolortbl",
        "listtable",
        "listoverridetable",
        "listpicture",
        "listoverride",
        "listlevel",
        "listname",
        "liststylename",
        "list",
        "leveltext",
        "levelnumbers",
        "lfolevel",
        "revtbl",
        "rsidtbl",
        "generator",
        "xmlnstbl",
        "filetbl",
        "fontemb",
        "fontfile",
        "falt",
        "fldinst",
        "datafield",
        "formfield",
        "ffname",
        "ffdeftext",
        "ffformat",
        "ffhelptext",
        "ffstattext",
        "fldtype",
        "nonshppict",
        "shppict",
        "shp",
        "shpinst",
        "shpgrp",
        "shprslt",
        "blipuid",
        "picprop",
        "printim",
        "background",
        "pn",
        "pnseclvl",
        "author",
        "creatim",
        "doccomm",
        "operator",
        "company",
        "keywords",
        "title",
        "subject",
        "manager",
        "category",
        "comment",
        "version",
        "userprops",
        "propname",
        "staticval",
        "template",
        "xmlopen",
        "xmlclose",
        "xmlname",
        "xmlattrname",
        "xmlattrvalue",
        "bkmkstart",
        "bkmkend",
        "xe",
        "tc",
        "txe",
        "rxe",
        "password",
        "passwordhash",
        "keycode",
        "wgrffmtfilter",
        "pgptbl",
        "factoidname",
        "annotation",
        "atnid",
        "atnauthor",
        "atnref",
        "atndate",
        "atnicn",
        "atnparent",
        "atntime",
    }
)

# Destinations that hold visible list labels. Kept even inside ``{\\*...}``.
_TEXT_DESTINATIONS = frozenset({"listtext", "pntext", "pntxta", "pntxtb"})

_WORD_TEXT = {
    "par": "\n",
    "line": "\n",
    "sect": "\n",
    "page": "\n",
    "column": "\n",
    "row": "\n",
    "nestrow": "\n",
    "tab": "\t",
    "cell": "\t",
    "nestcell": "\t",
    "bullet": "\u2022",
    "endash": "\u2013",
    "emdash": "\u2014",
    "enspace": "\u2002",
    "emspace": "\u2003",
    "qmspace": "\u2005",
    "lquote": "\u2018",
    "rquote": "\u2019",
    "ldblquote": "\u201c",
    "rdblquote": "\u201d",
    "ltrmark": "\u200e",
    "rtlmark": "\u200f",
    "zwnj": "\u200c",
    "zwj": "\u200d",
}

_SYMBOL_TEXT = {
    "{": "{",
    "}": "}",
    "\\": "\\",
    "~": "\u00a0",
    "_": "\u2011",
}

# Windows code page ids used by ``\ansicpg``. Unknown ids fall through to
# ``cp<N>`` and then cp1252 when Python has no such codec.
_CODEPAGES = {
    437: "cp437",
    708: "cp708",
    850: "cp850",
    852: "cp852",
    855: "cp855",
    857: "cp857",
    860: "cp860",
    861: "cp861",
    862: "cp862",
    863: "cp863",
    865: "cp865",
    866: "cp866",
    869: "cp869",
    874: "cp874",
    932: "cp932",
    936: "cp936",
    949: "cp949",
    950: "cp950",
    1250: "cp1250",
    1251: "cp1251",
    1252: "cp1252",
    1253: "cp1253",
    1254: "cp1254",
    1255: "cp1255",
    1256: "cp1256",
    1257: "cp1257",
    1258: "cp1258",
    10000: "mac_roman",
    54936: "gb18030",
    65001: "utf-8",
}

_CHARSET_WORDS = {
    "ansi": "cp1252",
    "mac": "mac_roman",
    "pc": "cp437",
    "pca": "cp850",
}


def rtf_to_text(rtf: str) -> str:
    """Return the plain text of an RTF document.

    ``rtf`` is the document source. Characters above U+00FF are already
    decoded Unicode and are copied through. Code units U+0080–U+00FF (a
    Latin-1 view of the original bytes) are decoded with the active code
    page. Bytes belong in :func:`rtf_to_text_bytes`; files in :func:`read_rtf`.
    """
    if not isinstance(rtf, str):
        raise TypeError(f"rtf must be str, not {type(rtf).__name__}")
    if not rtf:
        return ""
    if rtf.startswith("\ufeff"):
        rtf = rtf[1:]
    return _Converter(rtf).convert()


def rtf_to_text_bytes(data: bytes) -> str:
    """Return the plain text of an RTF byte string.

    A leading UTF-8 BOM is stripped. Every remaining byte is preserved so
    ``\\'hh`` and raw high bytes follow the document code page.
    """
    if not isinstance(data, bytes):
        raise TypeError(f"data must be bytes, not {type(data).__name__}")
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return rtf_to_text(data.decode("latin-1"))


def read_rtf(path: str | os.PathLike[str]) -> str:
    """Read an RTF file at ``path`` and return its plain text."""
    return rtf_to_text_bytes(Path(path).read_bytes())


def _is_letter(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_hex(ch: str) -> bool:
    return _is_digit(ch) or ("a" <= ch <= "f") or ("A" <= ch <= "F")


def _codepage_name(page: int) -> str:
    return _CODEPAGES.get(page, f"cp{page}")


@dataclass(frozen=True, slots=True)
class _Group:
    """Group-scoped character state. Destinations inherit ``skip``."""

    uc: int = 1
    encoding: str = "cp1252"
    skip: bool = False
    starred: bool = False
    at_start: bool = False


class _Converter:
    def __init__(self, source: str) -> None:
        self.s = source
        self.n = len(source)
        self.i = 0
        self.out: list[str] = []
        self.stack: list[_Group] = []
        self.state = _Group()
        self._decoder: codecs.IncrementalDecoder | None = None
        self._enc_name = "cp1252"
        self._pending_high: int | None = None

    def convert(self) -> str:
        while self.i < self.n:
            ch = self.s[self.i]
            if ch == "{":
                self.i += 1
                self._open_group()
                continue
            if ch == "}":
                self.i += 1
                self._close_group()
                continue
            if ch == "\\":
                self._control()
                continue
            # While the destination word is still pending, whitespace is the
            # RTF writer's line wrapping, not document text. CR/LF elsewhere
            # are always ignored; other C0 controls are not text either.
            if self.state.at_start and ch in " \t\r\n\v\f\x00":
                self.i += 1
                continue
            if ord(ch) < 32:
                self.i += 1
                continue
            self._touch_group_start(None)
            if not self.state.skip:
                self._emit_literal(ch)
            self.i += 1
        if self._pending_high is not None:
            self.out.append("\ufffd")
            self._pending_high = None
        self._flush_decoder()
        return "".join(self.out)

    def _open_group(self) -> None:
        self.stack.append(self.state)
        self.state = replace(self.state, starred=False, at_start=True)

    def _close_group(self) -> None:
        if not self.stack:
            return
        parent = self.stack.pop()
        if parent.encoding != self.state.encoding:
            if self.state.skip:
                self._decoder = None
                self._enc_name = ""
            else:
                self._flush_decoder()
        self.state = parent
        if self._enc_name != self.state.encoding:
            self._decoder = None
            self._enc_name = self.state.encoding

    def _touch_group_start(self, word: str | None) -> None:
        """Classify the group from its first control word, once.

        ``\\*`` marks the group ignorable. List-label destinations stay, so
        bullets are not discarded with the rest of ``{\\*...}``.
        """
        if not self.state.at_start:
            return
        skip = self.state.skip
        if word is not None and word in _TEXT_DESTINATIONS and not skip:
            self.state = replace(self.state, at_start=False)
            return
        if self.state.starred or (word is not None and word in _SKIP_DESTINATIONS):
            skip = True
        self.state = replace(self.state, at_start=False, skip=skip)

    def _control(self) -> None:
        self.i += 1
        if self.i >= self.n:
            return
        ch = self.s[self.i]
        if ch == "'":
            self._hex_escape()
            return
        if not _is_letter(ch):
            self.i += 1
            self._symbol(ch)
            return
        word, num, has_param = self._scan_control_word()
        # A single space ends the control word and is not document text.
        if self.i < self.n and self.s[self.i] == " ":
            self.i += 1
        if word == "bin":
            self._touch_group_start(word)
            count = num if has_param and num > 0 else 0
            end = self.i + count
            if end > self.n:
                end = self.n
            self.i = end
            return
        self._touch_group_start(word)
        self._dispatch_word(word, num, has_param)

    def _scan_control_word(self) -> tuple[str, int, bool]:
        start = self.i
        n = self.n
        s = self.s
        while self.i < n and _is_letter(s[self.i]):
            self.i += 1
        word = s[start : self.i].lower()
        if (
            self.i < n
            and s[self.i] == "-"
            and self.i + 1 < n
            and _is_digit(s[self.i + 1])
        ):
            self.i += 1
            return word, -self._read_int(), True
        if self.i < n and _is_digit(s[self.i]):
            return word, self._read_int(), True
        return word, 0, False

    def _read_int(self) -> int:
        val = 0
        digits = 0
        n = self.n
        s = self.s
        while self.i < n and _is_digit(s[self.i]):
            if digits < 9:
                val = val * 10 + (ord(s[self.i]) - 48)
            else:
                val = 1_000_000_000
            digits += 1
            self.i += 1
        return val

    def _dispatch_word(self, word: str, num: int, has_param: bool) -> None:
        if word == "uc" and has_param and num >= 0:
            self.state = replace(self.state, uc=num)
            return
        if word == "u" and has_param:
            if not self.state.skip:
                self._emit_codeunit(num)
            # Fallback bytes are consumed even inside a skipped group so a
            # short ``\uc`` cannot leave the reader mid-token.
            self._skip_fallback(self.state.uc)
            return
        if word == "ansicpg":
            if has_param and num > 0:
                self._set_encoding(_codepage_name(num))
            return
        if word in _CHARSET_WORDS:
            self._set_encoding(_CHARSET_WORDS[word])
            return
        if self.state.skip:
            return
        text = _WORD_TEXT.get(word)
        if text is not None:
            self.out.append(text)

    def _symbol(self, sym: str) -> None:
        if sym == "*" and self.state.at_start:
            self.state = replace(self.state, starred=True)
            return
        self._touch_group_start(None)
        if self.state.skip:
            return
        text = _SYMBOL_TEXT.get(sym)
        if text is not None:
            self.out.append(text)
        # ``\-`` is an optional hyphen (a break hint). Unknown symbols drop.

    def _hex_escape(self) -> None:
        # ``self.i`` points at the quote of ``\'hh``.
        self.i += 1
        n = self.n
        s = self.s
        if (
            self.i + 1 < n
            and _is_hex(s[self.i])
            and _is_hex(s[self.i + 1])
        ):
            value = int(s[self.i : self.i + 2], 16)
            self.i += 2
            self._touch_group_start(None)
            if not self.state.skip:
                self._emit_byte(value)
            return
        if self.i < n and _is_hex(s[self.i]):
            self.i += 1
        self._touch_group_start(None)

    def _skip_fallback(self, count: int) -> None:
        """Skip ``count`` ANSI fallback characters after ``\\u``.

        ``\\'hh`` and a one-character control symbol each count as one.
        Raw CR/LF are ignored, matching the rest of the document. A ``{``
        or ``}`` stops the skip so a truncated fallback cannot swallow the
        group structure. The next alphabetic control word is real markup.
        """
        s = self.s
        n = self.n
        while count > 0 and self.i < n:
            ch = s[self.i]
            if ch in "\r\n":
                self.i += 1
                continue
            if ch in "{}":
                break
            if ch == "\\":
                if self.i + 1 >= n:
                    self.i += 1
                    count -= 1
                    break
                nxt = s[self.i + 1]
                if nxt == "'":
                    self.i += 2
                    taken = 0
                    while taken < 2 and self.i < n and _is_hex(s[self.i]):
                        self.i += 1
                        taken += 1
                    count -= 1
                    continue
                if _is_letter(nxt):
                    break
                self.i += 2
                count -= 1
                continue
            self.i += 1
            count -= 1

    def _emit_codeunit(self, num: int) -> None:
        if num < 0:
            num += 65536
        if num < 0 or num > 0x10FFFF:
            self._pending_high = None
            self.out.append("\ufffd")
            return
        if 0xD800 <= num <= 0xDBFF:
            if self._pending_high is not None:
                self.out.append("\ufffd")
            self._pending_high = num
            return
        if 0xDC00 <= num <= 0xDFFF:
            high = self._pending_high
            self._pending_high = None
            if high is None:
                self.out.append("\ufffd")
                return
            cp = 0x10000 + ((high - 0xD800) << 10) + (num - 0xDC00)
            self.out.append(chr(cp))
            return
        if self._pending_high is not None:
            self._pending_high = None
            self.out.append("\ufffd")
        self.out.append(chr(num))

    def _emit_literal(self, ch: str) -> None:
        code = ord(ch)
        if code < 128:
            self.out.append(ch)
        elif code <= 255:
            self._emit_byte(code)
        else:
            self.out.append(ch)

    def _emit_byte(self, value: int) -> None:
        if self.state.skip:
            return
        if self._decoder is None or self._enc_name != self.state.encoding:
            self._enc_name = self.state.encoding
            self._decoder = codecs.getincrementaldecoder(self.state.encoding)(
                "replace"
            )
        text = self._decoder.decode(bytes((value & 0xFF,)), final=False)
        if text:
            self.out.append(text)

    def _set_encoding(self, name: str) -> None:
        try:
            canonical = codecs.lookup(name).name
        except LookupError:
            canonical = "cp1252"
        if canonical == self.state.encoding:
            return
        self._flush_decoder()
        self._decoder = codecs.getincrementaldecoder(canonical)("replace")
        self._enc_name = canonical
        self.state = replace(self.state, encoding=canonical)

    def _flush_decoder(self) -> None:
        decoder = self._decoder
        if decoder is None:
            return
        text = decoder.decode(b"", final=True)
        if text:
            self.out.append(text)
