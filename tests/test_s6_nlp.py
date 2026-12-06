"""
S6 coverage tests for the NLP layer (audiobooker.nlp).

Fast, pure, in-memory unit tests that exercise the number/currency/abbreviation
normalizer branches, the SpeakerResolver resolution/alias machinery, the
remaining emotion-inference branches, and the BookNLPAdapter's
"not-available" fallbacks plus its pure-python chunking helpers.

booknlp is NOT installed in this environment, so every BookNLPAdapter test
drives the is_available()==False / graceful-fallback paths only; the real
model path is never reached.
"""

from __future__ import annotations

import pytest

from audiobooker.models import (
    Chapter,
    CastingTable,
    Utterance,
    UtteranceType,
)
from audiobooker.language.profile import get_profile
from audiobooker.nlp.normalizer import (
    _int_to_words,
    _int_to_ordinal,
    _year_to_words,
    _decade_to_words,
    expand_abbreviations,
    normalize_numbers,
    normalize_currency,
    normalize,
)
from audiobooker.nlp.emotion import (
    EmotionInferencer,
    _punctuation_emotion,
    get_emotion_preset,
)
from audiobooker.nlp.booknlp_adapter import (
    BookNLPAdapter,
    BookNLPResult,
    Entity,
    QuoteAttribution,
    NLPBackend,
    _safe_int,
    _header_index_map,
    _canonical_prop_per,
    _check_booknlp_available,
)
from audiobooker.nlp.speaker_resolver import (
    SpeakerResolver,
    ResolutionStats,
    AliasProposal,
    suggest_aliases,
    _collect_alias_candidates,
    _strip_title,
    _name_overlap_merges,
)


# ===========================================================================
# normalizer.py
# ===========================================================================


class TestIntToWords:
    def test_zero(self):
        assert _int_to_words(0) == "zero"

    def test_negative(self):
        assert _int_to_words(-5) == "negative five"

    def test_single_digit(self):
        assert _int_to_words(7) == "seven"

    def test_teens(self):
        assert _int_to_words(13) == "thirteen"

    def test_round_tens(self):
        assert _int_to_words(40) == "forty"

    def test_compound_tens(self):
        assert _int_to_words(42) == "forty-two"

    def test_hundreds(self):
        assert _int_to_words(100) == "one hundred"

    def test_hundreds_with_remainder(self):
        assert _int_to_words(256) == "two hundred fifty-six"

    def test_thousands(self):
        assert _int_to_words(3000) == "three thousand"

    def test_thousands_with_remainder(self):
        assert _int_to_words(1234) == "one thousand two hundred thirty-four"

    def test_millions(self):
        assert _int_to_words(2_000_000) == "two million"

    def test_large_mixed(self):
        # exercises the million + thousand + hundred + tens path at once
        assert _int_to_words(1_002_345) == (
            "one million two thousand three hundred forty-five"
        )


class TestIntToOrdinal:
    def test_nonpositive_falls_back_to_cardinal(self):
        assert _int_to_ordinal(0) == "zero"
        assert _int_to_ordinal(-3) == "negative three"

    def test_special_cases(self):
        assert _int_to_ordinal(1) == "first"
        assert _int_to_ordinal(2) == "second"
        assert _int_to_ordinal(3) == "third"
        assert _int_to_ordinal(5) == "fifth"
        assert _int_to_ordinal(12) == "twelfth"

    def test_hyphenated_irregular_suffix(self):
        # twenty-one -> twenty-first (irregular trailing word)
        assert _int_to_ordinal(21) == "twenty-first"

    def test_hyphenated_y_suffix(self):
        # twenty-three has a regular trailing "three" -> "third"
        assert _int_to_ordinal(23) == "twenty-third"

    def test_round_ty_becomes_tieth(self):
        # 20 -> "twenty" -> "twentieth" (last word ends in y)
        assert _int_to_ordinal(20) == "twentieth"

    def test_irregular_trailing_word_no_hyphen(self):
        # one hundred one -> "... first"
        assert _int_to_ordinal(101).endswith("first")

    def test_hundred_ends_in_d_regular_th(self):
        # 100 -> "one hundred" -> "one hundredth"
        assert _int_to_ordinal(100) == "one hundredth"

    def test_forty_y_to_ieth(self):
        assert _int_to_ordinal(40) == "fortieth"

    def test_hyphenated_regular_th(self):
        # trailing "four"/"six"/"seven" are regular -> +th on the hyphen branch
        assert _int_to_ordinal(24) == "twenty-fourth"
        assert _int_to_ordinal(27) == "twenty-seventh"

    def test_ninety_single_word_ieth(self):
        assert _int_to_ordinal(90) == "ninetieth"


class TestYearToWords:
    def test_two_thousand_flat(self):
        assert _year_to_words(2000) == "two thousand"

    def test_two_thousand_with_ones(self):
        assert _year_to_words(2005) == "two thousand five"

    def test_twenty_tens(self):
        assert _year_to_words(2024) == "twenty twenty-four"

    def test_nineteenth_century_paired(self):
        assert _year_to_words(1812) == "eighteen twelve"

    def test_century_round_hundred(self):
        assert _year_to_words(1900) == "nineteen hundred"

    def test_out_of_range_falls_through(self):
        # 1050 is below the 1100 paired-halves floor -> cardinal
        assert _year_to_words(1050) == _int_to_words(1050)


class TestDecadeToWords:
    def test_nineteen_eighties(self):
        assert _decade_to_words(1980) == "nineteen eighties"

    def test_two_thousands_decade(self):
        # 2000 -> "two thousand" -> last word "thousand" ends in d -> +s
        assert _decade_to_words(2000) == "two thousands"

    def test_single_word_year_no_space(self):
        # a year whose words have no space still bands the final word
        result = _decade_to_words(1800)
        assert result.endswith("s")


class TestNormalizeNumbers:
    def test_decade_runs_before_year(self):
        assert normalize_numbers("The 1980s were loud.") == (
            "The nineteen eighties were loud."
        )

    def test_year(self):
        assert normalize_numbers("In 1984") == "In nineteen eighty-four"

    def test_ordinal(self):
        assert normalize_numbers("the 21st day") == "the twenty-first day"

    def test_ordinal_out_of_range_left_alone(self):
        # 99999th exceeds the 9999 ordinal ceiling -> unchanged
        out = normalize_numbers("the 99999th item")
        assert "99999th" in out

    def test_cardinal(self):
        assert normalize_numbers("I have 42 apples") == "I have forty-two apples"

    def test_cardinal_zero(self):
        assert normalize_numbers("level 0 done") == "level zero done"


class TestExpandAbbreviations:
    def test_title_midsentence(self):
        assert expand_abbreviations("Dr. Watson") == "Doctor Watson"

    def test_trailing_sentence_final_keeps_period(self):
        assert expand_abbreviations("Acme Inc.").endswith("Incorporated.")

    def test_trailing_midsentence_drops_period(self):
        # followed by lowercase -> not a sentence boundary -> no restored period
        out = expand_abbreviations("Acme Inc. was founded")
        assert "Incorporated was founded" in out

    def test_trailing_at_end_of_text(self):
        assert expand_abbreviations("etc.") == "etcetera."

    def test_trailing_before_new_sentence(self):
        out = expand_abbreviations("A, B, etc. Then more.")
        assert "etcetera. Then more." in out

    def test_multiple_trailing(self):
        out = expand_abbreviations("Jones Jr. and Smith Sr.")
        assert "Junior" in out and "Senior" in out


class TestNormalizeCurrency:
    def test_dollar_whole(self):
        assert normalize_currency("$50") == "fifty dollars"

    def test_dollar_singular(self):
        assert normalize_currency("$1") == "one dollar"

    def test_dollar_cents(self):
        assert normalize_currency("$1.50") == "one dollar and fifty cents"

    def test_dollar_cents_plural(self):
        assert normalize_currency("$3.25") == "three dollars and twenty-five cents"

    def test_dollar_zero_cents(self):
        assert normalize_currency("$5.00") == "five dollars"

    def test_thousands_separator(self):
        assert normalize_currency("$1,234") == (
            "one thousand two hundred thirty-four dollars"
        )

    def test_pound_symbol(self):
        assert normalize_currency("£100") == "one hundred pounds"

    def test_euro_symbol(self):
        assert normalize_currency("€2") == "two euros"

    def test_yen_symbol_invariant_plural(self):
        assert normalize_currency("¥5") == "five yen"

    def test_currency_code_usd(self):
        assert normalize_currency("USD 50") == "fifty dollars"

    def test_currency_code_eur(self):
        assert normalize_currency("EUR 100") == "one hundred euros"

    def test_currency_code_gbp(self):
        assert normalize_currency("GBP 1") == "one pound"

    def test_currency_code_jpy(self):
        assert normalize_currency("JPY 7") == "seven yen"

    def test_single_cent_digit_padded(self):
        # ".5" -> 50 cents (ljust padding branch)
        assert normalize_currency("$2.5") == "two dollars and fifty cents"


class TestNormalizeCombined:
    def test_order_currency_before_numbers(self):
        # "$50" must become "fifty dollars", not get mangled by the number pass
        assert normalize("I paid $50.") == "I paid fifty dollars."

    def test_all_three_passes(self):
        out = normalize("Dr. Smith paid $5 in 1984.")
        assert out == "Doctor Smith paid five dollars in nineteen eighty-four."


# ===========================================================================
# emotion.py
# ===========================================================================


class TestEmotionInferencer:
    def test_mode_off_returns_neutral(self):
        inf = EmotionInferencer(mode="off")
        r = inf.infer("I am furious and enraged!")
        assert r.label == "neutral"
        assert r.source == "none"

    def test_invalid_mode_raises(self):
        with pytest.raises(ValueError):
            EmotionInferencer(mode="bogus")

    def test_existing_emotion_preserved(self):
        inf = EmotionInferencer(mode="rule")
        r = inf.infer("whatever", existing_emotion="angry")
        assert r.label == "angry"
        assert r.confidence == 1.0
        assert r.source == "explicit"

    def test_lexicon_match(self):
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        r = inf.infer("She was absolutely furious.")
        assert r.label == "angry"
        assert r.source == "lexicon"

    def test_verb_hint_fires(self):
        # "whispered" is an emotion-hinting speaker verb -> whisper @0.85
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        r = inf.infer("stay back", context="she whispered")
        assert r.label == "whisper"
        assert r.source == "verb"

    def test_below_threshold_returns_neutral_but_keeps_source(self):
        # annoyed scores 0.7 which is below the 0.75 default threshold
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        r = inf.infer("He was annoyed.")
        assert r.label == "neutral"
        assert r.confidence == pytest.approx(0.7)
        assert r.source == "lexicon"

    def test_no_signal_returns_neutral_none(self):
        inf = EmotionInferencer(mode="rule")
        r = inf.infer("The table is brown.")
        assert r.label == "neutral"
        assert r.confidence == 0.0
        assert r.source == "none"

    def test_preset_threshold_applied_when_default_threshold(self):
        inf = EmotionInferencer(mode="rule", preset="literary")
        assert inf.threshold == 0.85

    def test_explicit_threshold_overrides_preset(self):
        inf = EmotionInferencer(mode="rule", threshold=0.5, preset="literary")
        assert inf.threshold == 0.5

    def test_label_not_allowed_by_preset_suppressed(self):
        # children preset disallows "angry"
        inf = EmotionInferencer(mode="rule", preset="children")
        assert inf._label_allowed("angry") is False
        assert inf._label_allowed("happy") is True

    def test_non_english_profile_logs(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="audiobooker.nlp.emotion"):
            EmotionInferencer(mode="rule", profile=get_profile("es"))
        assert any("English-only" in r.getMessage() for r in caplog.records)


class TestPunctuationEmotion:
    def test_double_exclamation(self):
        r = _punctuation_emotion("Stop it!!")
        assert r is not None and r.label == "excited"

    def test_all_caps(self):
        r = _punctuation_emotion("GET OUT OF HERE NOW")
        assert r is not None and r.label == "angry"

    def test_ellipsis_weak(self):
        r = _punctuation_emotion("Well... maybe")
        assert r is not None and r.label == "sad"
        assert r.confidence < 0.65

    def test_unicode_ellipsis(self):
        r = _punctuation_emotion("Hmm…")
        assert r is not None and r.label == "sad"

    def test_no_cue_returns_none(self):
        assert _punctuation_emotion("A calm sentence.") is None


class TestGetEmotionPreset:
    def test_known(self):
        assert get_emotion_preset("dramatic").threshold == 0.65

    def test_unknown_falls_back_to_neutral(self, caplog):
        import logging

        with caplog.at_level(logging.WARNING, logger="audiobooker.nlp.emotion"):
            p = get_emotion_preset("does-not-exist")
        assert p.name == "neutral"
        assert any("Unknown emotion preset" in r.getMessage() for r in caplog.records)


class TestApplyToUtterances:
    def test_applies_and_records_intensity(self):
        utt = Utterance(speaker="Alice", text="I am absolutely furious!")
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        applied = inf.apply_to_utterances([utt])
        assert applied == 1
        assert utt.emotion == "angry"
        assert utt.intensity is not None

    def test_existing_emotion_not_overridden(self):
        utt = Utterance(speaker="Alice", text="I am furious!", emotion="happy")
        inf = EmotionInferencer(mode="rule")
        inf.apply_to_utterances([utt])
        assert utt.emotion == "happy"

    def test_non_speech_skipped(self):
        pause = Utterance(
            speaker="narrator",
            text="pause:500ms",
            utterance_type=UtteranceType.PAUSE,
        )
        inf = EmotionInferencer(mode="rule")
        assert inf.apply_to_utterances([pause]) == 0
        assert pause.emotion is None

    def test_near_miss_recorded(self):
        # "annoyed" scores 0.7 < 0.75 default -> near-miss, not applied
        utt = Utterance(speaker="Bob", text="He was annoyed.")
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        applied = inf.apply_to_utterances([utt])
        assert applied == 0
        assert inf.last_run_stats.near_miss == 1
        assert inf.last_run_stats.near_miss_labels.get("angry") == 1

    def test_label_suppressed_by_preset(self):
        # angry emotion, but children's preset disallows angry -> not applied
        utt = Utterance(speaker="Bob", text="I am absolutely furious!")
        inf = EmotionInferencer(mode="rule", preset="children")
        applied = inf.apply_to_utterances([utt])
        assert applied == 0
        assert utt.emotion is None

    def test_near_miss_label_from_punctuation(self):
        # ellipsis -> sad @0.4, below default threshold -> near miss via punct
        utt = Utterance(speaker="Bob", text="Well... I suppose so.")
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        applied = inf.apply_to_utterances([utt])
        assert applied == 0
        assert inf.last_run_stats.near_miss == 1
        assert inf.last_run_stats.near_miss_labels.get("sad") == 1

    def test_locate_falls_back_to_find_on_bad_start_pos(self):
        # start_pos points at the wrong place -> _locate_utterance uses find()
        chapter_text = "She was furious and enraged. " + '"Yes."'
        utt = Utterance(
            speaker="Her", text="Yes.", start_pos=999, end_pos=1003
        )
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        inf.apply_to_utterances([utt], chapter_text=chapter_text)
        # context was found via str.find and emotion inferred from it
        assert utt.emotion == "angry"

    def test_near_miss_label_from_verb(self):
        # "shouted" -> angry verb hint @0.85 (not in lexicon); threshold 0.9
        # leaves it a near miss recovered via the verb branch.
        utt = Utterance(speaker="Bob", text="go away")
        inf = EmotionInferencer(mode="rule", threshold=0.9)
        inf.apply_to_utterances([utt], chapter_text="he shouted go away")
        assert inf.last_run_stats.near_miss == 1
        assert inf.last_run_stats.near_miss_labels.get("angry") == 1

    def test_non_speech_helper_none_type(self):
        from audiobooker.nlp.emotion import _is_non_speech

        utt = Utterance(speaker="x", text="hi")
        object.__setattr__(utt, "utterance_type", None)
        assert _is_non_speech(utt) is False

    def test_punctuation_reaches_threshold_with_low_preset(self):
        # dramatic preset (0.65) lets the 0.7 double-bang cue apply
        utt = Utterance(speaker="Bob", text="Get out!!")
        inf = EmotionInferencer(mode="rule", preset="dramatic")
        applied = inf.apply_to_utterances([utt])
        assert applied == 1
        assert utt.emotion == "excited"

    def test_context_window_from_chapter_text(self):
        chapter_text = "She was sobbing and weeping. " + '"No."'
        pos = chapter_text.index('"No."') + 1
        utt = Utterance(speaker="Her", text="No.", start_pos=pos, end_pos=pos + 3)
        inf = EmotionInferencer(mode="rule", threshold=0.75)
        inf.apply_to_utterances([utt], chapter_text=chapter_text)
        assert utt.emotion == "sad"


# ===========================================================================
# booknlp_adapter.py  (booknlp NOT installed)
# ===========================================================================


class TestBookNLPHelpers:
    def test_safe_int_ok(self):
        assert _safe_int("42") == 42

    def test_safe_int_bad(self):
        assert _safe_int("x") == 0
        assert _safe_int(None) == 0
        assert _safe_int("y", default=-1) == -1

    def test_header_index_map_all_present(self):
        header = "coref\tstart_token\tend_token\tprop\tcat\ttext"
        cols = ("coref", "start_token", "end_token", "prop", "cat", "text")
        m = _header_index_map(header, cols)
        assert m == {c: i for i, c in enumerate(cols)}

    def test_header_index_map_missing_returns_none(self):
        assert _header_index_map("a\tb\tc", ("coref", "text")) is None

    def test_canonical_prop_per_most_frequent(self):
        from collections import Counter

        assert _canonical_prop_per(Counter({"Holmes": 3, "H": 1})) == "Holmes"

    def test_canonical_prop_per_tie_breaks_longer(self):
        from collections import Counter

        assert _canonical_prop_per(Counter({"Al": 1, "Alice": 1})) == "Alice"

    def test_check_available_is_false(self):
        # booknlp genuinely not installed in this env
        assert _check_booknlp_available() is False


class TestBookNLPAdapter:
    def test_not_available(self):
        adapter = BookNLPAdapter()
        assert adapter.is_available() is False

    def test_non_english_raises(self):
        with pytest.raises(ValueError):
            BookNLPAdapter(language_code="fr")

    def test_analyze_returns_failed_result(self):
        adapter = BookNLPAdapter()
        result = adapter.analyze("Some text here.")
        assert isinstance(result, BookNLPResult)
        assert result.success is False
        assert "not installed" in result.error

    def test_model_params_merge(self):
        adapter = BookNLPAdapter(model_params={"model": "big"})
        assert adapter._model_params["model"] == "big"
        assert "pipeline" in adapter._model_params

    def test_satisfies_backend_protocol(self):
        assert isinstance(BookNLPAdapter(), NLPBackend)

    def test_sentence_spans(self):
        spans = BookNLPAdapter._sentence_spans("One. Two. Three.")
        assert len(spans) == 3

    def test_sentence_spans_no_terminal_punct(self):
        spans = BookNLPAdapter._sentence_spans("no punctuation here")
        assert len(spans) == 1

    def test_split_at_paragraphs_small_text_single_chunk(self):
        adapter = BookNLPAdapter(max_chunk_words=10000)
        chunks = adapter._split_at_paragraphs("Para one.\n\nPara two.")
        assert len(chunks) == 1
        assert chunks[0][1] == 0

    def test_split_at_paragraphs_forces_split(self):
        adapter = BookNLPAdapter(max_chunk_words=3)
        text = "one two three\n\nfour five six\n\nseven eight nine"
        chunks = adapter._split_at_paragraphs(text)
        assert len(chunks) >= 3

    def test_chunks_by_words_windows(self):
        adapter = BookNLPAdapter(max_chunk_words=2)
        chunks = adapter._chunks_by_words("a b c d e", 0)
        assert len(chunks) == 3

    def test_chunks_by_words_empty(self):
        adapter = BookNLPAdapter(max_chunk_words=2)
        assert adapter._chunks_by_words("", 0) == []

    def test_split_oversize_paragraph_by_sentences(self):
        adapter = BookNLPAdapter(max_chunk_words=3)
        para = "one two. three four. five six."
        out = adapter._split_oversize_paragraph(para, 0)
        assert len(out) >= 2


# ===========================================================================
# speaker_resolver.py
# ===========================================================================


def _mk_result(quotes, speakers=None, success=True) -> BookNLPResult:
    return BookNLPResult(
        quotes=quotes,
        speakers=speakers or [],
        success=success,
    )


class _FakeAdapter:
    """In-memory NLPBackend stand-in so resolve() runs without booknlp."""

    def __init__(self, result: BookNLPResult, available: bool = True):
        self._result = result
        self._available = available

    def is_available(self) -> bool:
        return self._available

    def analyze(self, text: str) -> BookNLPResult:
        return self._result


class TestSpeakerResolverConstruction:
    def test_invalid_mode_raises(self):
        with pytest.raises(ValueError):
            SpeakerResolver(mode="maybe")

    def test_lazy_adapter_default_english(self):
        r = SpeakerResolver(mode="auto")
        # accessing .adapter lazily creates a BookNLPAdapter(language_code='en')
        assert r.adapter.is_available() is False

    def test_off_mode_short_circuits(self):
        r = SpeakerResolver(mode="off")
        stats = r.resolve([], CastingTable())
        assert isinstance(stats, ResolutionStats)
        assert stats.chapters_processed == 0

    def test_auto_non_english_auto_off(self, caplog):
        import logging

        r = SpeakerResolver(mode="auto", language_code="es")
        with caplog.at_level(logging.INFO, logger="audiobooker.nlp.resolver"):
            stats = r.resolve(
                [Chapter(index=0, title="t", raw_text="hola")], CastingTable()
            )
        assert stats.nlp_used is False
        assert any("not English" in r.getMessage() for r in caplog.records)

    def test_on_mode_unavailable_raises(self):
        # injected unavailable adapter + mode=on -> RuntimeError
        adapter = _FakeAdapter(_mk_result([]), available=False)
        r = SpeakerResolver(mode="on", adapter=adapter)
        with pytest.raises(RuntimeError):
            r.resolve(
                [Chapter(index=0, title="t", raw_text="x")], CastingTable()
            )

    def test_auto_unavailable_adapter_falls_back(self):
        adapter = _FakeAdapter(_mk_result([]), available=False)
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve(
            [Chapter(index=0, title="t", raw_text="x")], CastingTable()
        )
        assert stats.nlp_used is False


class TestSpeakerResolverResolve:
    def _chapter_with_unknown(self):
        utt = Utterance(
            speaker="unknown",
            text="Hello there.",
            utterance_type=UtteranceType.DIALOGUE,
            line_index=0,
        )
        return Chapter(
            index=0,
            title="t",
            raw_text="Hello there.",
            utterances=[utt],
        )

    def test_exact_match_resolves_unknown(self):
        ch = self._chapter_with_unknown()
        quote = QuoteAttribution(
            quote_text="Hello there.", speaker="Alice", start=0, end=0, confidence=1.0
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert stats.nlp_used is True
        assert stats.speakers_resolved == 1
        assert ch.utterances[0].speaker == "Alice"
        assert ch.utterances[0].attribution_source == "nlp"

    def test_failed_result_keeps_heuristic(self):
        ch = self._chapter_with_unknown()
        adapter = _FakeAdapter(_mk_result([], success=False))
        adapter._result.error = "boom"
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert stats.nlp_used is False
        assert "boom" in stats.nlp_errors
        assert ch.utterances[0].speaker == "unknown"

    def test_no_usable_quotes_keeps_heuristic(self):
        ch = self._chapter_with_unknown()
        # quote with no speaker -> not usable
        quote = QuoteAttribution(quote_text="Hello.", speaker="", start=0, end=0)
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert stats.nlp_used is False
        assert stats.nlp_errors

    def test_empty_chapter_skipped(self):
        ch = Chapter(index=0, title="t", raw_text="", utterances=[])
        quote = QuoteAttribution(
            quote_text="Hi.", speaker="Alice", start=0, end=0, confidence=1.0
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert stats.chapters_processed == 0

    def test_tagged_utterance_not_overwritten(self):
        utt = Utterance(
            speaker="Bob",
            text="Hello there.",
            utterance_type=UtteranceType.DIALOGUE,
            attribution_source="tag",
            confidence=0.95,
        )
        ch = Chapter(index=0, title="t", raw_text="Hello there.", utterances=[utt])
        quote = QuoteAttribution(
            quote_text="Hello there.", speaker="Alice", start=0, end=0, confidence=1.0
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert utt.speaker == "Bob"
        assert stats.speakers_unchanged == 1

    def test_low_confidence_turn_guess_overwritten(self):
        utt = Utterance(
            speaker="Carol",
            text="Hello there.",
            utterance_type=UtteranceType.DIALOGUE,
            attribution_source="turn",
            confidence=0.1,
        )
        ch = Chapter(index=0, title="t", raw_text="Hello there.", utterances=[utt])
        quote = QuoteAttribution(
            quote_text="Hello there.", speaker="Dave", start=0, end=0, confidence=1.0
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        r.resolve([ch], CastingTable())
        assert utt.speaker == "Dave"

    def test_fuzzy_substring_match_low_confidence_band(self):
        # Long texts that overlap as substrings -> fuzzy fill capped & flagged.
        long_quote = "the quick brown fox jumped over the lazy sleeping dog"
        utt = Utterance(
            speaker="unknown",
            text=long_quote + " now",
            utterance_type=UtteranceType.DIALOGUE,
            line_index=2,
        )
        ch = Chapter(index=0, title="t", raw_text="x", utterances=[utt])
        quote = QuoteAttribution(
            quote_text=long_quote, speaker="Eve", start=0, end=0, confidence=1.0
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert utt.speaker == "Eve"
        # non-exact fill is capped at NLP_FUZZY_CONFIDENCE and flagged low-conf
        assert utt.confidence <= SpeakerResolver.NLP_FUZZY_CONFIDENCE
        assert stats.low_confidence

    def test_skipped_chunks_recorded_but_still_resolves(self):
        utt = Utterance(
            speaker="unknown",
            text="Hello there.",
            utterance_type=UtteranceType.DIALOGUE,
            line_index=0,
        )
        ch = Chapter(index=0, title="t", raw_text="Hello there.", utterances=[utt])
        result = _mk_result([
            QuoteAttribution(
                quote_text="Hello there.", speaker="Al", start=0, end=0, confidence=1.0
            )
        ])
        result.skipped_chunks = 2
        result.error = "one chunk failed"
        adapter = _FakeAdapter(result)
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert any("skipped 2 chunk" in e for e in stats.nlp_errors)
        assert utt.speaker == "Al"

    def test_no_match_leaves_unknown(self):
        ch = self._chapter_with_unknown()
        quote = QuoteAttribution(
            quote_text="Completely different wording entirely here now.",
            speaker="Zed",
            start=0,
            end=0,
            confidence=1.0,
        )
        adapter = _FakeAdapter(_mk_result([quote]))
        r = SpeakerResolver(mode="auto", adapter=adapter)
        stats = r.resolve([ch], CastingTable())
        assert ch.utterances[0].speaker == "unknown"
        assert stats.speakers_unchanged == 1


class TestAttributionMap:
    def test_backend_floor_filters(self):
        r = SpeakerResolver(mode="off")
        result = _mk_result([
            QuoteAttribution(
                quote_text="Hi.", speaker="Alice", start=0, end=0, confidence=0.1
            )
        ])
        m = r._build_attribution_map(result)
        assert m == {}

    def test_conflicting_speakers_poisoned(self):
        r = SpeakerResolver(mode="off")
        result = _mk_result([
            QuoteAttribution(
                quote_text="Yes.", speaker="Alice", start=0, end=0, confidence=0.9
            ),
            QuoteAttribution(
                quote_text="Yes!", speaker="Bob", start=0, end=0, confidence=0.9
            ),
        ])
        m = r._build_attribution_map(result)
        # "Yes." and "Yes!" normalize to the same key -> poisoned to ("", 0.0)
        assert m.get("yes") == ("", 0.0)

    def test_duplicate_keeps_higher_backend(self):
        r = SpeakerResolver(mode="off")
        result = _mk_result([
            QuoteAttribution(
                quote_text="Hi.", speaker="Al", start=0, end=0, confidence=0.5
            ),
            QuoteAttribution(
                quote_text="Hi.", speaker="Al", start=0, end=0, confidence=0.9
            ),
        ])
        m = r._build_attribution_map(result)
        assert m["hi"] == ("Al", 0.9)

    def test_normalize_for_match_strips_punct_and_quotes(self):
        n = SpeakerResolver._normalize_for_match
        assert n("“Hello, there!”") == "hello there"


class TestNormalizeForMatchEmpty:
    def test_empty_utterance_text_no_match(self):
        r = SpeakerResolver(mode="off")
        utt = Utterance(speaker="unknown", text="!!!", line_index=0)
        assert r._match_utterance(utt, {"hi": ("Al", 1.0)}) is None


# ---------------------------------------------------------------------------
# Alias discovery
# ---------------------------------------------------------------------------


class TestAliasHelpers:
    def test_strip_title(self):
        profile = get_profile("en")
        assert _strip_title("Dr. Merrin", profile) == "Merrin"
        assert _strip_title("Merrin", profile) == "Merrin"

    def test_collect_alias_candidates_honorific_and_the_x(self):
        casting = CastingTable()
        casting.cast("Alice", "af_heart")
        text = "Then Dr. Holmes spoke to the Captain across the room."
        cands = _collect_alias_candidates(text, casting, get_profile("en"))
        assert any("Holmes" in c for c in cands)

    def test_name_overlap_merge_title_vs_bare(self):
        casting = CastingTable()
        a = casting.cast("Dr. Merrin", "v1")
        b = casting.cast("Merrin", "v2")
        a.line_count = 2
        b.line_count = 10
        merges = _name_overlap_merges(casting, get_profile("en"))
        assert merges
        # target = most lines (Merrin), candidate = Dr. Merrin
        m = merges[0]
        assert m.speaker == "Merrin"
        assert m.candidate == "Dr. Merrin"
        assert m.source == "name-overlap"
        assert m.score == 1.0

    def test_name_overlap_different_titles_not_merged(self):
        casting = CastingTable()
        casting.cast("Mr. Holmes", "v1")
        casting.cast("Mrs. Holmes", "v2")
        merges = _name_overlap_merges(casting, get_profile("en"))
        assert merges == []


class TestSuggestAliases:
    def test_no_confirmed_speakers_returns_empty(self):
        casting = CastingTable()
        chapters = [Chapter(index=0, title="t", raw_text="Some prose.")]
        assert suggest_aliases(chapters, casting, use_booknlp=False) == []

    def test_co_occurrence_proposal(self):
        casting = CastingTable()
        casting.cast("Holmes", "v1")
        # "Dr. Holmes" descriptor co-occurs with confirmed "Holmes"... but that
        # normalizes to the same slot; use a distinct descriptor instead.
        casting.cast("Watson", "v2")
        text = (
            "Watson watched as the Captain entered. "
            "Watson nodded to the Captain again. "
            "Watson greeted the Captain warmly."
        )
        chapters = [Chapter(index=0, title="t", raw_text=text)]
        proposals = suggest_aliases(
            chapters, casting, use_booknlp=False, min_score=0.1
        )
        # "the Captain" should be proposed as co-occurring with Watson
        assert any(p.candidate == "the Captain" for p in proposals)

    def test_name_overlap_merge_surfaced(self):
        casting = CastingTable()
        a = casting.cast("Dr. Merrin", "v1")
        b = casting.cast("Merrin", "v2")
        a.line_count = 1
        b.line_count = 5
        chapters = [Chapter(index=0, title="t", raw_text="")]
        proposals = suggest_aliases(chapters, casting, use_booknlp=False)
        assert any(
            p.source == "name-overlap" and p.candidate == "Dr. Merrin"
            for p in proposals
        )

    def test_coref_corroboration_boosts_and_tags(self):
        casting = CastingTable()
        casting.cast("Watson", "v1")
        text = (
            "Watson saw Dr. Holmes. Watson spoke to Dr. Holmes. "
            "Watson waved at Dr. Holmes once more."
        )
        chapters = [Chapter(index=0, title="t", raw_text=text)]
        # adapter whose entities link surname "Holmes" and confirmed "Watson"
        result = BookNLPResult(
            entities=[
                Entity(name="Holmes", start=0, end=0),
                Entity(name="Watson", start=0, end=0),
            ],
            quotes=[],
            success=True,
        )
        adapter = _FakeAdapter(result)
        proposals = suggest_aliases(
            chapters, casting, adapter=adapter, use_booknlp=True, min_score=0.1
        )
        coref = [p for p in proposals if p.candidate == "Dr. Holmes"]
        assert coref
        assert coref[0].source == "coref"

    def test_blank_chapters_skipped(self):
        casting = CastingTable()
        casting.cast("Holmes", "v1")
        chapters = [Chapter(index=0, title="t", raw_text="   ")]
        # no text to scan, no name overlaps -> empty
        assert suggest_aliases(chapters, casting, use_booknlp=False) == []


class TestAliasProposalDataclass:
    def test_defaults(self):
        p = AliasProposal(
            candidate="the Doctor", speaker="Merrin", score=0.8, co_occurrences=4
        )
        assert p.source == "co-occurrence"
