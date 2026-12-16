"""The supported preferences contract, independent of legacy engine settings."""

import math
from copy import deepcopy
from typing import cast

from . import effort

DEFAULT_ENTRIES_PER_REQUEST = 50
DEFAULT_OUTPUT_TOKENS = 32_768
# The default Batch input-token allowance for new OpenAI runs, which a
# connection or model can override in batchInputTokens. It leaves 20% headroom
# below the 500k Tier 1 Batch queue limit published for GPT-5.5 Pro
# (https://developers.openai.com/api/docs/models/gpt-5.5-pro), which is lower
# than the published GPT-6 Astra and GPT-6 Luna limits. It is a conservative
# fallback, not an account quota: older models can have lower limits, GPT-6.1
# Sol's public page does not list its Batch limit, other pending jobs share the
# queue, and account usage outside the tracked Guided runs still needs headroom
# because the local estimate is not a provider quota lookup. The frozen value
# becomes the Guided Batch window's combined active-token allowance, which
# clarification batches reserve from before they record submission intent.
# Older runs keep their native default or saved sequential limit.
DEFAULT_BATCH_INPUT_TOKENS = 400_000
# The request policies below are frozen into each new API run before it is
# estimated, so a policy joins the estimate's identity and applies to Live and
# Batch alike. A run frozen without one keeps its original parameters, parser
# behavior and request identities. The event policies are implemented by the
# engine's modules/rpgmakermvmz.py, which holds each one's full rule.
# The native engine's implicit temperature, frequency penalty and reasoning
# effort are omitted (compatibility/request_parameters), since model
# preferences expose no override for the first two; the provider's defaults
# apply, without guessing a model's capabilities. The thinking effort a user
# chooses per model is frozen beside it as `thinkingEffort`, only while the
# model takes that level (settings/effort), with the provider's model-list
# record (`thinkingEffortListed`) where that decides it, and written in after
# the omission; a run frozen without it sends no effort.
GENERATION_PARAMETERS = "provider-defaults-v1"
# Built-in menu choices are requested only on the first event pass, keeping
# their scene context, so the write pass cannot queue a duplicate during
# preparation or consume and retry a rejected choice again.
CHOICE_COLLECTION = "event-choices-once-v1"
# Already-translated code 101 nameplates still give dialogue context, unnamed
# messages clear the preceding speaker, and an implicit [Name] nameplate must
# pass short-name plausibility checks, so bracketed tutorial prose gets normal
# text instructions. Adjacent text with its own retained original stays a
# separate translation unit.
SPEAKER_CONTEXT = "event-speaker-context-v1"
# A nameplate sharing its line with the text, such as 【Name】：text or
# Name「text, is sent only as the [Speaker]: prefix, so the model does not
# write it into the message a second time.
SAME_LINE_SPEAKERS = "event-same-line-speakers-v1"
# The speaker step's scan collects every name the game marks, in 【】, the
# name box or a plugin's name, that holds source text, and checks only a name
# a row's shape suggests (engine util/speakers MessageSpeakers.guessed) with
# plausible_speaker, so 【スライム？】 or a name box reading ボブ！ is translated
# with the other names, where a run frozen without it checked every name and
# a Batch kept those in Japanese, Needs review with nothing for Translate to
# send.
MARKED_NAMES = "marked-names-v1"
# A name box with more of its name beside its 【】, such as
# 【極光剣】ゾルディアク, is one name (engine util/speakers name_box_name):
# the speaker step collects it whole, a run sends it whole and writes its
# translation over all of it, with every word of the reply. A run frozen
# without it sends what the 【】 hold and writes it back inside them, leaving
# ゾルディアク in Japanese, Needs review with nothing for Translate to send.
NAME_BOX_TITLES = "name-box-titles-v1"
# A line holding a plugin's \m[N]\z[N] codes is a nameplate only when a name
# comes before them. A message opening with the codes, as in
# \m[2]\z[1454]あら…, read as an empty nameplate, so its first line was never
# sent and stayed in Japanese however often the run was retried.
CODE_NAMEPLATES = "event-code-nameplates-v1"
# A message's or scrolling text's text whose first row keeps a translation's
# source ends with that translation's rows (engine util/rpgmaker_blocks
# `owned`): before the next translation, after the rows its writer recorded,
# and before any row holding Japanese that source doesn't,
# the game's own, left untranslated after it, such as the speech after a name
# an earlier run translated alone with First-line names on, or whose request
# was refused. Those rows are sent and written as texts of their own. A run
# frozen without it sends the first row's source alone for them and writes
# its translation over them all, emptying them, as it did when approved.
LEFT_ROWS = "event-left-rows-v7"
# Each left-rows policy a saved run may hold, by the engine level it enables:
# v7 reads a row only its shape marks as a speaker, a short row before
# speech with First-line names on, a row between colour codes or one ending
# in ：, as one only when the speaker step can resolve it (engine
# util/speakers `inferred_name`), as a translation file lists it, so
# narration before a quote, a question before its note, such as
# お風呂で体の汚れを落としますか？, a coloured notice or a name such as スライム？
# is sent as text, where v6 sent it to the speaker step, which never
# collects it, and a Batch kept it in Japanese, Needs review with nothing for
# Translate to send;
# v6 reads every text of a message or scrolling text, its rows, its source,
# its speakers and whether it is sent, its skip check's included, from the
# one split a translation file lists them by (engine util/rpgmaker_blocks
# `sent_texts`), and keeps each text a writer laid one source over its own
# before writing it, so a run with Skip already translated text off reads a
# translation's speakers a row at a time, never sending a quest name on its
# second line, such as "\n【柚月の心残り】の\n…", to the speaker step and
# dropping it from the text, reads a translated name before speech by the
# speech's Japanese, and no longer sends the English of a row after a blank
# first row, such as one opening with \SE[1], as its text and keeps it as its
# source;
# v5 sends such a translation a text each wherever a translation file lists
# its texts apart, such as a name on a row of its own and its speech with
# First-line names on, and reads a short row before speech as its speaker
# only from one row, as that file does, never from a source of several
# lines, so a run with Skip already translated text off no longer sends the
# speech to the speaker step as a name and its English as the text, leaving
# its Japanese no row's source;
# v4 sends a translation laid over its rows one by one, as Assistant-led's
# writer lays a message, a text each where a row of it opens a text of its
# own, such as with \SE[1], each with its own Japanese, as a translation file
# lists them (engine util/rpgmaker_blocks `keep_sent_sources`), and joins a
# text over every row it was written over, one a fit opened with a code
# included, so a run with Skip already translated text off no longer writes
# the whole translation over the rows before such a row and sends that row's
# English as a text of its own, showing its text twice;
# v3 records on each text it writes the rows it laid it over (engine
# util/rpgmaker_blocks `record_rows`), by which later runs read them, so one
# with Skip already translated text off no longer empties a row of scrolling
# text after a name a run translated alone, such as 「……」, which scrolling
# text's shape can't tell from the name's; v2 also ends a message's
# translation after the rows its source has lines for, so a row after a name
# translated alone that holds no Japanese, such as …… or speech in English,
# is the game's own, and a run with Skip already translated text off, which
# sends that name's source again, no longer writes its translation over that
# row, emptying it; v1 reads every row up to the next translation as that
# translation's.
LEFT_ROWS_LEVELS = {
    "event-left-rows-v1": 1,
    "event-left-rows-v2": 2,
    "event-left-rows-v3": 3,
    "event-left-rows-v4": 4,
    "event-left-rows-v5": 5,
    "event-left-rows-v6": 6,
    LEFT_ROWS: 7,
}
# Small RPG Maker event pages of one file share a request, each page labelled,
# because each request otherwise repeats the full system prompt: a 970-map
# game's Maps & events estimate fell from 4,089 to 2,173 requests and from
# 23.5 to 14.0 million input tokens. A page of more than SHARED_LINES
# (util/request_packing.py) message boxes and choices keeps a request of its
# own, so no other scene's speakers or subjects bleed into it, and its choice
# menus join that request in play order when the page fits one request. A
# packed reply of the wrong length writes none of its pages, which stay
# untranslated for a retry.
PAGE_PACKING = "event-pages-v1"
# Stretches left between translations an earlier run saved share requests up to
# the request size, each labelled with the lines before it and their earlier
# translations, so scattered leftovers do not each pay for a full prompt. Runs
# frozen without it, and a call with one stretch, send each stretch with its
# preceding source.
REUSE_STRETCHES = "shared-stretches-v1"
# Every stretch after the start of a call is labelled with the lines just
# before it and their earlier translations, under a heading naming the run's
# target (engine util/request_packing call_stretches), also when it is the
# request's only stretch, so a rerun resending one stretch of a partly reused
# scene continues the English around it; a stretch at the call's start keeps
# the call's own history, and a call's history that is a list keeps its
# source before the quoted lines. Runs frozen without it label only a request's
# several stretches, and send a lone one with no line before it when the
# call's history is no list, as MV/MZ dialogue's is not.
STRETCH_NEIGHBOURS = "stretch-neighbours-v1"
# A Batch's grouped map display names are identified by the maps they name, as
# a Live run identifies each map's name, and each translation is saved under
# every one of those maps, so either run reuses the other's whichever map a
# selection starts at; a name an older run saved under the first map is reused
# too. Runs frozen without it keep the first map's identities, so their Batch
# consume rebuilds the requests it collected.
MAP_NAME_IDENTITIES = "map-name-identities-v1"
# A skill's battle messages carry a note naming the actors that learn it and
# the enemies whose actions use it, and those names bring their glossary
# entries, so the model can choose pronouns for the battler. A skill granted
# any other way, such as by a plugin, has no users and its battler stays
# gender neutral, as does a state message's (engine util/battle_users).
# Assistant-led runs freeze it too, for their units holding a skill's battle
# message (translation/skill_users).
BATTLE_MESSAGE_USERS = "battle-message-users-v2"
# RPG Maker MV/MZ text still to translate is what engine util/source_text
# reads as Japanese, the rule Guided's line counts share, and finished labels
# and map names are not sent again. A run frozen without it reads Japanese by
# LANGREGEX and sends map names and labels on every pass.
SOURCE_TEXT = "source-letters-v4"
# Each source-text policy a saved run may hold, by the engine level it
# enables: v4 reads a value that keeps no source of its own against the
# game's original files, staged in the run's folder, so a Chinese plugin
# command argument, script string or label reads translated and a name
# translated before it kept a source keeps the original's; v3 reads a value
# for the run's language pair, so a Chinese
# translation's hanzi read translated and only its kana left; v2 reads a
# value against the Japanese it was translated from, so a lone kana or mark
# the source holds, such as a kaomoji's ﾉ, reads translated, and the run
# reuses no saved line that rule reads as left; v1 reads every Japanese
# letter as left.
SOURCE_TEXT_LEVELS = {
    "source-letters-v1": 1,
    "source-letters-v2": 2,
    "source-letters-v3": 3,
    SOURCE_TEXT: 4,
}
# A translation's short-output check measures its text without the codes,
# placeholders and protected tokens around it (engine util/translation
# content_text), so a reply or saved line collapsed to its codes and a mark,
# such as \c[2].\c[0], fails and is sent again. A run frozen without it
# measures the whole line, codes included, so a run approved before reuses
# every saved line its estimate counted.
SHORT_OUTPUTS = "short-outputs-v1"
# RPG Maker MV/MZ's LL_GalgeChoiceWindow (code 357) and
# LL_GalgeChoiceWindowMV (code 356) message and choices are sent on the
# first event pass alone, so text a failed reply kept is not sent and paid
# for again on the write pass. A run frozen without it sends them on both
# passes, as it did when approved.
GALGE_CHOICES = "galge-choices-once-v1"
# LL_GalgeChoiceWindowMV (code 356) commands are read as the game reads them,
# by the plugin's own argument (engine rpgmakermvmz _galge_mv_command), and
# its choices are sent with the question their menu shows. A run frozen
# without it sends the rest of the command after its subcommand and the
# question of the last Galge message translated on the page, as it did when
# approved.
GALGE_ARGUMENTS = "galge-arguments-v1"
# RPG Maker MV/MZ's plugin command text (code 357), such as a status
# picture's rows, is sent on the rows the game draws it on (engine
# rpgmakermvmz PLUGIN_BREAKS). A run frozen without it sends the text on one
# row, its line breaks as spaces, as it did when approved.
PLUGIN_BREAKS = "plugin-breaks-v1"
# RPG Maker MV/MZ's System.json currency unit, drawn after every amount of
# money, and the variable names the game's plugins draw, such as
# LL_VariableWindow's label (engine util/rpgmaker_variable_names), are
# translated with the other menu terms; the run freezes those variables' ids
# in its policy (compatibility/manual freeze_game_facts), as its worker holds
# no plugin or event file. A run frozen without it leaves both as they were.
SYSTEM_TEXT = "system-text-v1"
# Each battle-message-users policy a saved run may hold, by the parser level it
# enables: v2 also treats a party of one actor as that actor.
BATTLE_MESSAGE_USERS_LEVELS = {
    "battle-message-users-v1": 1,
    BATTLE_MESSAGE_USERS: 2,
}
# The policies above that every new run freezes, by plan key, in its Guided
# settings and its request policy alike (settings/store).
FROZEN_POLICIES = {
    "choiceCollection": CHOICE_COLLECTION,
    "speakerContext": SPEAKER_CONTEXT,
    "sameLineSpeakers": SAME_LINE_SPEAKERS,
    "markedNames": MARKED_NAMES,
    "nameBoxTitles": NAME_BOX_TITLES,
    "codeNameplates": CODE_NAMEPLATES,
    "leftRows": LEFT_ROWS,
    "pagePacking": PAGE_PACKING,
    "reuseStretches": REUSE_STRETCHES,
    "stretchNeighbours": STRETCH_NEIGHBOURS,
    "mapNameIdentities": MAP_NAME_IDENTITIES,
    "battleMessageUsers": BATTLE_MESSAGE_USERS,
    "sourceText": SOURCE_TEXT,
    "shortOutputs": SHORT_OUTPUTS,
    "galgeChoices": GALGE_CHOICES,
    "galgeArguments": GALGE_ARGUMENTS,
    "pluginBreaks": PLUGIN_BREAKS,
    "systemText": SYSTEM_TEXT,
}
# A reply's lines have the small kana a model leaves in a line holding no
# other Japanese written as Latin letters (engine util/target_text
# stranded_kana), so a moan such as milk゛ぅぅぅ♡ is accepted as milk゛uuu♡
# without another request. A run frozen without it keeps them, as it did
# when approved, so its lines are written by one rule from start to end.
SMALL_KANA = "small-kana-v1"
# A provider error every later request would get too stops a Guided run with
# one message (compatibility/run_stops): the same HTTP 400, 401, 403, 404 or
# 422 error on 3 requests in a row, across the run's workers, but for prompts
# a safety system flagged, or one refusal of the run's thinking effort. Such
# an error is not sent again, and the run takes no further file. A run frozen
# without it retries every failed request and fails only the file, as it did
# when approved.
RUN_STOPS = "repeated-errors-v1"
# A failed Guided Live request is sent again, alone, only when no try of it
# may have been billed and another may pass (compatibility/transmission
# resendable), and the SDKs send nothing again themselves
# (compatibility/resends). A request any try of which may have been billed,
# such as one a gateway timed out, is not sent again and reads uncertain. A
# run frozen without it sends every failed call again whole, each try up to
# three times in the SDK, as it did when approved.
RESENDS = "unprocessed-only-v1"
# A run records, beside each request, the place in its file of every line the
# request holds (engine util/line_places; compatibility/run_evidence), so
# Lines can say of each line a request left why it was left
# (compatibility/line_record). No request holds a place. A run frozen without
# it records none from start to end, resumed after an update too, and Lines
# says what its requests left of each file as a whole.
LINE_NAMES = "line-names-v1"
# A run reads a line the user edited by hand as finished, whatever source
# text they left in it, from the edits staged in its folder
# (compatibility/manual stage_sources; engine util/source_text keep_staged),
# so it sends none of them. A run frozen without it stages and reads none, so
# it sends what it was approved to send.
HAND_EDITS = "hand-edits-v1"
# The policies every new run freezes in its request policy alone, unlike
# FROZEN_POLICIES, so an update that brings one in leaves an estimate, which
# its Guided settings identify, current. They shape how a reply or a
# provider's error is read or what the run records beside a request, never
# what a request holds or an estimate counts; handEdits changes requests
# only for a game edited by hand, and an edit outdates the estimates of its
# file by changing the file.
REPLY_POLICIES = {
    "smallKana": SMALL_KANA,
    "runStops": RUN_STOPS,
    "resends": RESENDS,
    "lineNames": LINE_NAMES,
    "handEdits": HAND_EDITS,
}

DEFAULT_OPTIONS = {
    "entriesPerRequest": None,
    "batchInputTokens": None,
    "pricing": "automatic",
    "inputRate": None,
    "outputRate": None,
}


def batch_input_tokens(value):
    if value is not None and (
        type(value) is not int or not 1 <= value <= 9_007_199_254_740_991
    ):
        raise ValueError(
            "Batch token allowance must be a positive whole number of input tokens."
        )
    return value


def output_tokens(value):
    if value is not None and (
        type(value) is not int or not 1 <= value <= 9_007_199_254_740_991
    ):
        raise ValueError("The output token allowance must be a positive whole number.")
    return value


def output_allowance(value=None, *limits):
    return min(
        [
            output_tokens(value) or DEFAULT_OUTPUT_TOKENS,
            # output_tokens returns valid limits unchanged and rejects others.
            *(cast(int, output_tokens(limit)) for limit in limits if limit is not None),
        ]
    )


def text(value, label, *, required=False):
    if (
        not isinstance(value, str)
        or len(value) > 2000
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError(f"Enter a valid {label}.")
    if required and not value.strip():
        raise ValueError(f"Enter a {label}.")
    return value.strip()


def values(value, *, draft=False, connection=False):
    if not isinstance(value, dict) or set(value) != {"language", "model"}:
        raise ValueError("Unknown preference. Reopen Settings after updating the app.")
    return {
        "language": text(value["language"], "target language", required=not draft),
        "model": text(
            value["model"], "model ID", required=not draft and not connection
        ),
    }


def chosen(value, *, draft=False, connection=False):
    """The preferences Settings sends, with the source language new games
    start in (settings/language_pair), which the record keeps beside them:
    (values, source language)."""
    if not isinstance(value, dict) or "sourceLanguage" not in value:
        raise ValueError("Unknown preference. Reopen Settings after updating the app.")
    from . import language_pair

    rest = {key: item for key, item in value.items() if key != "sourceLanguage"}
    return (
        values(rest, draft=draft, connection=connection),
        language_pair.source_language(value["sourceLanguage"]),
    )


def options(value, *, draft=False):
    # Existing version-two preferences and recovery drafts can omit the override.
    optional = {
        "batchInputTokens",
        "maxOutputTokens",
        "thinkingEffort",
        "batchPricing",
        "batchInputRate",
        "batchOutputRate",
    }
    if (
        not isinstance(value, dict)
        or not set(DEFAULT_OPTIONS).difference(optional).issubset(value)
        or set(value) - set(DEFAULT_OPTIONS) - optional
    ):
        raise ValueError("Invalid model options.")
    batch_input_tokens(value.get("batchInputTokens"))
    output_tokens(value.get("maxOutputTokens"))
    # Which levels a model takes is checked where Settings saves the choice
    # (settings/store), since a level the model stops taking reads as the
    # provider default instead of failing the record.
    effort.checked(value.get("thinkingEffort"))
    if value["pricing"] not in ("automatic", "custom"):
        raise ValueError("Choose automatic pricing or custom rates.")
    if value.get("batchPricing", "automatic") not in ("automatic", "custom"):
        raise ValueError("Choose automatic Batch pricing or custom Batch rates.")
    entries = value["entriesPerRequest"]
    if (
        entries is not None
        and not (draft and entries == "")
        and (type(entries) is not int or not 1 <= entries <= 100)
    ):
        raise ValueError("Entries per request must be a whole number from 1 to 100.")
    for name in ("inputRate", "outputRate", "batchInputRate", "batchOutputRate"):
        rate = value.get(name)
        custom = (
            value.get("batchPricing", "automatic") == "custom"
            if name.startswith("batch")
            else value["pricing"] == "custom"
        )
        if rate is None or draft and rate == "":
            if not draft and custom:
                raise ValueError(
                    "Enter both custom Batch rates; use 0 for a free model."
                    if name.startswith("batch")
                    else "Enter both custom rates; use 0 for a free model."
                )
        elif (
            type(rate) not in (int, float)
            or not math.isfinite(rate)
            or not 0 <= rate <= 1_000_000
        ):
            raise ValueError(
                "Rates must be finite, nonnegative amounts in USD per million tokens."
            )
        elif round(rate, 6) != rate:
            raise ValueError("Use at most six decimal places for estimate rates.")
    return {**DEFAULT_OPTIONS, **deepcopy(value)}


def model_options(value, *, draft=False):
    if not isinstance(value, dict) or len(value) > 1000:
        raise ValueError("Invalid saved model options.")
    result = {}
    for model, item in value.items():
        key = text(model, "model ID", required=True)
        if key != model:
            raise ValueError("Model IDs cannot have surrounding spaces.")
        try:
            result[key] = options(item, draft=draft)
        except ValueError as exc:
            raise ValueError(f"{key}: {exc}") from exc
    return result


def upgrade_v1(value):
    """Retain legacy fields privately; new model choices start on automatic rates."""
    saved = deepcopy(value["values"])
    engines = value.pop("engines")
    draft = value["draft"]
    value["legacy"] = {"values": saved, "engines": engines, "draft": deepcopy(draft)}
    value["values"] = {key: saved[key] for key in ("language", "model")}
    value["model_options"] = {}
    for connection in value["connections"]:
        connection["model_options"] = {}
        # Retain a deliberate request-size override for the model it was used with.
        # The former global default of 30 now defers to the application default.
        if connection["model"].strip() and saved["batchsize"] != 30:
            connection["model_options"][connection["model"].strip()] = {
                **DEFAULT_OPTIONS,
                "entriesPerRequest": saved["batchsize"],
            }
    if not value["active"] and saved["batchsize"] != 30:
        value["model_options"][saved["model"].strip()] = {
            **DEFAULT_OPTIONS,
            "entriesPerRequest": saved["batchsize"],
        }
    value["draft"] = None
    if draft:
        profiles = {}
        for identity, model in draft["models"].items():
            connection = next(
                (item for item in value["connections"] if item["id"] == identity), None
            )
            profiles[identity] = {
                "model": model,
                "model_options": deepcopy(
                    connection["model_options"]
                    if connection
                    else value["model_options"]
                ),
            }
        value["draft"] = {
            "language": draft["values"].get("language", saved["language"]),
            "connections": profiles,
        }
    return value


def upgrade_v2(value):
    """Settings from before the source language was one: every game's text
    was Japanese."""
    from dazedtl.languages import DEFAULT_SOURCE

    value["sourceLanguage"] = DEFAULT_SOURCE
    return value
