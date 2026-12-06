"""What a Guided run's evidence says of each line it left, and how Lines says it."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dazedtl.compatibility import line_record, process_view
from dazedtl.compatibility.batch_evidence import LINES, joined
from dazedtl.compatibility.line_record import Notes
from dazedtl.compatibility.observations import RunObservations, process_stamp
from dazedtl.compatibility.process_view import NAMES_FILE
from dazedtl.compatibility.provider_responses import NO_REASON
from dazedtl.translation import guided_reasons, left_reason
from dazedtl.translation.left_reason import (
    FAILED,
    REFUSED,
    STOPPED,
    UNKEPT,
    UNSURE,
    WORKING,
    Reason,
)

MAP = "Map001.json"


def request(state, places, file=MAP, **more):
    """A saved request as request_scope reads it, of one line for each of
    *places*: the line's place, None for a speaker's name, or for a run
    frozen before the line-names policy no list at all."""
    count = len(places) if places is not None else 1
    return {
        "file": file,
        "source": {f"Line{n + 1}": f"text{n + 1}" for n in range(count)},
        "state": state,
        "lines": {file: [places]} if places is not None else None,
        **more,
    }


class LineRecordTests(unittest.TestCase):
    def test_each_request_tells_its_own_lines_what_became_of_them(self):
        short = [{"line": "Line2", "reason": "Translation unusually short"}]
        failed = {"error": {"message": "Rate limit sk-abc123 reached"}}
        notes = Notes({"status": "failed"})
        for item in (
            # A kept reply leaves only the line its check found.
            request("validated", ["/kept/1", "/kept/2"], keptLines=short),
            request("failed", ["/failed"], **failed),
            request("rejected", ["/refused"], refused=True),
            request("rejected", ["/unkept"]),
            # A speaker's name has no place and is told by its text.
            request("uncertain", [None, "/unsure"]),
            # A Batch request that ended with no reply and no reason was
            # canceled, and the engine records a Batch's error object as text.
            request("failed", ["/canceled"], providerError=NO_REASON),
            request("failed", ["/said"], providerError="{'message': 'Too long'}"),
            # A Live request sent and never answered may have been billed; a
            # Batch's waits at the provider, or was never sent.
            request("submitted", ["/sent"]),
            request("submitted", ["/waiting"], providerFinished=False),
            request("prepared", ["/queued"]),
            request("received", ["/unchecked"]),
            # A retry replaces what the first try left.
            request("failed", ["/retried"], **failed),
            request("validated", ["/retried"]),
            request("failed", [None], file=NAMES_FILE, **failed),
            # A request several files asked for alike, twice in one of them,
            # and one gathering the lines of several.
            {
                **request("rejected", ["/a"], file="Map002.json", refused=True),
                "servedFiles": ["Map002.json", "Map003.json"],
                "lines": {"Map002.json": [["/a"]], "Map003.json": [["/b"], ["/c"]]},
            },
            {
                **request("uncertain", ["/name", "/name"], file="Map004.json"),
                "lineFiles": [["Map004.json"], ["Map005.json"]],
                "lines": {
                    "Map004.json": [["/name", line_record.OTHER]],
                    "Map005.json": [[line_record.OTHER, "/name"]],
                },
            },
            # A run frozen before the policy knows a request only by its file.
            request("rejected", None, file="Old.json", keys=["a"]),
            request("failed", None, file="Old.json", keys=["b"], **failed),
            request("validated", None, file="Old.json", keys=["c"]),
            request("failed", None, file="Old.json", keys=["d"]),
            request("validated", None, file="Old.json", keys=["d"]),
        ):
            notes.add(item)
        record = notes.record()
        said = Reason(FAILED, "Rate limit [credential removed] reached")
        self.assertEqual(
            line_record.of(record, MAP),
            {
                "places": {
                    "/kept/2": Reason(UNKEPT, "Translation unusually short"),
                    "/failed": said,
                    "/refused": Reason(REFUSED),
                    "/unkept": Reason(UNKEPT),
                    "/unsure": Reason(UNSURE),
                    "/canceled": Reason(STOPPED),
                    "/said": Reason(FAILED, "Too long"),
                    "/sent": Reason(UNSURE),
                    "/waiting": Reason(STOPPED),
                    "/queued": Reason(STOPPED),
                },
                "texts": {"text1": Reason(UNSURE)},
                "names": {"text1": said},
                "whole": [],
            },
        )
        self.assertEqual(
            [
                line_record.of(record, name)["places"]
                for name in ("Map002.json", "Map003.json", "Map004.json", "Map005.json")
            ],
            [
                {"/a": Reason(REFUSED)},
                {"/b": Reason(REFUSED), "/c": Reason(REFUSED)},
                {"/name": Reason(UNSURE)},
                {"/name": Reason(UNSURE)},
            ],
        )
        old = line_record.of(record, "Old.json")
        self.assertEqual(
            (old["places"], old["whole"]),
            ({}, [Reason(UNKEPT, whole=True), said._replace(whole=True)]),
        )
        # A run that finished left no request stopped.
        done = Notes({"status": "complete"})
        done.add(request("prepared", ["/queued"]))
        self.assertEqual(done.record(), {"names": {}, "files": {}})
        # Two copies of one queued request keep each asking file's places.
        entry = {"payload": "same", "dazedtl_file": MAP, LINES: {MAP: [["/a"]]}}
        again = {**entry, "dazedtl_file": "Map002.json"}
        again[LINES] = {MAP: [["/a"], ["/b"]], "Map002.json": [["/c"]]}
        self.assertEqual(
            joined(entry, again)[LINES],
            {MAP: [["/a"], ["/b"]], "Map002.json": [["/c"]]},
        )

    def test_a_batchs_record_is_kept_beside_its_run_and_read_by_file(self):
        notes = Notes({"status": "failed"})
        notes.add(request("rejected", ["/a", None], refused=True))
        notes.add(request("uncertain", [None], file=NAMES_FILE))
        notes.add(request("rejected", None, file="Old.json"))
        record = notes.record()
        job = {"mode": "batch", "status": "failed"}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "log").mkdir()
            view = {"rows": [], "lines": record}
            observed = RunObservations()
            # A poll keeps the record only in the folder the run was given:
            # making it would change the run folder the poll stamps, and the
            # next poll would read the whole run again.
            with patch.object(
                process_view, "request_view", side_effect=lambda *_: dict(view)
            ):
                stamp = process_stamp(root)
                self.assertNotIn("lines", observed.view(root, job, stamp))
                self.assertEqual(process_stamp(root), stamp)
                # Making the folder can leave the stamp as it was, as
                # Windows' coarse file clock does within one tick, and the
                # next poll keeps the record all the same.
                (root / line_record.FOLDER).mkdir()
                after = process_stamp(root)
                observed.view(root, job, stamp)
            self.assertEqual(process_stamp(root), after)
            built = line_record.signature(stamp, job)
            self.assertEqual(line_record.kept(root), built)
            for name in (MAP, "Old.json", "Map009.json"):
                self.assertEqual(
                    line_record.read(root, built, name), line_record.of(record, name)
                )
            # A record built from other evidence, as after a request settles
            # or by another version of the rule, is not read.
            changed = line_record.signature(stamp, {**job, "status": "complete"})
            self.assertIsNone(line_record.read(root, changed, MAP))
            with patch.object(line_record, "VERSION", line_record.VERSION + 1):
                self.assertNotEqual(line_record.signature(stamp, job), built)
            line_record.keep(root, changed, {"names": {}, "files": {}})
            self.assertEqual(
                line_record.read(root, changed, MAP),
                {"places": {}, "texts": {}, "names": {}, "whole": []},
            )

    def test_a_line_says_the_most_telling_thing_its_files_last_run_left(self):
        facts = {
            "active": False,
            "places": {"/a": Reason(FAILED, "HTTP 500"), "/b": Reason(UNSURE)},
            "texts": {"リリ": Reason(STOPPED)},
            "names": {"村長": Reason(REFUSED)},
            "whole": [],
            "rest": Reason(FAILED, "HTTP 500", True),
        }
        of_row = guided_reasons.of_row
        for asked, reason in (
            ((None, False, [("/a", "x")]), left_reason.NOT_SENT),
            ((None, True, [("/a", "x")]), Reason(REFUSED)),
            (({"active": True}, False, [("/a", "x")]), Reason(WORKING)),
            ((facts, False, [("/a", "x")]), Reason(FAILED, "HTTP 500")),
            # A row of several texts says the first of their reasons, by
            # place, then by text as a speaker's name is told.
            ((facts, False, [("/a", "x"), ("/b", "y")]), Reason(UNSURE)),
            ((facts, False, [("/n", "リリ"), ("/z", "z")]), Reason(STOPPED)),
            ((facts, False, [("/n", "村長")]), Reason(REFUSED)),
            # A line the run named nowhere was left by what ended its file.
            ((facts, False, [("/z", "z")]), Reason(FAILED, "HTTP 500", True)),
            (({**facts, "rest": None}, False, [("/z", "z")]), left_reason.NOT_SENT),
            # A run that recorded no line says what it left of the file.
            (
                (
                    {**facts, "whole": [Reason(STOPPED, whole=True)]},
                    False,
                    [("/z", "")],
                ),
                Reason(STOPPED, whole=True),
            ),
        ):
            with self.subTest(asked=asked[1:]):
                self.assertEqual(of_row(*asked), reason)
        # A file's header sums its lines by reason, those known only of the
        # file apart, and a long provider error is quoted by its opening.
        self.assertEqual(
            left_reason.summary(
                [
                    Reason(FAILED, "a"),
                    Reason(FAILED, "b"),
                    Reason(STOPPED),
                    Reason(STOPPED, whole=True),
                    Reason(UNSURE),
                ]
            ),
            "5 lines left: 1 not sure, 2 provider failed, 1 stopped, "
            "1 after a stopped run",
        )
        self.assertEqual(
            (
                left_reason.summary([Reason(STOPPED, whole=True)] * 2),
                left_reason.summary([Reason(REFUSED)]),
                left_reason.summary([]),
            ),
            ("2 lines left after a stopped run", "1 line left: refused", None),
        )
        long = "Rate limit reached for the model. " + "Try again later " * 20
        self.assertEqual(
            left_reason.sentence(Reason(FAILED, long)),
            "The provider failed: Rate limit reached for the model. "
            "Translate sends it again.",
        )
        self.assertTrue(
            left_reason.sentence(Reason(FAILED, "x" * 300)).startswith(
                "The provider failed: " + "x" * 159 + "… Translate"
            )
        )
