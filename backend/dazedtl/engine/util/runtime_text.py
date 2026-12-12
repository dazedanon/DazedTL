"""Pure runtime-code protection and validation, shared by translation and review."""

import re
import unicodedata
from collections import Counter
from functools import cache

# ===== Placeholder Protection System =====
# Patterns to protect from translation (sound effects, control codes, etc.)
# A control code after its backslash run: a word with an optional [parameter],
# such as \C[2], \I[5] or \G, or one of the symbol codes, such as \{ or \!.
# The symbols that are a code by themselves after a backslash.
_SYMBOL_CODE = r'[{}.!|^><#$@,\-]'
CONTROL_CODE = (
    r'(?:[A-Za-z_][A-Za-z0-9_]*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?'
    r'|' + _SYMBOL_CODE + ')'
)
_GENERAL_CONTROL_PATTERN = r'[\\]+' + CONTROL_CODE
_ORPHAN_BACKSLASH_PATTERN = r'[\\]+(?=[^\W\d_])'

# Codes that name a game asset, such as a sound file, which the game finds
# by the name as the source spells it, whatever language it is in.
ASSET_PATTERNS = [
    r'\\SE\[[^\]]+\]',      # \SE[sound_effect_name]
    r'\\ME\[[^\]]+\]',      # \ME[music_effect_name]
    r'\\BGM\[[^\]]+\]',     # \BGM[background_music_name]
    r'\\BGS\[[^\]]+\]',     # \BGS[background_sound_name]
    r'_pum\[[^\]]+\]',      # _pum[name]
    r'\\VS\[[^\]]+\]',      # \VS[name]
]

PROTECTED_PATTERNS = [
    *ASSET_PATTERNS,
    # General RPG Maker/plugin controls. Preserve the full spelling, parameter,
    # slash count, and order rather than asking the model to reproduce them.
    _GENERAL_CONTROL_PATTERN,
    # A backslash before a non-ASCII word is not recognized as a control code,
    # but translating that word can turn it into one (``\ヘレン`` ->
    # ``\Helen``). Protect the slash run separately; restoring it for the game
    # leaves out the slash that draws nothing (_written_orphan_backslash).
    _ORPHAN_BACKSLASH_PATTERN,
]

_CONTROL_CODE_RE = re.compile(_GENERAL_CONTROL_PATTERN)
_ORPHAN_BACKSLASH_RE = re.compile(r'^[\\]+$')

# The placeholder protect_script_codes puts in a protected code's place.
_PLACEHOLDER = "__PROTECTED_{}__"
_PROTECTED_RE = re.compile('|'.join(f'({pattern})' for pattern in PROTECTED_PATTERNS))
# A protected code or the placeholder that holds its place in a request.
_PROTECTED_OR_PLACEHOLDER_RE = re.compile(
    _PLACEHOLDER.format(r"\d+") + "|" + _PROTECTED_RE.pattern
)

# Half-width kana letters, the half-width part of util/source_text LETTERS.
HALF_WIDTH_LETTERS = "\uff66-\uff9d"
# Half-width text the model reads better full-width: a word of two or more
# half-width kana letters with their voicing marks, and the sentence
# punctuation ｡｢｣､, which the quote conversion reads full-width. A lone
# half-width kana or mark and the middle dot ･ stay as the game wrote them:
# they are more often part of a kaomoji, such as the ﾉ, ﾟ and ･ of
# (ﾉﾟ∀ﾟ)ﾉ or (･ω･), and NFKC turns a lone ﾟ into a combining mark, which a
# model gives back and the game then shows mangled.
_HALF_WIDTH_TEXT_RE = re.compile(
    rf"[\uff61-\uff64]+|(?:[{HALF_WIDTH_LETTERS}][\uff9e\uff9f]*){{2,}}"
)


def _escaped_orphan_backslash(code):
    """An odd slash run made even, as Guided restored a stray one until
    2026-12, which RPG Maker draws as a backslash: the form values cached
    or accepted before then may hold."""
    value = str(code)
    if _ORPHAN_BACKSLASH_RE.fullmatch(value) and len(value) % 2:
        return value + "\\"
    return value


def _written_orphan_backslash(code):
    """A stray slash run as a game whose text reads backslash codes gets it
    in a translation: an odd run without its last slash, which starts an
    escape that draws nothing before text no code names (MV/MZ
    ``obtainEscapeCode``), so the translation draws the backslashes the
    source drew, one for each pair, and reads no code where it read none."""
    value = str(code)
    if _ORPHAN_BACKSLASH_RE.fullmatch(value) and len(value) % 2:
        return value[:-1]
    return value


# A code without an argument that ends *text*, such as ``\fb``: its odd
# slash run and letters. MV/MZ read every letter after the slash as the
# code's, so a word written right after it would join it.
_OPEN_CODE_END_RE = re.compile(r"(?<![\\])([\\]+)[A-Za-z]+$")


def _joined(before, written, after):
    """*written*, a stray slash run as the game gets it, between the text
    *before* and *after* it: a space in place of nothing where a word would
    join a code without an argument before it, as ``\\fbKanade`` reads one
    code where ``\\fb\\カナデ`` read ``\\fb`` and a name."""
    code = _OPEN_CODE_END_RE.search(before)
    if (
        not written
        and code
        and len(code.group(1)) % 2
        and re.match(r"[A-Za-z]", after)
    ):
        return " "
    return written


def extract_control_codes(text):
    """Return runtime control tokens in source order."""
    if not isinstance(text, str) or not text:
        return []
    return _CONTROL_CODE_RE.findall(text)


def without_protected_codes(text):
    """Return text without the codes protect_script_codes protects, or the
    placeholders a protected request holds in their place."""
    return _PROTECTED_OR_PLACEHOLDER_RE.sub("", str(text))


def split_protected_codes(text):
    """Return text split around the codes protect_script_codes protects: the
    text between them at even indexes, each code at the odd index after it."""
    text = str(text)
    parts, start = [], 0
    for match in _PROTECTED_RE.finditer(text):
        parts += [text[start:match.start()], match.group()]
        start = match.end()
    return parts + [text[start:]]


def without_control_codes(text):
    """Return text without its runtime control tokens and their arguments,
    such as a font name in ``\\fn[和風]``, which translation leaves alone."""
    return _CONTROL_CODE_RE.sub("", str(text))


# The codes validate_control_codes keeps: every control code and the asset
# codes without a backslash, such as ``_pum[...]``.
_CHECKED_CODE_RE = re.compile('|'.join([_GENERAL_CONTROL_PATTERN, *ASSET_PATTERNS]))

# RPG Maker's numbered placeholders, as in a system term's "%1を手に入れた！"
# or MZ's "%1の%2が上がった！", which the game fills with a value or a
# battler's name. A percent sign after a number is a percentage, as in
# "10%2回", so the number and its sign are read first and left out.
_FORMAT_PLACEHOLDER_RE = re.compile(r"\d+%|(%\d+)")


def _format_placeholders(text):
    """The numbered placeholders *text* holds, counted."""
    return Counter(
        found for found in _FORMAT_PLACEHOLDER_RE.findall(str(text)) if found
    )


def _orphan_forms(code, codes):
    """The spellings an orphan slash run *code* may have in a translation,
    most specific first: the escaped form Guided wrote before 2026-12
    (_escaped_orphan_backslash) and the run as the source spells it. In a
    game whose text reads backslash codes (*codes*), also the run as the
    game gets it (_written_orphan_backslash), without the slash that draws
    nothing, so a run of one may be left out: an empty form. Elsewhere every
    slash is text the translation keeps."""
    forms = [_escaped_orphan_backslash(code), code]
    if codes:
        forms.append(_written_orphan_backslash(code))
    return list(dict.fromkeys(forms))


def _mask_mapped_control_codes(text, replacements, codes=True):
    """*text* with its restored placeholder codes masked, regardless of their
    translated order, and which of them it lacks (_mapped_codes)."""
    masked, missing, _strays = _mapped_codes(text, replacements, codes)
    return masked, missing


def _mapped_codes(text, replacements, codes):
    """*text* with its restored placeholder codes masked, regardless of their
    translated order, which of them it lacks, and where each orphan slash
    run was matched, as (start, end, code). Real codes are masked first, then
    orphan slash runs, longest first, in what is left, so an orphan never
    takes a real code's slash (_orphan_forms says which spellings of an
    orphan count, by *codes*); orphans of more than one spelling are matched
    in source order (_aligned_strays). An orphan is matched only as a whole slash
    run that starts no symbol code, and, where it may be left out, no code
    with an argument, so a code the translation adds, such as ``\\.`` or
    ``\\I[5]``, is still counted as an extra code; where it is text, a word
    with a bracket after it may follow it, as in a path."""
    masked = str(text)
    missing = []
    strays = []

    # Match exact restored codes before using the generic parser. This matters
    # for unparameterized codes such as ``\vc``: once restored before English
    # text, ``\vcThat's`` would otherwise be greedily parsed as ``\vcThat``.
    # Search from the beginning for each occurrence so normal translation word
    # order may move standalone values/icons without making them look missing.
    mapped = [str(code) for code in replacements.values()]
    orphans = sorted(
        (code for code in mapped if _ORPHAN_BACKSLASH_RE.fullmatch(code)),
        key=len,
        reverse=True,
    )
    for code in [code for code in mapped if _CHECKED_CODE_RE.fullmatch(code)]:
        index = masked.find(code)
        if index < 0:
            missing.append(code)
            continue
        masked = masked[:index] + (" " * len(code)) + masked[index + len(code):]
    after = rf"[\\]|{_SYMBOL_CODE}" + (r"|[A-Za-z_][A-Za-z0-9_]*\[" if codes else "")
    ordered = [code for code in mapped if _ORPHAN_BACKSLASH_RE.fullmatch(code)]
    aligned = (
        _aligned_strays(masked, ordered, codes, after)
        if len(set(ordered)) > 1
        else None
    )
    for start, end, code in aligned or ():
        masked = masked[:start] + (" " * (end - start)) + masked[end:]
        strays.append((start, end, code))
    for code in [] if aligned is not None else orphans:
        forms = _orphan_forms(code, codes)
        # A run before a letter first, in any spelling: one left over there
        # reads as a code, where a drawn backslash before a space or mark
        # does not. An orphan that may be left out takes no other run, which
        # is the source's own drawn backslash, as in ``\\ヘレン\\\\``.
        match = next(
            (
                found
                for ahead in ("(?=[A-Za-z_])", *[""] * ("" not in forms))
                for form in forms
                if form
                and (
                    found := re.search(
                        rf"(?<![\\]){re.escape(form)}(?!{after}){ahead}", masked
                    )
                )
            ),
            None,
        )
        if match:
            start, end = match.span()
            masked = masked[:start] + (" " * (end - start)) + masked[end:]
            strays.append((start, end, code))
        elif "" not in forms:
            missing.append(code)

    return masked, missing, strays


def _aligned_strays(masked, orphans, codes, after):
    """Each of *orphans*, a line's orphan slash runs in source order, matched
    to a whole slash run of *masked* in the same order, as (start, end,
    code), or None when one that must come back finds none. One orphan's
    other spelling can be another's own, as Guided's escaped ``\\\\`` of a
    ``\\`` is a drawn ``\\\\``, so the runs are matched as a whole: fewest
    orphans missing, then fewest runs left over before a letter, where they
    read as codes, then most orphans in their own spelling."""
    runs = [
        match.span()
        for match in re.finditer(rf"(?<![\\])[\\]+(?!{after})", masked)
    ]
    forms = [_orphan_forms(code, codes) for code in orphans]
    # Whether each run is before a letter, and how many such runs start at
    # each index or after it.
    coded = [bool(re.match(r"[A-Za-z_]", masked[end:end + 1])) for _start, end in runs]
    later = [sum(coded[index:]) for index in range(len(runs) + 1)]

    @cache
    def best(orphan, run):
        if orphan == len(orphans):
            return (0, later[run], 0), ()
        cost, rest = best(orphan + 1, run)
        options = [((cost[0] + ("" not in forms[orphan]), *cost[1:]), rest)]
        for index in range(run, len(runs)):
            start, end = runs[index]
            spelled = masked[start:end]
            # As _mapped_codes matches one: an orphan that may be left out
            # takes only a run before a letter.
            if spelled in forms[orphan] and (coded[index] or "" not in forms[orphan]):
                cost, rest = best(orphan + 1, index + 1)
                options.append(
                    (
                        (
                            cost[0],
                            cost[1] + later[run] - later[index],
                            cost[2] + (spelled != orphans[orphan]),
                        ),
                        ((start, end, orphans[orphan]), *rest),
                    )
                )
        return min(options, key=lambda option: option[0])

    cost, matched = best(0, 0)
    return None if cost[0] else list(matched)


_FORMAT_SCOPE_RE = re.compile(r"\\(?:[cC]\[[^\]]+\]|[{}><])")


def _format_scope_signature(text):
    """Return structural open/close order for known stateful formatting codes."""
    signatures = {"color": [], "font": [], "speed": []}
    for code in _FORMAT_SCOPE_RE.findall(str(text)):
        lowered = code.lower()
        if lowered.startswith(r"\c["):
            parameter = code[3:-1].strip()
            signatures["color"].append("close" if parameter == "0" else "open")
        elif code == r"\{":
            signatures["font"].append("open")
        elif code == r"\}":
            signatures["font"].append("close")
        elif code == r"\>":
            signatures["speed"].append("open")
        elif code == r"\<":
            signatures["speed"].append("close")
    return signatures


def validate_control_codes(
    original_items, translated_items, replacements_by_line=None, codes=True
):
    """Require exact control tokens while allowing translation-driven movement.

    ``replacements_by_line`` is the per-line placeholder mapping produced by
    :func:`protect_script_codes`. Known restored codes are matched exactly and
    masked before the generic control-code regex runs. This avoids treating
    adjacent English letters as part of an unparameterized code name. Token
    spelling, parameters, and counts remain strict, while standalone tokens may
    move with translated grammar. Known formatting scopes must retain their
    open/close structure, and every numbered placeholder the source holds,
    such as a system term's ``%1``, is kept (_format_placeholders). *codes*
    says whether the game's text reads backslash codes, which decides
    whether an orphan slash run's silent last slash may be left out
    (_orphan_forms); Guided translates RPG Maker games only, whose text
    does.
    """
    originals = original_items if isinstance(original_items, list) else [original_items]
    translations = translated_items if isinstance(translated_items, list) else [translated_items]
    if len(originals) != len(translations):
        return False, [f"line count differs ({len(originals)} source, {len(translations)} translated)"]

    errors = []
    for index, (original, translated) in enumerate(zip(originals, translations), start=1):
        replacements = (
            replacements_by_line.get(index - 1, {})
            if replacements_by_line
            else {}
        )
        source_text, source_mapping_missing = _mask_mapped_control_codes(
            original, replacements, codes
        )
        target_text, target_mapping_missing = _mask_mapped_control_codes(
            translated, replacements, codes
        )
        source_sequence = _CHECKED_CODE_RE.findall(source_text)
        target_sequence = _CHECKED_CODE_RE.findall(target_text)

        if source_mapping_missing:
            errors.append(
                f"Line{index}: protected-code mapping absent from source "
                f"{source_mapping_missing}"
            )
            continue
        if target_mapping_missing:
            errors.append(
                f"Line{index}: missing protected codes {target_mapping_missing}"
            )
            continue

        source_codes = Counter(source_sequence)
        target_codes = Counter(target_sequence)
        if source_codes != target_codes:
            missing = list((source_codes - target_codes).elements())
            extra = list((target_codes - source_codes).elements())
            details = []
            if missing:
                details.append(f"missing {missing}")
            if extra:
                details.append(f"extra/altered {extra}")
            errors.append(f"Line{index}: " + "; ".join(details))
            continue

        # A placeholder the translation drops leaves the game's message
        # without its value. One it adds is let be: a fix may give an MZ
        # message the %1 MV left out (util/qa/fitting _adds_only_battler_name).
        dropped = _format_placeholders(original) - _format_placeholders(translated)
        if dropped:
            errors.append(f"Line{index}: missing {list(dropped.elements())}")
            continue

        source_scopes = _format_scope_signature(original)
        target_scopes = _format_scope_signature(translated)
        changed_scopes = [
            name for name in source_scopes
            if source_scopes[name] != target_scopes[name]
        ]
        if changed_scopes:
            errors.append(
                f"Line{index}: formatting scope order changed for "
                + ", ".join(changed_scopes)
            )
    return not errors, errors


def validate_unmasked_control_codes(source, translated, codes):
    """validate_control_codes for one line its request sent with its codes
    as the source holds them, unmasked, as Assistant-led sends them.

    Every code comes back as the source spells it, in count and argument,
    as Guided restores each from its placeholder: a font, face or picture
    name such as ``\\fn[和風]`` and an asset code such as ``\\SE[タイプライター]``
    or ``_pum[名前]`` alike. Only a ruby (util/source_text RUBY), which Guided
    sends as its base, may be translated or left out, and, in a game whose
    text reads backslash codes (*codes*), the silent slash of a stray one
    before text no code names, such as the slash of ``\\カナデ`` in MV/MZ,
    which draws nothing (_orphan_forms).
    """
    from util.source_text import RUBY

    source, translated = str(source), str(translated)
    rubies = len(RUBY.findall(source))
    if rubies:
        # A space, so the codes on either side stay apart; a ruby the
        # translation adds is an extra code.
        source = RUBY.sub(" ", source)
        translated = RUBY.sub(" ", translated, count=rubies)
    held = split_protected_codes(source)[1::2]
    return validate_control_codes(
        source,
        translated,
        {0: {_PLACEHOLDER.format(index): code for index, code in enumerate(held)}},
        codes,
    )


def added_control_codes(source, translated):
    """The control codes *translated* holds of a spelling *source* lacks, in
    order, read as validate_unmasked_control_codes reads a game's text that
    reads backslash codes: the source's own codes are masked first, so
    ``\\vcThat`` after a source's ``\\vc`` adds nothing. A typed ``\\n``
    before a word, as in ``\\nWhat``, is such a code, which the game reads
    as a code and leaves out with its word. Another copy of a code the
    source holds, such as a row-start ``\\>`` repeated on a wrapped row, is
    no added code."""
    source, translated = str(source), str(translated)
    held = split_protected_codes(source)[1::2]
    masked, _missing = _mask_mapped_control_codes(
        translated, dict(enumerate(held)), True
    )
    return [code for code in _CHECKED_CODE_RE.findall(masked) if code not in held]


def protect_script_codes(text):
    """
    Replace script codes (like \\SE[タイプライター]) with unique placeholders before translation.
    Returns: (protected_text, replacements_dict)
    """
    if not text or not isinstance(text, str):
        return text, {}

    # Normalize curly/smart quotes to ASCII equivalents BEFORE building the JSON
    # payload.  When these characters appear inside a JSON string value the AI
    # tends to treat them as regular ASCII double-quotes, which makes the value
    # appear empty (e.g. `"スキルを"リセットする` → AI sees empty + stray text).
    # This mirrors the identical normalization already applied to the AI's OUTPUT
    # inside extractTranslation's translation_table.
    quote_norm_table = str.maketrans({
        '\u201C': "'",  # " left double quotation mark
        '\u201D': "'",  # " right double quotation mark
        '\uFF02': "'",  # ＂ fullwidth quotation mark
        '\u2018': "'",  # ' left single quotation mark
        '\u2019': "'",  # ' right single quotation mark
        '\u201B': "'",  # ‛ single high-reversed-9 quotation mark
        '\u02BC': "'",  # ʼ modifier letter apostrophe
        '\uFF07': "'",  # ＇ fullwidth apostrophe
    })
    text = text.translate(quote_norm_table)

    # Convert half-width katakana words to full-width katakana so the AI
    # recognises them as Japanese text and translates them correctly.
    # NFKC is applied only to matched half-width spans (_HALF_WIDTH_TEXT_RE)
    # to avoid altering intentional fullwidth Latin/digit characters or a
    # kaomoji elsewhere in the string.
    text = _HALF_WIDTH_TEXT_RE.sub(lambda m: unicodedata.normalize('NFKC', m.group(0)), text)

    replacements = {}
    protected_text = text
    counter = 0

    def replace_match(match):
        nonlocal counter
        original = match.group(0)
        # Create a unique placeholder that won't be translated
        placeholder = _PLACEHOLDER.format(counter)
        replacements[placeholder] = original
        counter += 1
        return placeholder

    protected_text = _PROTECTED_RE.sub(replace_match, protected_text)

    return protected_text, replacements


def restore_script_codes(text, replacements, as_written=False):
    """
    Restore protected script codes from placeholders after translation.

    When ``as_written`` is true, each stray slash run is restored as the game
    gets it (_written_orphan_backslash), after the other codes: an odd run
    loses the slash that draws nothing, so translated ASCII text after it
    never becomes a new RPG Maker control code (_joined) and the game draws
    no backslash the source did not.
    """
    if not text or not replacements:
        return text

    if isinstance(text, str):
        result = text
        strays = []
        for placeholder, original in replacements.items():
            if as_written and _ORPHAN_BACKSLASH_RE.fullmatch(str(original)):
                strays.append((placeholder, _written_orphan_backslash(original)))
                continue
            result = result.replace(placeholder, original)
        for placeholder, written in strays:
            result = re.sub(
                re.escape(placeholder),
                lambda match, written=written: _joined(
                    match.string[: match.start()], written, match.string[match.end() :]
                ),
                result,
            )
        return result
    elif isinstance(text, list):
        return [
            restore_script_codes(
                item,
                replacements,
                as_written=as_written,
            )
            for item in text
        ]
    else:
        return text


def written_orphan_backslashes(source, translated):
    """*translated*, a translation of *source* for a game whose text reads
    backslash codes, with each stray slash run *source* holds before text no
    code names, such as the slash of ``\\ヘレン``, written as the game gets it
    (_written_orphan_backslash) in whichever spelling the code check
    matched it (_orphan_forms): ``\\Helen`` and Guided's older ``\\\\Helen``
    are written ``Helen``, which the game draws as the source drew its name,
    where ``\\Helen`` reads an unknown code that swallows the name and
    ``\\\\Helen`` draws a backslash. A code the source holds and any code with
    an argument, such as a translated ruby, are left alone, and a line given
    back as its source stays as it is."""
    source, translated = str(source), str(translated)
    held = split_protected_codes(source)[1::2]
    if translated == source or not any(
        _ORPHAN_BACKSLASH_RE.fullmatch(code) for code in held
    ):
        return translated
    _masked, _missing, strays = _mapped_codes(translated, dict(enumerate(held)), True)
    # Front to back, so each run is joined to the text before it as written.
    parts, position = [], 0
    for start, end, code in sorted(strays):
        parts.append(translated[position:start])
        parts.append(
            _joined(
                "".join(parts), _written_orphan_backslash(code), translated[end:]
            )
        )
        position = end
    return "".join(parts) + translated[position:]


def _reprotect_cached_codes(text, replacements):
    """Reapply known placeholders before validating a restored cache value."""
    protected = str(text)
    for placeholder, original in replacements.items():
        code = str(original)
        cached_code = _escaped_orphan_backslash(code)
        index = protected.find(cached_code)
        if index < 0 and cached_code != code:
            cached_code = code
            index = protected.find(cached_code)
        if index < 0:
            continue
        end = index + len(cached_code)
        protected = protected[:index] + placeholder + protected[end:]
    return protected
