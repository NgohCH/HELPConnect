"""Check the local delivery register for missing tickets, invalid edges and cycles."""
import json
from pathlib import Path
import unittest


class TestDeliveryRegister(unittest.TestCase):
    def test_every_ticket_and_prerequisite_resolves_without_a_cycle(self):
        root = Path(__file__).resolve().parents[1] / 'tickets'
        entries = json.loads((root / 'DEPENDENCIES.json').read_text(encoding='utf-8'))
        graph = {entry['id']: entry['depends_on'] for entry in entries}
        self.assertEqual(len(graph), len(entries))
        self.assertEqual(set(graph), {ticket.stem for ticket in root.glob('T-*.md')})
        completed = set()
        while remaining := graph.keys() - completed:
            next_tickets = {ticket for ticket in remaining if set(graph[ticket]) <= completed}
            self.assertTrue(next_tickets, f'Unresolvable dependencies: {sorted(remaining)}')
            completed.update(next_tickets)
