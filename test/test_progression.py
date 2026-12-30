import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

# Make back-end/progression.py importable from any working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "back-end"))

from progression import REGISTER, advance


class ProgressionTests(unittest.TestCase):
    def setUp(self):
        self.state = json.loads(REGISTER.read_text(encoding='utf-8'))
        self.state['last_processed_day'] = None
        self.state['history'] = []
        entries = self.state.get('entries') or [{
            'id': 'test_counter',
            'scope': 'test fixture',
            'unit': 'points',
            'status': 'paused',
            'current': None,
            'days_per_cycle': 1,
            'days_remaining': 1,
            'increment': 0,
            'bonus': 0,
        }]
        self.entry = entries[0]
        self.state['entries'] = [self.entry]
        self.entry.update(status='active', current=100, days_per_cycle=2,
                          days_remaining=2, increment=10, bonus=3)

    def test_countdown_and_one_time_bonus(self):
        advance(self.state, 0)
        self.assertEqual((self.entry['current'], self.entry['days_remaining'], self.entry['bonus']), (100, 1, 3))
        advance(self.state, 1)
        saved = deepcopy(self.state)
        self.assertFalse(advance(self.state, 1))
        self.assertEqual(saved, self.state)
        self.assertEqual((self.entry['current'], self.entry['days_remaining'], self.entry['bonus']), (113, 2, 0))
        advance(self.state, 2)
        advance(self.state, 3)
        self.assertEqual(self.entry['current'], 123)
        self.assertEqual([r['day'] for r in self.state['history']], [1, 3])

    def test_paused_skipped_and_invalid_day(self):
        self.entry['status'] = 'paused'
        before = deepcopy(self.entry)
        advance(self.state, 0)
        self.assertEqual(self.entry, before)
        with self.assertRaises(ValueError):
            advance(self.state, 2)
        self.entry.update(status='active', current=None)
        with self.assertRaises(ValueError):
            advance(self.state, 1)
        self.assertEqual(self.state['last_processed_day'], 0)

    def test_decline_and_noninteger_bonus(self):
        self.entry.update(days_remaining=1, increment=-120, bonus='30')
        advance(self.state, 0)
        self.assertEqual(self.entry['current'], 0)
        self.assertEqual(self.state['history'][0]['bonus'], 0)

    def test_independent_average_and_population_cycles(self):
        avg = dict(self.entry, id='mean_stat_modifier_strength', current=125, increment=5,
                   bonus=-2, days_remaining=1, days_per_cycle=1)
        self.state['entries'].append(avg)
        advance(self.state, 0)
        self.assertEqual(avg['current'], 128)
        self.assertEqual(self.entry['current'], 100)


if __name__ == '__main__':
    unittest.main()
