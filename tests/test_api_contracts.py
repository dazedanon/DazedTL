"""Real API requests and replies must match the contracts the renderer is built from."""

import json
import re
import unittest

from tests.probe import Probe

probe = Probe("api_contracts.py")


class ApiContractTests(unittest.TestCase):
    def test_handlers_and_offline_replies_match_contracts(self):
        # Generated renderer types only help while the backend honors them:
        # catch fields the contracts omit, nulls they forbid, and parameters
        # a handler would reject.
        returncode, output = probe.result()
        self.assertEqual(returncode, 0, output)


class ReplyLineTests(unittest.TestCase):
    def test_a_reply_holding_line_separators_is_still_one_line(self):
        # Electron reads replies with node:readline, which ends a line at
        # U+2028 and U+2029 as well as at a newline. A VX Ace game's text
        # held U+2028, so its reply arrived as two halves that were not JSON,
        # was dropped, and the page that asked waited for ever.
        from dazedtl.api.server import reply_line

        reply = {"id": 7, "result": {"rows": ["a\u2028b", "c\u2029d", "e\nf\rg"]}}
        line = reply_line(reply)
        self.assertIsNone(re.search("[\r\n\u2028\u2029]", line), line)
        self.assertEqual(json.loads(line), reply)
