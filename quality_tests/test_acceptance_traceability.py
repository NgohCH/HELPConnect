import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TestAcceptanceTraceability(unittest.TestCase):
    def test_each_product_scenario_has_one_delivery_ticket_and_fixture_assertion(self):
        spec = (ROOT / 'docs/PRODUCT_SPEC.md').read_text(encoding='utf-8')
        plan = (ROOT / 'docs/TEST_AND_RELEASE_PLAN.md').read_text(encoding='utf-8')
        scenarios = re.findall(r'^(SC-\d+) ', spec, re.MULTILINE)
        rows = re.findall(r'^\| (SC-\d+) \| (T-\d+) \| ([^|]+) \|$', plan, re.MULTILINE)
        self.assertEqual(scenarios, [f'SC-{number:02}' for number in range(1, 25)])
        self.assertEqual([scenario for scenario, _, _ in rows], scenarios)

        register = json.loads((ROOT / 'tickets/DEPENDENCIES.json').read_text(encoding='utf-8'))
        ticket_ids = {ticket['id'] for ticket in register}
        for scenario, ticket, assertion in rows:
            with self.subTest(scenario=scenario):
                self.assertTrue(assertion.strip())
                self.assertIn(ticket, ticket_ids)
                ticket_text = (ROOT / f'tickets/{ticket}.md').read_text(encoding='utf-8')
                _, section, acceptance = ticket_text.partition('## Vertical acceptance\n')
                self.assertTrue(section, 'Ticket must define vertical acceptance')
                acceptance = acceptance.split('\n## ', 1)[0]
                self.assertRegex(acceptance, rf'\b{scenario}\b')


if __name__ == '__main__':
    unittest.main()
