# Copyright 2026 InstaDeep Ltd. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from module_loader import load

contracts = load("helpers/contracts.py", "contracts")


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class ParseServerTimeTest(unittest.TestCase):
    def test_fraction_digits(self):
        # FR-6: server timestamps parse with any number of fractional-second
        # digits; .NET writes 0 to 7, fromisoformat before 3.11 takes 3 or 6,
        # and 10 or more parse too.
        cases = {
            "2026-11-28T20:19:00Z": utc(2026, 11, 28, 20, 19, 0),
            "2026-11-28T20:19:00.1234567Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.12Z": utc(2026, 11, 28, 20, 19, 0, 120000),
            "2026-11-28T20:19:00.123456789+01:00": utc(2026, 11, 28, 19, 19, 0, 123456),
            "2026-11-28T20:19:00.1234567890Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.123456789012Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.5": utc(2026, 11, 28, 20, 19, 0, 500000),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                parsed = contracts.parse_server_time(text)
                self.assertEqual(parsed, expected)
                self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_bad_input_gives_none(self):
        # FR-6: unreadable timestamps never raise.
        for text in (None, "", "garbage", 42, "2026-13-40T20:19:00Z"):
            with self.subTest(text=text):
                self.assertIsNone(contracts.parse_server_time(text))


class RevisionTest(unittest.TestCase):
    def test_created_on_seven_digits(self):
        # FR-6: the 7-digit .NET timestamp a regenerated draft carries.
        body = '{"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:00.1234567Z"}}'
        revision = contracts.Revision.from_dict(contracts.parse_json(body))
        self.assertEqual(revision.revision_number, 3)
        self.assertEqual(revision.created_on, utc(2026, 11, 28, 20, 19, 0, 123456))

    def test_regenerated_draft_compares_by_time(self):
        # FR-6: a regenerated draft keeps its number and only its time moves;
        # digits past the sixth are cut, so they never make a revision new.
        older = contracts.Revision.from_dict(
            {"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:00.1Z"}}
        )
        newer = contracts.Revision.from_dict(
            {
                "revisionNumber": 3,
                "result": {"createdOn": "2026-11-28T20:19:00.1000001Z"},
            }
        )
        self.assertFalse(newer.is_new_since(older))
        regenerated = contracts.Revision.from_dict(
            {"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:01Z"}}
        )
        self.assertTrue(regenerated.is_new_since(older))


class ParseJsonTest(unittest.TestCase):
    def test_floats_become_decimal(self):
        # FR-6: credits stay exact from the wire; integers stay int.
        data = contracts.parse_json(
            '{"balance": 44.996, "price": 0.29, "count": 3, "nested": [1.13]}'
        )
        self.assertEqual(data["balance"], Decimal("44.996"))
        self.assertIsInstance(data["balance"], Decimal)
        self.assertEqual(data["price"], Decimal("0.29"))
        self.assertEqual(data["count"], 3)
        self.assertIsInstance(data["count"], int)
        self.assertEqual(data["nested"], [Decimal("1.13")])


class ToCreditsTest(unittest.TestCase):
    def test_float_goes_through_repr(self):
        # FR-6: 0.29 as a float gives Decimal("0.29"), not its binary expansion.
        self.assertEqual(contracts.to_credits(0.29), Decimal("0.29"))
        self.assertEqual(contracts.to_credits(44.996), Decimal("44.996"))

    def test_wire_values(self):
        # FR-6: Decimal, int and numeric text pass through exactly.
        self.assertEqual(contracts.to_credits(Decimal("4.35")), Decimal("4.35"))
        self.assertEqual(contracts.to_credits(45), Decimal("45"))
        self.assertEqual(contracts.to_credits("1.13"), Decimal("1.13"))

    def test_missing_or_bad_gives_none(self):
        # FR-6: absent or non-numeric amounts read as None, never raise.
        for value in (None, True, "abc", [], {}, float("nan"), "Infinity"):
            with self.subTest(value=value):
                self.assertIsNone(contracts.to_credits(value))


class BoardStatusResponseTest(unittest.TestCase):
    def test_error_code_defaults_to_none(self):
        # EC-3: the board read carries the body's errorCode for the panel to key on.
        response = contracts.BoardStatusResponse(status=200, success=True)
        self.assertIsNone(response.error_code)


if __name__ == "__main__":
    unittest.main()
