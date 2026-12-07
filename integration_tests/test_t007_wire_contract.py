"""Negative cases for the published synthetic Survey wire syntax."""

import json
from pathlib import Path
import re
import unittest


class SurveyTimestampContractTest(unittest.TestCase):
    def test_timestamp_pattern_excludes_unsupported_calendar_ranges(self):
        path = Path('contracts/connectors/survey-events.v1.0.schema.json')
        document = json.loads(path.read_text(encoding='utf-8'))
        pattern = document['properties']['occurred_at']['pattern']
        for unsupported in ('1990-12-31T23:59:60Z', '0000-01-01T00:00:00Z',
                            '2026-01-01T24:00:00Z', '2026-01-01T00:60:00Z'):
            with self.subTest(timestamp=unsupported):
                self.assertIsNone(re.search(pattern, unsupported))
        for supported in ('0001-01-01T00:00:00Z', '9999-12-31T23:59:59.999999Z'):
            with self.subTest(timestamp=supported):
                self.assertIsNotNone(re.search(pattern, supported))
