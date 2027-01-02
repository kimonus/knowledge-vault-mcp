"""Question-only lexical fallback preserves explicit syntax and subject terms."""

import pytest

from knowledge_vault.services.search import _multilingual_prefix_query, _question_subject_query


def test_plain_question_keeps_subject_and_action():
    assert _question_subject_query("What is the current home nas backup.target?") == (
        "home nas backup.target"
    )
    assert _question_subject_query("Which tablet did the user purchase?") == "tablet purchased"
    assert _question_subject_query("Why did the user select cell-a for the battery?") == (
        "selected cell-a battery"
    )
    assert _question_subject_query("Which violin model did the user purchase?") == (
        "violin model purchased"
    )


def test_exact_or_ambiguous_queries_are_not_rewritten():
    assert _question_subject_query("tablet") is None
    assert _question_subject_query('"tablet purchased"') is None
    assert _question_subject_query("tablet OR camera") is None
    assert _question_subject_query("Which tablet -camera?") is None
    assert _question_subject_query("What is it?") is None
    long_question = (
        "What happened with tablet, camera, monitor, router, nas, printer, keyboard, "
        "laptop, and phone?"
    )
    assert _question_subject_query(long_question) is None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            "Jaką funkcję drukarki preferuje użytkownik?",
            "Jaką opcję drukarki preferuje użytkownik?",
        ),
        (
            "Jaki środek podróży użytkownik preferuje?",
            "Jaki sposób podróży użytkownik preferuje?",
        ),
        ("Что важно пользователю для камеры?", "Что нужно пользователю для камеры?"),
    ],
)
def test_prefix_fallback_does_not_depend_on_the_framing_word(first, second):
    # Neither word is the subject. Both are two content words, which the fallback declines.
    assert _multilingual_prefix_query(first) is None
    assert _multilingual_prefix_query(second) is None


def test_multilingual_prefix_fallback_preserves_explicit_syntax_and_bounds():
    assert _multilingual_prefix_query("Jaką drukarkę preferuje użytkownik?") == ("druka:*")
    assert _multilingual_prefix_query("Что пользователю для камеры?") == ("камер:*")
    assert _multilingual_prefix_query('Jaką "drukarkę"?') is None
    assert _multilingual_prefix_query("Jaką drukarkę OR kamerę?") is None
    assert _multilingual_prefix_query("Jaką drukarkę -kamerę?") is None
    assert _multilingual_prefix_query("drukarkę") is None
    assert _multilingual_prefix_query("Which printer?") is None
    assert _multilingual_prefix_query("Jaką? ") is None
    assert (
        _multilingual_prefix_query(
            "Żółty? alpha bravo charlie delta echoo foxtrot golfi hotel india"
        )
        is None
    )
