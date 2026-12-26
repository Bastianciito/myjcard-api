import re
import tracemalloc
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from time import thread_time

import pytest
from app.domain import templates
from app.domain.card_html import (
    CardAudio,
    ClozeField,
    Fragment,
    HintAudio,
    write_cloze_field,
    write_html,
)
from app.domain.card_limits import MAX_FIELDS, MAX_SIDE_CHARS, MAX_SOURCE_CHARS, CardLimitError
from app.domain.card_text import plain_text
from app.domain.markup import Token, clean_source, parse_markup
from app.domain.templates import (
    CardTemplate,
    NoteCards,
    NoteFields,
    Operation,
    RenderedCard,
    TemplateError,
    TemplateErrorCode,
    is_valid_field_name,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.support.safe_html import unsafe_markup
from tests.support.xss_corpus import XSS_PAYLOADS

IMAGE = "0193f6d0-7c1a-7e52-9b1f-3d2c4b5a6978"
AUDIO = "0193f6d1-7c1a-7e52-9b1f-3d2c4b5a6978"
OTHER_AUDIO = "0193f6d2-7c1a-7e52-9b1f-3d2c4b5a6978"
IMAGE_MARK = f"![gato](media:{IMAGE})"
AUDIO_MARK = f"[audio](media:{AUDIO})"
IMAGE_TAG = f'<img src="/api/v1/media/{IMAGE}" alt="gato">'
HIDDEN = '<span class="cloze">[...]</span>'
EVERY_TAG = (
    "{{F}}{{text:F}}{{hint:F}}{{cloze:F}}{{#F}}{{F}}{{/F}}{{^F}}{{F}}{{/F}}"
    '<img alt="{{F}}" src="{{F}}">**{{F}}** {漢|{{F}}} ![{{F}}](media:{{F}})\n- {{F}}'
)
MARKS = [
    *(
        "\\",
        "\\\\",
        "**",
        "*",
        "***",
        "\n",
        "- ",
        "\n- ",
        "{漢|か}",
        "{",
        "|",
        "}",
        "}}",
        "{{c1::",
        "{{c2::",
    ),
    *("::", IMAGE_MARK, AUDIO_MARK, "![", "](media:", ")", "\r", "\0", "\ud800", " ", "a", "b"),
    *("<", ">", '"', "'", "&", "&lt;", "<script>", "onerror="),
]
FIELD_VALUES = st.lists(
    st.one_of(st.sampled_from(MARKS), st.sampled_from(XSS_PAYLOADS), st.text(max_size=6)),
    max_size=25,
).map("".join)
TEMPLATE_PIECES = st.lists(
    st.sampled_from(
        [
            *("{{F}}", "{{text:F}}", "{{hint:F}}", "{{cloze:F}}", "{{G}}", "{{hint:G}}"),
            *(mark for mark in MARKS if "{{" not in mark and mark != "{"),
        ]
    ),
    max_size=20,
).map("".join)


def render_card(
    template: CardTemplate, fields: dict[str, str], cloze_number: int | None = None
) -> RenderedCard:
    return NoteCards(template, NoteFields(fields)).render(cloze_number)


def cloze_card_numbers(template: CardTemplate, fields: dict[str, str]) -> tuple[int, ...]:
    return NoteCards(template, NoteFields(fields)).cloze_numbers()


def cloze_tokens(source: str) -> list[Token]:
    return parse_markup(source, clozes=True)


def front(source: str, fields: dict[str, str]) -> str:
    return render_card(CardTemplate.parse(source, ""), fields).front


def back(front_source: str, source: str, fields: dict[str, str]) -> str:
    return render_card(CardTemplate.parse(front_source, source), fields).back


def parse_error(source: str) -> TemplateError:
    with pytest.raises(TemplateError) as error:
        CardTemplate.parse(source, "")
    return error.value


def format_field(value: str) -> str:
    return front("{{A}}", {"A": value})


def cloze(value: str, number: int = 1) -> RenderedCard:
    template = CardTemplate.parse("{{cloze:T}}", "{{cloze:T}}")
    return render_card(template, {"T": value}, number)


def test_ac1_field() -> None:
    assert front("[{{A}}]-{{ B C }}", {"A": "x", "B C": "y"}) == "[x]-y"


def test_ac1_front_side() -> None:
    fields = {"A": "x", "B": "y"}

    assert back("**{{A}}**", "{{FrontSide}}\n{{B}}", fields) == "<strong>x</strong><br>y"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("x", "[lleno]"), ("", "[vacio]"), (" \n\N{ZERO WIDTH SPACE}", "[vacio]")],
)
def test_ac1_sections(value: str, expected: str) -> None:
    assert front("{{#A}}[lleno]{{/A}}{{^A}}[vacio]{{/A}}", {"A": value}) == expected


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [("x", "y", "1xy3"), ("x", "", "1x23"), ("", "y", ""), ("", "", "")],
)
def test_ac1_nested_sections(a: str, b: str, expected: str) -> None:
    source = "{{#A}}1{{A}}{{#B}}{{B}}{{/B}}{{^B}}2{{/B}}3{{/A}}"

    assert front(source, {"A": a, "B": b}) == expected


def test_ac1_section_with_media_is_filled() -> None:
    assert front("{{#A}}si{{/A}}", {"A": IMAGE_MARK}) == "si"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**a**", "<strong>a</strong>"),
        ("*a*", "<em>a</em>"),
        ("***a***", "<strong><em>a</em></strong>"),
        ("*a **b** c*", "<em>a <strong>b</strong> c</em>"),
        ("**a *b* c**", "<strong>a <em>b</em> c</strong>"),
        ("猫**は**猫", "猫<strong>は</strong>猫"),
        ("2*3*4", "2<em>3</em>4"),
        ("2 * 3 * 4", "2 * 3 * 4"),
        ("**a", "**a"),
        ("a**", "a**"),
        ("**a*", "**a*"),
        ("** a **", "** a **"),
        ("****", "****"),
        ("****a****", "****a****"),
        ("*a\nb*", "*a<br>b*"),
        ("*a *b* c*", "*a <em>b</em> c*"),
        ("**a *b** c*", "<strong>a *b</strong> c*"),
        ("***a**", "<strong>*a</strong>"),
    ],
)
def test_ac1_bold_and_italic(source: str, expected: str) -> None:
    assert format_field(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("- a", "<ul><li>a</li></ul>"),
        ("x\n- a\n- **b**\ny", "x<ul><li>a</li><li><strong>b</strong></li></ul>y"),
        ("- a\n\n- b", "<ul><li>a</li></ul><br><ul><li>b</li></ul>"),
        ("\n- a", "<br><ul><li>a</li></ul>"),
        ("x\n\n- a\n", "x<br><br><ul><li>a</li></ul>"),
        ("a - b", "a - b"),
        ("-a", "-a"),
        (" - a", " - a"),
        ("- ", "- "),
        ("-  \na", "-  <br>a"),
        ("a\nb\r\nc\rd\n\ne", "a<br>b<br>c<br>d<br><br>e"),
    ],
)
def test_ac1_lists_and_line_breaks(source: str, expected: str) -> None:
    assert format_field(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("{漢字|かんじ}を", "<ruby>漢字<rt>かんじ</rt></ruby>を"),
        ('{<b>|"&}', "<ruby>&lt;b&gt;<rt>&quot;&amp;</rt></ruby>"),
        *((text, text) for text in ("{漢字|}", "{ |か}", "{漢字}", "{漢字|か", "{a|b|c}", "a|b")),
        ("{a\n|b}", "{a<br>|b}"),
    ],
)
def test_ac1_reading_over_kanji(source: str, expected: str) -> None:
    assert format_field(source) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (IMAGE_MARK, IMAGE_TAG),
        (f"![](media:{IMAGE.upper()})", IMAGE_TAG.replace("gato", "")),
        (
            f"![\" onerror='x' <b>&*a*](media:{IMAGE})",
            IMAGE_TAG.replace("gato", "&quot; onerror=&#x27;x&#x27; &lt;b&gt;&amp;*a*"),
        ),
    ],
)
def test_ac3_image(source: str, expected: str) -> None:
    assert format_field(source) == expected


@pytest.mark.parametrize("mark", ["![a]", "[audio]"])
@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/x",
        "//evil.example/x",
        "/api/v1/auth/logout",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "media:",
        "media:1",
        "media:../../auth/logout",
        f"media:{IMAGE}/../x",
        f"media:{IMAGE}?x",
        f"media:{IMAGE}\n",
        f" media:{IMAGE}",
        f"MEDIA:{IMAGE}",
        f"media:{IMAGE.replace('0', '\N{FULLWIDTH DIGIT ZERO}')}",
        IMAGE,
    ],
)
def test_ac3_any_other_target_is_shown_as_text(mark: str, target: str) -> None:
    source = f"{mark}({target})"
    card = render_card(CardTemplate.parse("{{A}}", ""), {"A": source})

    assert card.front == source.replace("\n", "<br>")
    assert card.audio_front == ()


@pytest.mark.parametrize(
    ("source", "number", "hidden", "revealed"),
    [
        ("a {{c1::b}} c", 1, f"a {HIDDEN} c", 'a <span class="cloze">b</span> c'),
        ("{{c1::a}} {{c2::b}}", 2, f"a {HIDDEN}", 'a <span class="cloze">b</span>'),
        ("{{c1::a {{c2::b}} c}}", 1, HIDDEN, '<span class="cloze">a b c</span>'),
        ("{{c1::a {{c2::b}} c}}", 2, f"a {HIDDEN} c", 'a <span class="cloze">b</span> c'),
        (
            "{{c1::Madrid::ciudad}}",
            1,
            '<span class="cloze">[ciudad]</span>',
            '<span class="cloze">Madrid</span>',
        ),
        ("{{c1::Madrid::ciudad}} {{c2::b}}", 2, f"Madrid {HIDDEN}", None),
        (
            "{{c1::std::vector::<b> *x*\ny}}",
            1,
            '<span class="cloze">[&lt;b&gt; *x* y]</span>',
            '<span class="cloze">std::vector</span>',
        ),
        ("{{c1::a::}}", 1, HIDDEN, '<span class="cloze">a::</span>'),
        ("{{c1::a::b {{c2::c}}}}", 1, HIDDEN, '<span class="cloze">a::b c</span>'),
        (r"{{c1::\frac{a}{b}}}", 1, HIDDEN, r'<span class="cloze">\frac{a}{b}</span>'),
        (
            r"{{c1::a {{c2::\frac{1}{x^{2}}}} b}}",
            2,
            f"a {HIDDEN} b",
            r'a <span class="cloze">\frac{1}{x^{2}}</span> b',
        ),
        ("{{c1::a::x^{2}}}", 1, '<span class="cloze">[x^{2}]</span>', None),
        ("{{c1::a { b}} c", 1, f"{HIDDEN} c", '<span class="cloze">a { b</span> c'),
        ("{{c1::a {b} c}}}", 1, f"{HIDDEN}}}", None),
        ("{{c1::{漢|か}}}", 1, HIDDEN, '<span class="cloze"><ruby>漢<rt>か</rt></ruby></span>'),
        ("{{c1::a}} {{c2::b", 1, f"{HIDDEN} {{{{c2::b", None),
        ("{{c1::a}} {{c2::- b", 1, f"{HIDDEN} {{{{c2::- b", None),
        ("{{c1::a}}\n{{c2::- b", 1, f"{HIDDEN}<br>{{{{c2::- b", None),
        ("{{c1::a}} b}}", 1, f"{HIDDEN} b}}}}", None),
        ("{{c1::a}} x::y {{c2::}}", 1, f"{HIDDEN} x::y {{{{c2::}}}}", None),
        ("**{{c1::a}}**", 1, f"<strong>{HIDDEN}</strong>", None),
        ("**a {{c1::b** c}}", 1, f"**a {HIDDEN}", '**a <span class="cloze">b** c</span>'),
        (
            "{{c1::*a::b* c}}",
            1,
            '<span class="cloze">[b* c]</span>',
            '<span class="cloze">*a</span>',
        ),
        ("{{c1::\n- a}}", 1, HIDDEN, '<span class="cloze"><br><ul><li>a</li></ul></span>'),
        (f"{{{{c1::a{{{{c1::{AUDIO_MARK}}}}}}}}} b", 1, f"{HIDDEN} b", None),
        (f"{{{{c1::{AUDIO_MARK}}}}}{{{{c1::{AUDIO_MARK}}}}}", 1, HIDDEN * 2, None),
        (
            "- {{c1::a\n- b}}\n- c",
            1,
            f"<ul><li>{HIDDEN}</li><li>c</li></ul>",
            '<ul><li><span class="cloze">a<ul><li>b</li></ul></span></li><li>c</li></ul>',
        ),
        (
            "{{c1::- a\n- b}}",
            1,
            HIDDEN,
            '<span class="cloze"><ul><li>a</li><li>b</li></ul></span>',
        ),
        ("{{c1::a}}", 2, "", ""),
    ],
)
def test_ac1_cloze(source: str, number: int, hidden: str, revealed: str | None) -> None:
    card = cloze(source, number)

    assert card.front == hidden
    assert revealed is None or card.back == revealed


@pytest.mark.parametrize(
    ("source", "numbers"),
    [
        ("", set()),
        ("sin huecos", set()),
        ("{{c1::a}}", {1}),
        ("{{c3::a}} {{c1::b}} {{c3::c}}", {1, 3}),
        ("{{c1::a {{c2::b}}}}", {1, 2}),
        ("{{c999::a}}", {999}),
        ("{{c0::a}} {{c01::a}} {{c1000::a}} {{c::a}} {{C1::a}} {{c1:a}}", set()),
        ("{{c\N{ARABIC-INDIC DIGIT ONE}::a}}", set()),
        ("{{c1::}} {{c2:: }} {{c3::\n}}", set()),
        ("{{c1::sin cerrar", set()),
        ("{{c2::a {{c1::b}}", {1}),
        ("a}} {{c1::b}}", {1}),
        ("{{c1::{{c2::}} a}}", {1}),
        (f"{{{{c{'9' * 5000}::a}}}}", set()),
    ],
)
def test_ac1_cloze_numbers(source: str, numbers: set[int]) -> None:
    template = CardTemplate.parse("{{cloze:T}}", "")

    assert cloze_card_numbers(template, {"T": source}) == tuple(sorted(numbers))


@given(FIELD_VALUES)
@settings(deadline=None)
def test_ac1_the_front_never_holds_the_hidden_text(value: str) -> None:
    assert "secreto" not in cloze("{{c1::secreto}}" + value).front
    assert "secreto" not in cloze("{{c1::secreto {{c2::x}} **secreto**}}" + value).front


def test_ac1_cloze_without_a_number_is_empty() -> None:
    assert front("{{cloze:T}}", {"T": "{{c1::a}}"}) == ""


@pytest.mark.parametrize("character", list("*{}[!-:\\"))
def test_ac1_backslash_shows_a_mark_character(character: str) -> None:
    source = f"a\\{character}b"

    assert format_field(source) == f"a{character}b"
    assert front(source, {}) == f"a{character}b"
    assert front("{{text:A}}", {"A": source}) == f"a{character}b"
    assert front("{{cloze:A}}", {"A": "{{c1::x}}" + source}) == ""
    assert cloze("{{c1::" + source + "}}").back == f'<span class="cloze">a{character}b</span>'


@pytest.mark.parametrize(
    "source", [r"\frac", r"\a", r"\]", r"\)", r"\|", r"\=", "\\", "a\\\nb", r"\ *"]
)
def test_ac1_any_other_backslash_stays(source: str) -> None:
    assert format_field(source) == source.replace("\n", "<br>")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (r"2\*3\*4", "2*3*4"),
        (r"\*a*", "*a*"),
        (r"*a\*", "*a*"),
        (r"*a\*b*", "<em>a*b</em>"),
        (r"\**a*", "*<em>a</em>"),
        (r"**\***", "<strong>*</strong>"),
        (r"\\*a*", r"\<em>a</em>"),
        (r"\\\*a*", r"\*a*"),
        (r"\- a", "- a"),
        ("x\n\\- a\n- b", "x<br>- a<ul><li>b</li></ul>"),
        (r"\{x|y}", "{x|y}"),
        (r"{x|y\}", "{x|y}"),
        (r"{\{x\}|\}}", "<ruby>{x}<rt>}</rt></ruby>"),
        (r"{x\|y}", r"<ruby>x\<rt>y</rt></ruby>"),
        (rf"\![a](media:{IMAGE})", f"![a](media:{IMAGE})"),
        (rf"!\[a](media:{IMAGE})", f"![a](media:{IMAGE})"),
        (rf"![a](media\:{IMAGE})", f"![a](media:{IMAGE})"),
        (rf"\[audio](media:{AUDIO})", f"[audio](media:{AUDIO})"),
        (rf"![\[a\*\\ \x](media:{IMAGE})", IMAGE_TAG.replace("gato", r"[a*\ \x")),
        (rf"![a\](media:{IMAGE})", IMAGE_TAG.replace("gato", "a\\")),
    ],
)
def test_ac1_an_escaped_character_is_never_a_mark(source: str, expected: str) -> None:
    assert format_field(source) == expected


@pytest.mark.parametrize(
    ("source", "hidden", "revealed"),
    [
        (r"{{c1::std\::vector}}", "[...]", "std::vector"),
        (r"{{c1::std:\:vector}}", "[...]", "std::vector"),
        (r"{{c1::std\::vector::tipo\::\*x\*}}", "[tipo::*x*]", "std::vector"),
        (r"{{c1::a\}}}", "[...]", "a}"),
        (r"{{c1::\{}}", "[...]", "{"),
        (r"{{c1::a\}\}b}}", "[...]", "a}}b"),
        (r"{{c1::\frac{a}{b}}}", "[...]", r"\frac{a}{b}"),
        (r"{{c1::\- a}}", "[...]", "- a"),
    ],
)
def test_ac1_escapes_inside_a_cloze(source: str, hidden: str, revealed: str) -> None:
    card = cloze(source)

    assert card.front == f'<span class="cloze">{hidden}</span>'
    assert card.back == f'<span class="cloze">{revealed}</span>'


@pytest.mark.parametrize(
    "source", [r"\{{c1::a}}", r"{\{c1::a}}", r"{{c1\::a}}", r"{{c1:\:a}}", r"{{c1::a\}}"]
)
def test_ac1_an_escaped_cloze_makes_no_card(source: str) -> None:
    template = CardTemplate.parse("{{cloze:T}}", "{{text:T}}")

    assert cloze_card_numbers(template, {"T": source}) == ()
    assert render_card(template, {"T": source}).back == source.replace("\\", "", 1)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (r"\{{A}}", "{{A}}"),
        (r"{\{A}}", "{{A}}"),
        (r"\\{{A}}", r"\x"),
        (r"\\\{{A}}", r"\{{A}}"),
        (r"\{{{A}}\}", "{x}"),
        (r"\{{#A}}a", "{{#A}}a"),
        (r"\{{c1::a}}", "{{c1::a}}"),
        (r"\*{{A}}*", "*x*"),
        ("\\x{{A}}\\", "\\xx\\"),
    ],
)
def test_ac1_escapes_in_a_template(source: str, expected: str) -> None:
    assert front(source, {"A": "x"}) == expected


def test_ac1_a_backslash_inside_a_tag_is_part_of_the_name() -> None:
    assert front(r"{{a\*b}}{{text:a\*b}}", {r"a\*b": "x"}) == "xx"
    assert front(r"{{a\}}b", {"a\\": "x"}) == "xb"


def test_ac1_a_backslash_never_reaches_beyond_its_field() -> None:
    assert front("{{A}}*b*", {"A": "\\"}) == "\\<em>b</em>"
    assert front("{{A}}{{B}}", {"A": "\\", "B": "*b*"}) == "\\<em>b</em>"


def test_ac1_cloze_marks_outside_the_cloze_filter_show_as_text() -> None:
    assert format_field("{{c1::a::b}}") == "{{c1::a::b}}"


def test_ac1_text_shows_no_format() -> None:
    assert front("{{text:A}}", {"A": "**a**\n- <i>b</i>"}) == "a &lt;i&gt;b&lt;/i&gt;"


def test_ac1_hint() -> None:
    opening = '<details class="hint" data-hint="1"><summary>A</summary>'

    assert front("{{hint:A}}", {"A": "**x**"}) == f"{opening}<strong>x</strong></details>"
    assert front("{{hint:A}}", {"A": " "}) == ""


def test_ac1_hint_label_is_escaped() -> None:
    html = front("{{hint:a<b>}}", {"a<b>": "x"})

    assert "<summary>a&lt;b&gt;</summary>" in html


def test_ac1_hint_audio_is_told_apart() -> None:
    template = CardTemplate.parse("{{A}}{{hint:A}}{{hint:B}}", "{{FrontSide}}{{hint:B}}{{A}}")
    fields = {"A": AUDIO_MARK, "B": f"[audio](media:{OTHER_AUDIO})"}
    card = render_card(template, fields)

    assert card.audio_front == (
        CardAudio(AUDIO),
        CardAudio(AUDIO, hint=1),
        CardAudio(OTHER_AUDIO, hint=2),
    )
    assert card.audio_back == (CardAudio(OTHER_AUDIO, hint=3), CardAudio(AUDIO))
    assert re.findall(r'data-hint="(\d+)"', card.back) == ["1", "2", "3"]


def test_ac1_template_text_has_the_same_format() -> None:
    source = f"**{{{{A}}}}**\n- {{{{A}}}}\n{{漢|か}} <b>{IMAGE_MARK}"

    assert front(source, {"A": "x"}) == (
        f"<strong>x</strong><ul><li>x</li></ul><ruby>漢<rt>か</rt></ruby> &lt;b&gt;{IMAGE_TAG}"
    )


@pytest.mark.parametrize(
    ("source", "a", "b", "expected"),
    [
        ("{{A}}{{B}}", "**a", "b**", "**ab**"),
        ("{{A}}b**", "**a", "", "**ab**"),
        ("**{{A}}", "a**", "", "**a**"),
        ("{{A}}|か}", "{漢", "", "{漢|か}"),
        ("{漢|{{A}}}", "か", "", "{漢|か}"),
        ("![{{A}}](media:{{B}})", "a", IMAGE, f"![a](media:{IMAGE})"),
        ("{{A}}{{B}}", "![a]", f"(media:{IMAGE})", f"![a](media:{IMAGE})"),
        ("{{A}}{{B}}", "- ", "a", "- a"),
        ("{{cloze:A}}{{cloze:B}}", "{{c1::a", "b}}", ""),
    ],
)
def test_ac1_a_mark_never_spans_from_a_field(source: str, a: str, b: str, expected: str) -> None:
    assert front(source, {"A": a, "B": b}) == expected


def test_ac1_field_values_are_never_read_as_templates() -> None:
    values = {"A": "{{B}}{{#B}}{{FrontSide}}{{cloze:B}}", "B": "secreto"}

    assert front("{{A}}{{text:A}}", values) == values["A"] + "{{B}}{{#B}}{{FrontSide}}{{cloze:B}}"
    assert back("{{A}}", "{{FrontSide}}", values) == values["A"]


@pytest.mark.parametrize(
    ("source", "code", "position"),
    [
        ("ab{{A", TemplateErrorCode.UNCLOSED_TAG, 2),
        ("{{}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{ }}", TemplateErrorCode.INVALID_TAG, 0),
        ("a{{{A}}}", TemplateErrorCode.INVALID_TAG, 1),
        ("{{!A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{>A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{&A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{=<% %>=}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{type:A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{Text:A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{text:}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{text:cloze:A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{text:FrontSide}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{#}}{{/}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{#text:A}}{{/text:A}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{#FrontSide}}{{/FrontSide}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{c1::a}}", TemplateErrorCode.INVALID_TAG, 0),
        ("{{#A}}", TemplateErrorCode.UNBALANCED_SECTION, 0),
        ("{{/A}}", TemplateErrorCode.UNBALANCED_SECTION, 0),
        ("{{#A}}{{/B}}", TemplateErrorCode.UNBALANCED_SECTION, 6),
        ("{{#A}}{{^B}}{{/A}}{{/B}}", TemplateErrorCode.UNBALANCED_SECTION, 12),
        ("a{{FrontSide}}", TemplateErrorCode.FRONT_SIDE_ON_FRONT, 1),
    ],
)
def test_ac1_anything_outside_the_syntax_is_refused(
    source: str, code: TemplateErrorCode, position: int
) -> None:
    error = parse_error(source)

    assert (error.code, error.position) == (code, position)


def test_ac1_errors_do_not_repeat_the_template() -> None:
    assert str(parse_error("{{secreto:A}}")) == "template_invalid_tag at position 0"


@pytest.mark.parametrize(
    "source", ["{{B}}", "{{text:B}}", "{{hint:B}}", "{{cloze:B}}", "{{#B}}{{/B}}", "{{a}}"]
)
def test_ac1_unknown_fields_are_refused_even_when_hidden(source: str) -> None:
    with pytest.raises(TemplateError) as error:
        front("{{#A}}" + source + "{{/A}}", {"A": ""})

    assert (error.value.code, error.value.position) == (TemplateErrorCode.UNKNOWN_FIELD, 6)


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        *(("Anverso", True), ("Significado 2", True), ("意味", True), ("a", True)),
        *(("", False), (" a", False), ("a ", False), ("a:b", False), ("a}b", False)),
        *(("#a", False), ("/a", False), ("^a", False), ("!a", False), ("FrontSide", False)),
    ],
)
def test_ac1_field_names(name: str, valid: bool) -> None:  # noqa: FBT001
    assert is_valid_field_name(name) is valid


def test_ac1_deeply_nested_sections_do_not_overflow() -> None:
    assert front("{{#A}}" * 1_500 + "x" + "{{/A}}" * 1_500, {"A": "a"}) == "x"


@pytest.mark.parametrize(
    ("source", "value", "exists"),
    [
        ("{{A}}", "x", True),
        ("{{A}}", "0", True),
        ("{{A}}", "<b>", True),
        ("{{A}}", "****", True),
        ("{{A}}", "", False),
        ("{{A}}", " \n\t\N{NO-BREAK SPACE}\N{ZERO WIDTH SPACE}", False),
        (" \n{{A}}\n", "", False),
        ("- {{A}}", "", False),
        ("{{A}}", IMAGE_MARK, True),
        ("{{A}}", AUDIO_MARK, True),
        ("{{hint:A}}", AUDIO_MARK, True),
        ("{{#A}}x{{/A}}", "", False),
        ("{{^A}}x{{/A}}", "", True),
    ],
)
def test_ac2_a_card_exists_only_if_its_front_is_not_empty(
    source: str,
    value: str,
    exists: bool,  # noqa: FBT001
) -> None:
    assert render_card(CardTemplate.parse(source, "reverso"), {"A": value}).exists is exists


@pytest.mark.parametrize(("reverse", "cards"), [("", [True, False]), ("s", [True, True])])
def test_ac2_optional_reverse_note_makes_one_or_two_cards(reverse: str, cards: list[bool]) -> None:
    fields = {"Anverso": "a", "Reverso": "b", "Inversa": reverse}
    templates = [
        CardTemplate.parse("{{Anverso}}", "{{FrontSide}}\n{{Reverso}}"),
        CardTemplate.parse("{{#Inversa}}{{Reverso}}{{/Inversa}}", "{{FrontSide}}\n{{Anverso}}"),
    ]

    assert [render_card(template, fields).exists for template in templates] == cards


def test_ac2_cloze_note_makes_one_card_per_number_of_the_front() -> None:
    template = CardTemplate.parse("{{cloze:Texto}}{{Extra}}", "{{cloze:Texto}}{{cloze:Extra}}")
    fields = {"Texto": "{{c3::a}} {{c1::b}} {{c3::c}}", "Extra": "{{c7::d}}"}

    assert cloze_card_numbers(template, fields) == (1, 3)
    assert cloze_card_numbers(template, {"Texto": "a", "Extra": ""}) == ()


def test_ac3_audio_moves_to_the_list_of_its_side() -> None:
    template = CardTemplate.parse("{{A}}", "{{FrontSide}}\n{{B}}" + AUDIO_MARK)
    fields = {"A": IMAGE_MARK + AUDIO_MARK, "B": f"gato[audio](media:{OTHER_AUDIO.upper()})"}
    card = render_card(template, fields)

    assert card.front == IMAGE_TAG
    assert card.back == f"{IMAGE_TAG}<br>gato"
    assert card.audio_front == (CardAudio(AUDIO),)
    assert card.audio_back == (CardAudio(OTHER_AUDIO), CardAudio(AUDIO))


def test_ac3_audio_around_a_hidden_cloze_stays_on_the_front() -> None:
    card = cloze(f"{AUDIO_MARK} {{{{c1::a}}}} [audio](media:{OTHER_AUDIO})")

    assert card.front == f" {HIDDEN} "
    assert card.audio_front == (CardAudio(AUDIO), CardAudio(OTHER_AUDIO))


def test_ac3_audio_hidden_by_a_cloze_is_not_on_the_front() -> None:
    card = cloze("{{c1::" + AUDIO_MARK + "}}")

    assert (card.audio_front, card.audio_back) == ((), (CardAudio(AUDIO),))


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_ac4_xss_corpus_in_a_field_is_neutralised(payload: str) -> None:
    template = CardTemplate.parse(EVERY_TAG, "{{FrontSide}}" + EVERY_TAG)
    for value in (payload, "{{c1::" + payload + "}}"):
        card = render_card(template, {"F": value}, 1)

        assert unsafe_markup(card.front) == []
        assert unsafe_markup(card.back) == []


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_ac4_xss_corpus_in_a_template_is_neutralised(payload: str) -> None:
    card = render_card(CardTemplate.parse(payload + "{{F}}", payload + "{{FrontSide}}"), {"F": "x"})

    assert unsafe_markup(card.front) == []
    assert unsafe_markup(card.back) == []


@pytest.mark.parametrize("payload", [p for p in XSS_PAYLOADS if is_valid_field_name(p)])
def test_ac4_xss_corpus_in_a_field_name_is_neutralised(payload: str) -> None:
    assert unsafe_markup(front("{{hint:" + payload + "}}", {payload: "x"})) == []


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_ac4_every_character_of_the_corpus_is_shown_as_text(payload: str) -> None:
    shown = re.sub("<br>|</?em>|</?strong>", "", format_field(payload))

    assert "<" not in shown
    assert shown.count("&lt;") == payload.count("<")


@pytest.mark.parametrize(
    "html",
    [
        "<script>x</script>",
        '<img src="x" alt="">',
        '<img src="/api/v1/media/1" alt="">',
        f'<img src="/api/v1/media/{IMAGE}" alt="" onerror="x">',
        '<strong class="x">x</strong>',
        '<a href="x">x</a>',
        "<!-- x -->",
        '"',
        "&nbsp;",
        "<li>x</li>",
        "<strong>x",
        "<strong><em>x</strong></em>",
    ],
)
def test_ac4_the_checker_detects_unsafe_markup(html: str) -> None:
    assert unsafe_markup(html) != []


@settings(deadline=None)
@given(TEMPLATE_PIECES, TEMPLATE_PIECES, FIELD_VALUES, FIELD_VALUES)
def test_ac4_any_template_and_fields_come_out_safe(
    front_source: str, back_source: str, first: str, second: str
) -> None:
    template = CardTemplate.parse(front_source, "{{FrontSide}}" + back_source)
    card = render_card(template, {"F": first, "G": second}, 1)

    assert unsafe_markup(card.front) == []
    assert unsafe_markup(card.back) == []
    for audio in card.audio_front + card.audio_back:
        assert re.fullmatch("[0-9a-f-]{36}", audio.media_id)
    card.back.encode()


HOSTILE_PIECES = [
    *("*a ", "*a*", "**a**", "***a** b* ", "*a **b* c** ", "**", "* ", "a*", "***a***"),
    *("- a\n", "\n- a\n", "\n", "\r", "- ", "-  \n", " ", "- \n"),
    *("{a|b}", "{a|", "{a", "{", "|", "}", "{a|b", "{ |"),
    *("{{c1::", "{{c1::a}}", "}}", "{{c1::a::b}}", "::", "{{c1::a::", "{{c1::{", "a}}"),
    *("![", "![a", "![a]", "![a](media:", "[audio](media:", IMAGE_MARK, AUDIO_MARK, "!["),
    *("\\", "\\*", "*\\", "\\{", "{\\", "{\\{", "![\\[", "![\\", "\\:", "\\- ", "{{c1::\\}}"),
    *("&", '"', "<", "a", "漢", "\0", "\ud800", "\N{ZERO WIDTH SPACE}"),
]


def nested(size: int) -> list[str]:
    depth = size // 9
    return [
        "{{c1::" * depth + "a" + "}}" * depth,
        "{{c1::a" * depth + "}}" * depth,
        "{{c1::- " * (size // 10) + "a" + "}}" * (size // 10),
        "{{c1::" * depth + "}}" * depth,
        "{{c1::a::" + "{" * (size // 2) + "}" * (size // 2),
        "{" + "\\{" * (size // 2),
        "![" + "\\!\\[" * (size // 4),
        "*a **b " * (size // 14) + "**c*" * (size // 14),
        "{{c1::*a" * (size // 11) + "*}}" * (size // 11),
    ]


def hostile_inputs(size: int) -> list[str]:
    return [(piece * size)[:size] for piece in HOSTILE_PIECES] + nested(size - 100)


@pytest.mark.parametrize("value", hostile_inputs(MAX_SOURCE_CHARS))
def test_ac5_output_grows_in_proportion_to_the_input(value: str) -> None:
    template = CardTemplate.parse("{{F}}", "{{cloze:F}}")
    card = render_card(template, {"F": value}, 1)

    for side in (card.front, card.back):
        assert len(side) <= 6 * len(value)
        assert unsafe_markup(side) == []


def used_time(function: Callable[[], object]) -> float:
    started = thread_time()
    function()
    return thread_time() - started


def read_and_write(value: str) -> None:
    tokens = cloze_tokens(clean_source(value))
    plain_text(tokens)
    write_cloze_field(tokens)


def grows_in_proportion(short: str, long: str) -> bool:
    growth = len(long) / len(short)
    return any(
        used_time(partial(read_and_write, long))
        < 3 * growth * used_time(partial(read_and_write, short)) + 0.005
        for _ in range(5)
    )


def test_ac5_time_grows_in_proportion_to_the_input() -> None:
    for short, long in zip(hostile_inputs(2_000), hostile_inputs(16_000), strict=True):
        assert grows_in_proportion(short, long), long[:20]


@pytest.mark.parametrize(
    ("template", "fields"),
    [
        ("{{A}}" * 4_000, {"A": '"' * MAX_SOURCE_CHARS}),
        ("{{A}}" * 4_000, {"A": AUDIO_MARK * 380}),
        ("{{hint:A}}" * 2_000, {"A": '"' * MAX_SOURCE_CHARS}),
        ("{{hint:A}}" * 2_000, {"A": AUDIO_MARK * 380}),
        ("{{text:A}}" * 2_000, {"A": "a" * MAX_SOURCE_CHARS}),
        ("{{cloze:A}}" * 1_800, {"A": "{{c1::a}}" * 2_000}),
    ],
)
def test_ac5_repeated_fields_are_refused_without_building_the_output(
    template: str, fields: dict[str, str]
) -> None:
    parsed = CardTemplate.parse(template, "")
    tracemalloc.start()
    try:
        with pytest.raises(CardLimitError) as error:
            render_card(parsed, fields, 1)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert error.value.code == "card_too_large"
    assert peak < 20_000_000


def test_ac5_the_cards_of_a_note_share_its_parsed_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    clozes = "".join(f"{{{{c{number}::a}}}}" for number in range(1, 101))
    value = clozes + "a*" * 500
    fields = {f"F{number}": value for number in range(5)}
    conditions = "".join(f"{{{{#{name}}}}}{{{{/{name}}}}}" for name in fields)
    template = CardTemplate.parse(conditions + "{{cloze:F0}}{{F1}}", "{{cloze:F0}}{{text:F2}}")
    parsed: list[int] = []
    written: list[int] = []

    def counted_parse(source: str, *, clozes: bool = False) -> list[Token]:
        parsed.append(len(source))
        return parse_markup(source, clozes=clozes)

    def counted_write(tokens: Sequence[Token], *, slots: Iterable[Fragment] = ()) -> Fragment:
        written.append(len(tokens))
        return write_html(tokens, slots=slots)

    def counted_cloze_write(tokens: Sequence[Token]) -> ClozeField:
        written.append(len(tokens))
        return write_cloze_field(tokens)

    monkeypatch.setattr(templates, "parse_markup", counted_parse)
    monkeypatch.setattr(templates, "write_html", counted_write)
    monkeypatch.setattr(templates, "write_cloze_field", counted_cloze_write)
    cards = NoteCards(template, NoteFields(fields))
    first = cards.render(1)
    work_of_first_card = (sum(parsed), sum(written))
    others = [cards.render(number) for number in range(2, 101)]

    assert first.exists
    assert all(card.exists for card in others)
    assert work_of_first_card[0] >= len(fields) * len(value)
    assert sum(parsed) == work_of_first_card[0]
    assert sum(written) - work_of_first_card[1] <= 99 * 2 * 2


def test_ac2_cards_of_one_note_do_not_affect_each_other() -> None:
    fields = {"T": "{{c1::a}} {{c2::b}}", "E": AUDIO_MARK}
    template = CardTemplate.parse("{{cloze:T}}{{hint:E}}", "{{cloze:T}}{{hint:E}}")
    cards = NoteCards(template, NoteFields(fields))

    assert [cards.render(number) for number in (1, 2, 1)] == [
        render_card(template, fields, number) for number in (1, 2, 1)
    ]


def test_ac5_repeated_front_side_is_refused() -> None:
    template = CardTemplate.parse("{{A}}", "{{FrontSide}}" * 1_000)

    with pytest.raises(CardLimitError, match="card_too_large"):
        render_card(template, {"A": "a" * MAX_SOURCE_CHARS})


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_ac5_side_limit(extra: int) -> None:
    source = "{{A}}" * (MAX_SIDE_CHARS // MAX_SOURCE_CHARS - 1) + "{{B}}{{C}}"
    fields = {
        "A": "a" * MAX_SOURCE_CHARS,
        "B": "a" * (MAX_SOURCE_CHARS - 1),
        "C": "a" * (1 + extra),
    }

    if extra <= 0:
        assert len(front(source, fields)) == MAX_SIDE_CHARS + extra
    else:
        with pytest.raises(CardLimitError, match="card_too_large"):
            front(source, fields)


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_ac1_field_length_limit(extra: int) -> None:
    value = "a" * (MAX_SOURCE_CHARS + extra)

    if extra <= 0:
        assert format_field(value) == value
    else:
        with pytest.raises(CardLimitError) as error:
            front("x", {"A": "", "Largo": value})
        assert (error.value.code, error.value.field) == ("field_too_long", "Largo")
        assert str(error.value) == "field_too_long"


@pytest.mark.parametrize("extra", [-1, 0, 1])
@pytest.mark.parametrize("side", ["front", "back"])
def test_ac1_template_length_limit(side: str, extra: int) -> None:
    source = "a" * (MAX_SOURCE_CHARS + extra)
    sides = {"front": "", "back": "", side: source}

    if extra <= 0:
        CardTemplate.parse(**sides)
    else:
        with pytest.raises(CardLimitError, match="template_too_long"):
            CardTemplate.parse(**sides)


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_ac1_field_count_limit(extra: int) -> None:
    fields = {f"F{number}": "a" for number in range(MAX_FIELDS + extra)}
    template = CardTemplate.parse("{{F0}}", "")

    if extra <= 0:
        assert render_card(template, fields).exists
        assert cloze_card_numbers(template, fields) == ()
    else:
        for use in (render_card, cloze_card_numbers):
            with pytest.raises(CardLimitError, match="too_many_fields"):
                use(template, fields)


def test_ac1_limits_are_the_ones_of_the_spec() -> None:
    assert (MAX_SOURCE_CHARS, MAX_FIELDS) == (20_000, 50)


def test_ac_wp107_the_time_of_showing_a_cloze_grows_in_proportion_to_the_field() -> None:
    def shown(count: int) -> Callable[[], object]:
        field = NoteFields({"T": "{{c1::a}} word " * count}).cloze("T")
        return lambda: (field.show(1, is_revealed=False), field.show(1, is_revealed=True))

    short, long = shown(100), shown(1_200)

    assert used_time(long) < 3 * 12 * used_time(short) + 0.005


def test_ac_wp107_the_audio_of_a_hint_is_one_group_shared_by_the_cards() -> None:
    fields = NoteFields({"Front": "a", "Audio": f"[audio](media:{AUDIO})" * 200})
    cards = NoteCards(CardTemplate.parse("{{Front}}{{hint:Audio}}", "x"), fields)

    first, second = cards.render(), cards.render()

    [group] = first.front_sounds
    assert isinstance(group, HintAudio)
    assert group.number == 1
    assert group.sounds is fields.fragment(Operation.HTML, "Audio").audio
    assert second.front_sounds[0] == group
    assert first.audio_front == (CardAudio(AUDIO, hint=1),) * 200
