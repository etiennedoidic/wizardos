"""Synthetic RTF fixtures for the stdlib importer. No personal notes."""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path

from core.importers import read_rtf, rtf_to_text, rtf_to_text_bytes
from core.importers.rtf import rtf_to_text as rtf_to_text_direct

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rtf"


class RtfToTextTests(unittest.TestCase):
    maxDiff = None

    def test_module_imports_are_stdlib_only(self) -> None:
        source = Path(rtf_to_text_direct.__code__.co_filename).read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {"__future__", "codecs", "dataclasses", "os", "pathlib"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], allowed)
            elif isinstance(node, ast.ImportFrom):
                module = (node.module or "").split(".")[0]
                self.assertIn(module, allowed)

    def test_empty_and_plain(self) -> None:
        self.assertEqual(rtf_to_text(""), "")
        self.assertEqual(rtf_to_text_bytes(b""), "")
        self.assertEqual(rtf_to_text("plain"), "plain")
        self.assertEqual(rtf_to_text(r"{\rtf1 Hello}"), "Hello")
        self.assertEqual(rtf_to_text("\ufeff{\\rtf1 Hi}"), "Hi")
        self.assertEqual(rtf_to_text_bytes(b"\xef\xbb\xbf{\\rtf1 Hi}"), "Hi")

    def test_type_errors(self) -> None:
        with self.assertRaises(TypeError):
            rtf_to_text(None)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            rtf_to_text(123)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            rtf_to_text_bytes("nope")  # type: ignore[arg-type]

    def test_metadata_destinations_do_not_leak(self) -> None:
        rtf = (
            r"{\rtf1"
            r"{\fonttbl{\f0\froman Times{\f1\fswiss Arial;}}{\f2 Courier New;}}"
            r"{\colortbl;\red255\green0\blue0;}"
            r"{\stylesheet{\s0 Normal;}{\s1 Heading 1;}}"
            r"{\info{\author Synthetic Author}{\title Synthetic Title}{\operator OpCo}}"
            r"{\title Synthetic Title}"
            r"{\generator SyntheticGen}"
            r"{\*\latentstyles Superstyle}"
            r"{\datastore datablob}"
            r"{\pict\pngblip 89504e470d0a}"
            r"{\object{\objdata 0102}objhidden}"
            r"{\leveltext\'01\u8226 ?;}"
            r"{\listtable{\listlevel{\leveltext BulletTemplate;}}}"
            r"{\annotation{\atnauthor Pat}Secret note}"
            r"Visible}"
        )
        self.assertEqual(rtf_to_text(rtf), "Visible")

    def test_nested_font_table_with_whitespace(self) -> None:
        rtf = "{\\rtf1\n{\\fonttbl\n{\\f0\\froman Times;}\n{\\f1 Arial;}\n}\nHi}"
        self.assertEqual(rtf_to_text(rtf), "Hi")
        spaced = r"{\rtf1{ \fonttbl{\f0 Arial;}}Hi}"
        self.assertEqual(rtf_to_text(spaced), "Hi")

    def test_starred_group_and_field_result(self) -> None:
        self.assertEqual(
            rtf_to_text(r"{\rtf1 Keep{\*\cs15\additive Hidden}End}"),
            "KeepEnd",
        )
        self.assertEqual(
            rtf_to_text("{\\rtf1{\\*\\generator\nMsftedit 5.41;}Hi}"),
            "Hi",
        )
        field = (
            r'{\rtf1{\field{\*\fldinst HYPERLINK "https://example.test"}'
            r"{\fldrslt click here}}}"
        )
        text = rtf_to_text(field)
        self.assertEqual(text, "click here")
        self.assertNotIn("HYPERLINK", text)
        self.assertNotIn("example.test", text)
        unstarred = r"{\rtf1{\field{\fldinst DATE}{\fldrslt January}}}"
        self.assertEqual(rtf_to_text(unstarred), "January")

    def test_formatting_groups_keep_text(self) -> None:
        self.assertEqual(
            rtf_to_text(r"{\rtf1 {\b bold {\i both} still}}"),
            "bold both still",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1\fi-360\li720 Indented}"), "Indented")
        self.assertEqual(rtf_to_text(r"{\rtf1 A\pard B}"), "AB")
        self.assertEqual(rtf_to_text(r"{\rtf1 \\par}"), "\\par")

    def test_unicode_fallback_and_default_uc(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\u65?}"), "A")
        self.assertEqual(rtf_to_text(r"{\rtf1\u65?B}"), "AB")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65?}"), "A")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65 ?}"), "A")
        # The first space delimits the control word; the second is the fallback.
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65  ?}"), "A?")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u8212\'97}"), "\u2014")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc0\u65B}"), "AB")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc2\u65XYB}"), "AB")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65\'42C}"), "AC")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc2\u65\'42\'43D}"), "AD")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65\\B}"), "AB")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u65\{B}"), "AB")
        self.assertEqual(rtf_to_text("{\\rtf1\\uc1\\u65\n?}"), "A")

    def test_negative_unicode_and_surrogate_pair(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1\u-3913?}"), "\uf0b7")
        self.assertNotIn("?", rtf_to_text(r"{\rtf1\uc1\u-3913?}"))
        self.assertEqual(
            rtf_to_text(r"{\rtf1\uc1\u-10179?\u-8704?}"),
            "\U0001F600",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1\u999999999}"), "\ufffd")

    def test_uc_is_group_scoped(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\uc0{\uc2\u65xy}Z}"), "AZ")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc2{\uc0\u66?}Z}"), "B?Z")
        self.assertEqual(rtf_to_text(r"{\rtf1\uc1{\uc0\u67?}X}"), "C?X")

    def test_hex_code_pages(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\'93}"), "\u201c")
        self.assertEqual(rtf_to_text(r"{\rtf1\'C0\'c0}"), "\u00c0\u00c0")
        self.assertEqual(rtf_to_text(r"{\rtf1\ansicpg1252\'80}"), "\u20ac")
        self.assertEqual(rtf_to_text(r"{\rtf1\ansicpg1251\'c0}"), "\u0410")
        self.assertEqual(
            rtf_to_text(r"{\rtf1\ansicpg1252\'c0{\ansicpg1251\'c0}\'c0}"),
            "\u00c0\u0410\u00c0",
        )
        # A code page inside a skipped info group must not stick.
        self.assertEqual(
            rtf_to_text(r"{\rtf1\ansicpg1252{\info\ansicpg1251}\'c0}"),
            "\u00c0",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1\ansicpg65001\'d0\'9f\'d0\'90}"), "ПА")
        self.assertEqual(
            rtf_to_text(r"{\rtf1\ansicpg65001\'d0\'9f{\ansicpg1252\'41}\'d0\'90}"),
            "ПAА",
        )
        self.assertEqual(
            rtf_to_text(r"{\rtf1\ansicpg65001\'d0{\ansicpg1252\'41}"),
            "\ufffdA",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1\mac\'a5}"), "\u2022")
        self.assertEqual(rtf_to_text(r"{\rtf1\ansicpg10000\'d2}"), "\u201c")
        self.assertEqual(rtf_to_text(r"{\rtf1\pc\'80}"), "\u00c7")
        self.assertEqual(rtf_to_text(r"{\rtf1\ansicpg99999\'41}"), "A")
        self.assertEqual(rtf_to_text("{\\rtf1 caf\u00e9 \u2014}"), "café —")

    def test_raw_high_bytes(self) -> None:
        data = b"{\\rtf1" + bytes([0x93])
        self.assertEqual(rtf_to_text_bytes(data), "\u201c")
        as_latin1 = data.decode("latin-1")
        self.assertEqual(rtf_to_text(as_latin1), "\u201c")
        utf8 = b"{\\rtf1\\ansicpg65001 " + "ПА".encode("utf-8") + b"}"
        self.assertEqual(rtf_to_text_bytes(utf8), "ПА")

    def test_bullets_tabs_and_list_labels(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\bullet\tab Item}"), "•\tItem")
        self.assertEqual(
            rtf_to_text(r"{\rtf1{\listtext\u8226\'b7\tab}First}"),
            "•\tFirst",
        )
        self.assertEqual(
            rtf_to_text(r"{\rtf1{\pntext\'B7\tab}Second}"),
            "·\tSecond",
        )
        # Starred list labels are still real bullets, unlike other \* groups.
        self.assertEqual(
            rtf_to_text(r"{\rtf1{\*\listtext\u8226 ?}Star}"),
            "•Star",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1{\leveltext\u8226 ?;}Body}"), "Body")
        self.assertEqual(
            rtf_to_text(r"{\rtf1 A\cell B\cell\row C\cell}"),
            "A\tB\t\nC\t",
        )

    def test_breaks_and_ignored_source_newlines(self) -> None:
        self.assertEqual(
            rtf_to_text(r"{\rtf1 a\par b\line c\sect d\page e}"),
            "a\nb\nc\nd\ne",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1 a\column b}"), "a\nb")
        self.assertEqual(
            rtf_to_text("{\\rtf1 Hello\r\nworld\\par\r\nNext}"),
            "Helloworld\nNext",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1 A\PAR B\Bullet}"), "A\nB•")

    def test_escapes_and_symbols(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1 \{\}}"), "{}")
        self.assertEqual(rtf_to_text(r"{\rtf1 \\}"), "\\")
        self.assertEqual(rtf_to_text(r"{\rtf1 pre\{mid\\post\}end}"), "pre{mid\\post}end")
        self.assertEqual(rtf_to_text(r"{\rtf1 a\emdash b\endash c}"), "a—b–c")
        self.assertEqual(
            rtf_to_text(r"{\rtf1\lquote\rquote\ldblquote\rdblquote}"),
            "‘’“”",
        )
        self.assertEqual(rtf_to_text(r"{\rtf1 {\lquote}Hi{\rquote}}"), "‘Hi’")
        self.assertEqual(rtf_to_text(r"{\rtf1 a\~b}"), "a\u00a0b")
        self.assertEqual(rtf_to_text(r"{\rtf1 in\-word}"), "inword")
        self.assertEqual(rtf_to_text(r"{\rtf1 non\_break}"), "non\u2011break")
        self.assertEqual(
            rtf_to_text(r"{\rtf1\emspace\enspace\qmspace\ltrmark\rtlmark\zwj\zwnj}"),
            "\u2003\u2002\u2005\u200e\u200f\u200d\u200c",
        )

    def test_bin_does_not_desync_groups(self) -> None:
        self.assertEqual(rtf_to_text(r"{\rtf1\bin3 abcdef}"), "def")
        self.assertEqual(rtf_to_text(r"{\rtf1\bin0Hi}"), "Hi")
        self.assertEqual(rtf_to_text(r"{\rtf1\bin-3Hi}"), "Hi")
        rtf = "{\\rtf1 before\\bin4 " + "{}" + "\\" + "}" + "after}"
        self.assertEqual(rtf_to_text(rtf), "beforeafter")
        payload = bytes([0x7B, 0x7D, 0x7D, 0x5C, 0x7B, 0x00, 0x7D, 0x7B])
        pict = b"{\\rtf1{\\pict\\bin8 " + payload + b"}Visible}"
        self.assertEqual(rtf_to_text_bytes(pict), "Visible")
        self.assertEqual(rtf_to_text(r"{\bin4XXXXHi}"), "Hi")
        blob = "89" * 4000
        self.assertEqual(rtf_to_text("{\\rtf1{\\pict " + blob + "}Done}"), "Done")
        # Huge \bin must clamp to the remaining document instead of hanging.
        self.assertEqual(rtf_to_text(r"{\rtf1\bin9999999999trailing}"), "")

    def test_deep_and_unbalanced_groups(self) -> None:
        inner = "Z"
        for _ in range(200):
            inner = "{" + inner + "}"
        self.assertEqual(rtf_to_text("{\\rtf1" + inner + "}"), "Z")
        self.assertEqual(rtf_to_text("{\\rtf1" + ("{" * 200) + "Z"), "Z")
        self.assertEqual(rtf_to_text(r"{\rtf1 Hi}}there"), "Hithere")
        self.assertEqual(rtf_to_text("}}}}{\\rtf1 Hi}"), "Hi")
        self.assertEqual(rtf_to_text(r"{\rtf1 {\b Hi"), "Hi")
        self.assertEqual(rtf_to_text("{ hello}"), "hello")
        self.assertEqual(rtf_to_text("{\\rtf1 a\x00b}"), "ab")

    def test_malformed_input_does_not_raise(self) -> None:
        samples = [
            "",
            "\\",
            "{",
            "}",
            "{{{",
            "}}}",
            r"{\rtf1 \u}",
            r"{\rtf1 \u-}",
            r"{\rtf1 \u Hello}",
            r"{\rtf1 \u999999999999999999}",
            r"{\rtf1 \'}",
            r"{\rtf1 \'z}",
            r"{\rtf1 \'zz}",
            r"{\rtf1 \'a}",
            r"{\rtf1 \bin}",
            r"{\rtf1 \bin-5 hello}",
            r"{\rtf1 \bin999999 hello}",
            r"{\rtf1 \ansicpg}",
            r"{\rtf1 \ansicpg999999 \'41}",
            r"{\rtf1 \uc-4 Hello}",
            "not rtf at all",
            r"{\rtf1 \u65",
            r"{\rtf1 {\fonttbl{\f0 Arial;}",
            "\x00\x01\x02hello",
            r"{\rtf1 \*\bad dest} visible",
            r"{\rtf1\'ggDone}",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                text = rtf_to_text(sample)
                self.assertIsInstance(text, str)

    def test_read_rtf_fixture_and_bytes_file(self) -> None:
        note = FIXTURES / "note.rtf"
        expected = (
            "Hello \u2018world\u2019.\n"
            "\u2022\tMilk\n"
            "See {} and C:\\temp and a\u00a0b.\n"
        )
        text = read_rtf(note)
        self.assertEqual(text, expected)
        self.assertEqual(rtf_to_text(note.read_text(encoding="ascii")), expected)
        self.assertEqual(rtf_to_text_bytes(note.read_bytes()), expected)
        for leaked in (
            "Calibri",
            "Synthetic Author",
            "Synthetic Title",
            "Synthetic Generator",
            "Normal",
            "red0",
            "fonttbl",
            "fcharset",
        ):
            self.assertNotIn(leaked, text)

        truncated = read_rtf(FIXTURES / "truncated.rtf")
        self.assertIsInstance(truncated, str)
        self.assertIn("truncated", truncated)
        self.assertNotIn("froman", truncated)

        raw = b"{\\rtf1\\ansicpg1252 " + bytes([0x93]) + b"Q}"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "quote.rtf"
            path.write_bytes(raw)
            self.assertEqual(read_rtf(path), "\u201cQ")
            self.assertEqual(read_rtf(str(path)), "\u201cQ")

        missing = FIXTURES / "does-not-exist.rtf"
        with self.assertRaises(FileNotFoundError):
            read_rtf(missing)


if __name__ == "__main__":
    unittest.main()
