"""Phonetic transcription module using IPA."""

import logging
from typing import cast

import eng_to_ipa as ipa  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)


class PhoneticsError(Exception):
    """Base exception for phonetics errors."""


def get_ipa(text: str) -> str:
    """Convert text to International Phonetic Alphabet (IPA).

    Args:
        text: English text to convert

    Returns:
        IPA transcription of the text. Unknown words are marked with *.
    """
    if not text:
        return ""

    return cast(str, ipa.convert(text))


def get_word_ipa(word: str) -> str | None:
    """Get IPA transcription for a single word.

    Args:
        word: Single English word

    Returns:
        IPA transcription or None if word cannot be transcribed
    """
    if not word:
        return None

    word = word.strip()
    if not word:
        return None

    result = cast(str, ipa.convert(word))

    if "*" in result:
        return None

    return result


def get_syllable_count(word: str) -> int | list[int]:
    """Get the number of syllables in one or more words.

    Args:
        word: English word or phrase.

    Returns:
        A count for one word, or counts per word for a phrase; 0 on failure.
    """
    if not word:
        return 0

    try:
        syllables = cast(int | list[int], ipa.syllable_count(word))
        return syllables if syllables else 0
    # Preserve the zero-syllable fallback on any dictionary backend error.
    except Exception:  # noqa: BLE001
        return 0


def get_words_phonetics(words: list[str]) -> list[tuple[str, str | None]]:
    """Get IPA phonetics for a list of words, preserving order.

    Args:
        words: List of words to get phonetics for

    Returns:
        List of tuples (word, ipa) where ipa is None if not found in dictionary
    """
    result: list[tuple[str, str | None]] = []

    for word in words:
        word_clean = word.strip()
        if not word_clean:
            continue

        word_lower = word_clean.lower()
        ipa_result = cast(str, ipa.convert(word_lower))

        if "*" in ipa_result:
            result.append((word_clean, None))
        else:
            result.append((word_clean, ipa_result))

    return result
