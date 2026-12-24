import time

import pytest
from app.domain.sanitize import (
    ALLOWED_TAGS,
    MAX_HTML_CHARS,
    MAX_HTML_TAGS,
    HtmlLimitError,
    has_content,
    plain_text,
    sanitize_and_extract_audio,
    sanitize_html,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.support.safe_html import SAFE_ATTRIBUTES, unsafe_markup
from tests.support.xss_corpus import XSS_PAYLOADS

IMAGE = "0193f6d0-7c1a-7e52-9b1f-3d2c4b5a6978"
AUDIO = "0193f6d1-7c1a-7e52-9b1f-3d2c4b5a6978"
HTML_FRAGMENTS = st.lists(
    st.one_of(
        st.sampled_from(XSS_PAYLOADS),
        st.sampled_from(
            [
                *("<", ">", "</", "/>", '"', "'", "`", "=", " ", "\0", "&lt;", "&#60", "<!--"),
                *("-->", "<script", "<svg>", "<math>", "<style>", "</style>", "<table>", "<td>"),
                *("<b>", "</b>", "<p>", "</p>", "<details>", "<noscript>", "<template>", "src="),
                *("onerror=", "javascript:", "media:", f"media:{IMAGE}", "<img ", "<audio "),
            ]
        ),
        st.text(max_size=8),
    ),
    max_size=20,
).map("".join)


@pytest.mark.parametrize("payload", XSS_PAYLOADS)
def test_ac4_xss_corpus_is_neutralised(payload: str) -> None:
    assert unsafe_markup(sanitize_html(payload)) == []


@pytest.mark.parametrize(
    "html",
    [
        "<script>x</script>",
        '<img src="x">',
        '<img src="https://evil.example/x">',
        '<p onclick="x">',
        "<!-- x -->",
        "<!doctype html>",
        "<![CDATA[x]]>",
        "<?php x ?>",
        '<a href="x">x</a>',
        "<p",
    ],
)
def test_ac4_the_corpus_check_detects_unsafe_markup(html: str) -> None:
    assert unsafe_markup(html) != []


@settings(deadline=None)
@given(HTML_FRAGMENTS)
def test_ac4_any_input_comes_out_safe(html: str) -> None:
    assert unsafe_markup(sanitize_html(html)) == []


@settings(deadline=None)
@given(HTML_FRAGMENTS)
def test_ac4_sanitising_twice_stays_safe(html: str) -> None:
    assert unsafe_markup(sanitize_html(sanitize_html(html))) == []


@pytest.mark.parametrize("tag", ["img", "audio"])
def test_ac3_media_is_an_accepted_src(tag: str) -> None:
    assert f'<{tag} src="media:{IMAGE}">' in sanitize_html(f'<{tag} src="media:{IMAGE}">')


def test_ac3_media_ids_are_written_in_lowercase() -> None:
    assert sanitize_html(f'<img src="MEDIA:{IMAGE.upper()}">') == f'<img src="media:{IMAGE}">'


@pytest.mark.parametrize("tag", ["img", "audio"])
@pytest.mark.parametrize(
    "source",
    [
        "https://evil.example/x",
        "http://evil.example/x",
        "//evil.example/x",
        "/api/v1/auth/logout",
        "x.png",
        "",
        "#x",
        "data:image/png;base64,AAAA",
        "blob:https://evil.example/x",
        "javascript:alert(1)",
        "media:",
        "media:1",
        f"media:{IMAGE}/../x",
        f"media:{IMAGE}?x",
        f"media:{IMAGE}\n",
        f" media:{IMAGE}",
        f"media://evil.example/{IMAGE}",
        f"xmedia:{IMAGE}",
    ],
)
def test_ac3_any_other_src_is_removed(tag: str, source: str) -> None:
    assert "src" not in sanitize_html(f'<{tag} src="{source}">')


def test_ac3_allowlist_is_the_reviewed_one() -> None:
    assert set(SAFE_ATTRIBUTES) == ALLOWED_TAGS


def test_ac3_formatting_is_kept() -> None:
    html = (
        '<div class="front" lang="ja" dir="ltr"><ruby>猫<rp>(</rp><rt>ねこ</rt></ruby> '
        f'<b>gato</b><br><img src="media:{IMAGE}" alt="un gato" width="10" height="20"></div>'
        '<table><tbody><tr><td colspan="2">x</td></tr></tbody></table><ol start="3"><li>a</li></ol>'
    )

    assert sanitize_html(html) == html


def test_ac3_links_lose_their_address_and_keep_their_text() -> None:
    assert sanitize_html('<a href="https://example.com">texto</a>') == "texto"


def test_ac3_lone_surrogates_do_not_break_the_sanitizer() -> None:
    assert sanitize_html("a\ud800b") == "a\N{REPLACEMENT CHARACTER}b"


@pytest.mark.parametrize(
    "html",
    [
        "x" * (MAX_HTML_CHARS + 1),
        "<br>" * (MAX_HTML_TAGS + 1),
        "&" * MAX_HTML_CHARS,
        "<p>" + "".join(f"<b x{i}>" for i in range(3_000)) + "</p>" + "<p>x</p>" * 3_000,
        "<p>" + "".join(f"<b x{i}>" for i in range(200)) + "</p>" + "<p>x</p>" * 1_000,
    ],
    ids=["long", "many-tags", "long-output", "copied-formatting", "copied-formatting-output"],
)
def test_ac3_oversized_html_is_refused_quickly(html: str) -> None:
    started = time.process_time()

    with pytest.raises(HtmlLimitError) as error:
        sanitize_html(html)

    assert error.value.code == "html_too_large"
    assert time.process_time() - started < 2


def test_ac3_html_at_the_limit_is_accepted() -> None:
    assert len(sanitize_html("x" * MAX_HTML_CHARS)) == MAX_HTML_CHARS


def test_audio_is_extracted_in_order_and_images_are_kept() -> None:
    html, audio = sanitize_and_extract_audio(
        f'<p class="x">a<audio class="x" src="media:{AUDIO}">viejo</audio>'
        f'<img src="media:{IMAGE}"><audio src="media:{IMAGE}"></audio>'
        '<audio src="https://evil.example/x"></audio></p>'
    )

    assert html == f'<p class="x">a<img src="media:{IMAGE}"></p>'
    assert audio == (AUDIO, IMAGE)


@pytest.mark.parametrize(
    "html",
    [
        f"<img alt='<audio src=\"media:{AUDIO}\">'>",
        f"<img alt='<audio class=' src=\"media:{AUDIO}\">",
        f'&lt;audio src="media:{AUDIO}"&gt;',
    ],
)
def test_audio_written_as_text_is_not_extracted(html: str) -> None:
    assert sanitize_and_extract_audio(html)[1] == ()


@settings(deadline=None)
@given(HTML_FRAGMENTS)
def test_audio_extraction_is_safe_and_leaves_no_audio(html: str) -> None:
    cleaned, _ = sanitize_and_extract_audio(html)

    assert unsafe_markup(cleaned) == []
    assert "<audio" not in cleaned


def test_plain_text_drops_markup_and_decodes_entities() -> None:
    assert plain_text("<p>a <b>&lt;b&gt;</b> &amp; c</p><script>x</script>") == "a <b> & c"


@pytest.mark.parametrize(
    "html",
    [
        "",
        " \n\t",
        "&nbsp;",
        "<br>",
        "<div><p></p></div>",
        "\N{ZERO WIDTH SPACE}&#8203;",
        "<!-- x -->",
        "<script>x</script>",
        "<img>",
        '<img src="https://evil.example/x" alt="x">',
        "<audio></audio>",
    ],
)
def test_ac2_html_without_text_or_media_is_empty(html: str) -> None:
    assert not has_content(html)


@pytest.mark.parametrize(
    "html",
    [
        "0",
        "<b>x</b>",
        "&lt;",
        "🙂",
        f'<img src="media:{IMAGE}">',
        f'<img alt="x" src="media:{IMAGE}">',
        f'<audio src="media:{AUDIO}">',
    ],
)
def test_ac2_text_images_and_audio_are_content(html: str) -> None:
    assert has_content(html)
