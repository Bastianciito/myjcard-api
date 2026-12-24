import re

import pytest
from app.domain.sanitize import MAX_HTML_CHARS, HtmlLimitError
from app.domain.templates import (
    CardTemplate,
    TemplateError,
    TemplateErrorCode,
    cloze_card_numbers,
    is_valid_field_name,
    render_card,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.support.safe_html import unsafe_markup
from tests.support.xss_corpus import XSS_PAYLOADS

IMAGE = "0193f6d0-7c1a-7e52-9b1f-3d2c4b5a6978"
AUDIO = "0193f6d1-7c1a-7e52-9b1f-3d2c4b5a6978"
OTHER_AUDIO = "0193f6d2-7c1a-7e52-9b1f-3d2c4b5a6978"
EVERY_TAG = (
    "{{F}}{{text:F}}{{hint:F}}{{cloze:F}}{{#F}}{{F}}{{/F}}{{^F}}{{F}}{{/F}}"
    '<img alt="{{F}}" src="{{F}}"><p class={{F}}>{{text:F}}</p><{{F}}><!--{{F}}-->'
    "<style>{{F}}</style><img src=x onerror={{text:F}}>"
)
TEMPLATE_PIECES = st.lists(
    st.sampled_from(
        [
            *("{{F}}", "{{text:F}}", "{{hint:F}}", "{{cloze:F}}", "{{G}}", "{{text:G}}"),
            *("<", ">", '"', "'", "<img src=", "<img alt='", " onerror=", "<script>", "</script>"),
            *("<!--", "-->", "<svg>", "<style>", "<table>", "<p>", "<details>", "a", " ", "="),
        ]
    ),
    max_size=15,
).map("".join)
FIELD_VALUES = st.lists(
    st.one_of(
        st.sampled_from(XSS_PAYLOADS),
        st.sampled_from(["{{c1::", "}}", "{{F}}", "<b>", '"', "'", ">", "<", "onerror=alert(1)"]),
        st.text(max_size=6),
    ),
    max_size=6,
).map("".join)


def front(source: str, fields: dict[str, str]) -> str:
    return render_card(CardTemplate.parse(source, ""), fields).front


def back(front_source: str, source: str, fields: dict[str, str]) -> str:
    return render_card(CardTemplate.parse(front_source, source), fields).back


def parse_error(source: str) -> TemplateError:
    with pytest.raises(TemplateError) as error:
        CardTemplate.parse(source, "")
    return error.value


def test_ac1_field() -> None:
    assert front("<b>{{A}}</b>-{{ B C }}", {"A": "<i>x</i>", "B C": "y"}) == "<b><i>x</i></b>-y"


def test_ac1_front_side() -> None:
    assert back("<b>{{A}}</b>", "{{FrontSide}}<hr>{{B}}", {"A": "x", "B": "y"}) == "<b>x</b><hr>y"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("x", "[lleno]"), ("", "[vacio]"), ("<br>&nbsp;", "[vacio]")],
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
    assert front("{{#A}}si{{/A}}", {"A": f'<img src="media:{IMAGE}">'}) == "si"


def test_ac1_cloze() -> None:
    template = CardTemplate.parse("{{cloze:T}}", "{{cloze:T}}<br>{{E}}")
    card = render_card(template, {"T": "{{c1::<b>a</b>}} {{c2::b}}", "E": "extra"}, 1)

    assert card.front == '<span class="cloze">[...]</span> b'
    assert card.back == '<span class="cloze"><b>a</b></span> b<br>extra'


def test_ac1_cloze_without_a_number_is_empty() -> None:
    assert front("{{cloze:T}}", {"T": "{{c1::a}}"}) == ""


def test_ac1_text_shows_no_markup() -> None:
    assert front("{{text:A}}", {"A": '<b>a</b> &lt;i&gt; & "c"'}) == 'a &lt;i&gt; &amp; "c"'


def test_ac1_text_is_safe_to_use_in_an_attribute() -> None:
    source = f'<img src="media:{IMAGE}" alt="{{{{text:A}}}}">'

    assert front(source, {"A": 'un <b>"gato"</b>'}) == (
        f'<img src="media:{IMAGE}" alt="un &quot;gato&quot;">'
    )


def test_ac1_hint() -> None:
    assert front("{{hint:A}}", {"A": "<b>x</b>"}) == (
        '<details class="hint"><summary>A</summary><b>x</b></details>'
    )
    assert front("{{hint:A}}", {"A": "<br>"}) == ""


def test_ac1_hint_label_is_escaped() -> None:
    assert front("{{hint:a<b>}}", {"a<b>": "x"}) == (
        '<details class="hint"><summary>a&lt;b&gt;</summary>x</details>'
    )


def test_ac1_field_values_are_never_read_as_templates() -> None:
    values = {"A": "{{B}}{{#B}}{{FrontSide}}{{cloze:B}}", "B": "secreto"}

    assert front("{{A}}{{text:A}}", values) == values["A"] * 2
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
        ("x" * (MAX_HTML_CHARS + 1), TemplateErrorCode.TOO_LARGE, MAX_HTML_CHARS),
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
    assert front("{{#A}}" * 5_000 + "x" + "{{/A}}" * 5_000, {"A": "a"}) == "x"


@pytest.mark.parametrize(
    ("source", "value", "exists"),
    [
        ("{{A}}", "x", True),
        ("{{A}}", "", False),
        ("<div>{{A}}</div><hr>", "<br>&nbsp;", False),
        ("{{A}}", "<script>x</script>", False),
        ("{{A}}", f'<img src="media:{IMAGE}">', True),
        ("{{A}}", f'<audio src="media:{AUDIO}"></audio>', True),
        ("{{A}}", '<img src="https://evil.example/x" alt="x">', False),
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
        CardTemplate.parse("{{Anverso}}", "{{FrontSide}}<hr>{{Reverso}}"),
        CardTemplate.parse("{{#Inversa}}{{Reverso}}{{/Inversa}}", "{{FrontSide}}<hr>{{Anverso}}"),
    ]

    assert [render_card(template, fields).exists for template in templates] == cards


def test_ac2_cloze_note_makes_one_card_per_number_of_the_front() -> None:
    template = CardTemplate.parse("{{cloze:Texto}}{{Extra}}", "{{cloze:Texto}}{{cloze:Extra}}")
    fields = {"Texto": "{{c3::a}} {{c1::b}} {{c3::c}}", "Extra": "{{c7::d}}"}

    assert cloze_card_numbers(template, fields) == (1, 3)
    assert cloze_card_numbers(template, {"Texto": "a", "Extra": ""}) == ()


def test_ac3_images_keep_their_reference_and_audio_moves_to_its_list() -> None:
    template = CardTemplate.parse("{{A}}", "{{FrontSide}}<hr>{{B}}")
    card = render_card(
        template,
        {
            "A": f'猫<img src="media:{IMAGE}" alt="gato"><audio src="media:{AUDIO}"></audio>',
            "B": f'gato<audio src="media:{OTHER_AUDIO}"></audio>',
        },
    )

    assert card.front == f'猫<img src="media:{IMAGE}" alt="gato">'
    assert card.back == f"{card.front}<hr>gato"
    assert (card.audio_front, card.audio_back) == ((AUDIO,), (OTHER_AUDIO,))


def test_ac3_audio_hidden_by_a_cloze_is_not_on_the_front() -> None:
    template = CardTemplate.parse("{{cloze:T}}", "{{cloze:T}}")
    card = render_card(template, {"T": f'{{{{c1::<audio src="media:{AUDIO}"></audio>}}}}'}, 1)

    assert (card.audio_front, card.audio_back) == ((), (AUDIO,))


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


@pytest.mark.parametrize(
    ("source", "fields"),
    [
        ("<scr{{F}}ipt>alert(1)</scr{{F}}ipt>", {"F": ""}),
        ("<{{F}}>alert(1)</{{F}}>", {"F": "script"}),
        ("<img src=x {{F}}=alert(1)>", {"F": "onerror"}),
        ('<img src="{{F}}:alert(1)">', {"F": "javascript"}),
        ("<img src='media:{{F}}'>", {"F": "../../auth/logout"}),
        ("<!--{{F}}-->", {"F": "--&gt;&lt;img src=x onerror=alert(1)&gt;"}),
        ("{{F}}{{G}}", {"F": "<img src=x ", "G": "onerror=alert(1)>"}),
        ("{{text:F}}", {"F": "&lt;script&gt;alert(1)&lt;/script&gt;"}),
        ("{{text:F}}", {"F": "&amp;lt;script&amp;gt;alert(1)"}),
    ],
)
def test_ac4_markup_split_between_template_and_field_is_neutralised(
    source: str, fields: dict[str, str]
) -> None:
    assert unsafe_markup(front(source, fields)) == []


@settings(deadline=None)
@given(TEMPLATE_PIECES, TEMPLATE_PIECES, FIELD_VALUES, FIELD_VALUES)
def test_ac4_any_template_and_fields_come_out_safe(
    front_source: str, back_source: str, first: str, second: str
) -> None:
    template = CardTemplate.parse(front_source, "{{FrontSide}}" + back_source)
    card = render_card(template, {"F": first, "G": second}, 1)

    assert unsafe_markup(card.front) == []
    assert unsafe_markup(card.back) == []
    assert all(re.fullmatch("[0-9a-f-]{36}", audio) for audio in card.audio_front + card.audio_back)


def test_ac4_a_field_cannot_swallow_the_rest_of_the_card() -> None:
    assert front("{{A}}<p>{{B}}</p>", {"A": "<!-- <style>", "B": "visible"}) == "<p>visible</p>"


def test_ac4_repeated_fields_cannot_multiply_the_output() -> None:
    with pytest.raises(HtmlLimitError):
        front("{{A}}" * 30_000, {"A": "x" * 100_000})
