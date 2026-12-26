import sys
import unittest
from unittest.mock import patch
from pathlib import Path
import canopy

class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.data = canopy.load(Path(__file__).resolve().parents[1] / 'examples')
    def test_baseline(self):
        self.assertEqual(canopy.solve(self.data)[0][0], 2)
    def test_supervisor_absence_blocks_dependent_role(self):
        self.assertEqual(canopy.solve(self.data, ('Ada',))[0][0], 0)
    def test_training_removes_bottleneck(self):
        self.assertEqual(canopy.solve(self.data, ('Ada',), ('Cy', 'Supervisor'))[0][0], 2)
    def test_no_double_booking(self):
        self.assertEqual(canopy.solve(self.data, ('Ada', 'Bo'), ('Cy', 'Supervisor'))[0][0], 1)

    def test_interchangeable_workers_with_an_unfillable_slot(self):
        people = [f'P{i}' for i in range(8)]
        doors = [f'Door {i}' for i in range(8)]
        slots = [{'shift': 'S', 'role': role, 'requires': '-'} for role in doors + ['Lead']]
        available = [{'shift': 'S', 'person': p} for p in people]
        skills = [{'person': p, 'role': role} for p in people for role in doors]
        data = slots, available, skills, []
        for absent in ([], ['P7']):
            with self.subTest(absent=absent):
                # Keep the first optimum without enumerating all equivalent assignments.
                result, _ = canopy.solve(data, absent, budget=[100])
                present = [p for p in people if p not in absent]
                self.assertEqual(result, (len(present), present + [None] * (9 - len(present))))

    def test_coverage_bound_counts_workers_per_shift(self):
        people = [f'P{i}' for i in range(9)]
        doors = [f'Door {i}' for i in range(8)]
        slots = [{'shift': 'A', 'role': role, 'requires': '-'} for role in doors]
        slots += [{'shift': 'B', 'role': role, 'requires': '-'} for role in ('Food', 'Lead')]
        available = [{'shift': 'A', 'person': p} for p in people]
        available.append({'shift': 'B', 'person': 'Sam'})
        skills = [{'person': p, 'role': role} for p in people for role in doors]
        skills += [{'person': 'Sam', 'role': role} for role in ('Food', 'Lead')]

        result, _ = canopy.solve((slots, available, skills, []), budget=[100])
        self.assertEqual(result, (9, people[:8] + ['Sam', None]))

    def test_report_and_pair(self):
        text = canopy.report(self.data, [('Ada', 'Bo')])
        lead = text.split('Absent: nobody')[0]
        self.assertIn('Vulnerable role: Morning / Supervisor - only Ada is eligible', lead)
        self.assertIn('Food also needs this role covered', lead)
        self.assertNotIn('Vulnerable role: Morning / Food', lead)
        self.assertIn('Absent: Ada, Bo', text)
        training = text.split('Cy -> Supervisor')[1]
        self.assertIn('Baseline: 2/2', training)
        self.assertIn('Without Ada: 2/2', training)
        self.assertIn('Without Ada, Bo: 1/2', training)
        self.assertIn('Cy -> Supervisor', text)
    def test_summary_ties_and_unchanged_report_body(self):
        pairs = [('Ada', 'Bo')]
        text = canopy.report(self.data, pairs, summarize=True)
        self.assertEqual(text, (
            'Top training: Cy -> Supervisor, +3 covered slots across scenarios\n'
            'The gain counts extra slots across scenarios. Team size stays the same.\n'
            'Most often uncovered in the displayed assignments (2/5 scenarios): Morning / Food | Morning / Supervisor\n'
            'Other equally good assignments may leave different roles uncovered.\n'
            'Worst coverage (0/2 slots covered): without Ada | without Ada, Bo\n'
        ) + canopy.report(self.data, pairs))

    def test_summary_ranks_training_by_total_gain(self):
        slots, available, _, _ = self.data
        training = [{'person': 'Bo', 'role': 'Food'}, {'person': 'Cy', 'role': 'Supervisor'}]
        text = canopy.report((slots, available, [], training), summarize=True)
        self.assertTrue(text.startswith('Top training: Cy -> Supervisor, +3 covered slots'))
        self.assertEqual(text.count('Top training:'), 1)

    def test_summary_uses_assignments_even_when_every_role_has_candidates(self):
        slots = [{'shift': 'S', 'role': role, 'requires': '-'} for role in ('A', 'B')]
        available = [{'shift': 'S', 'person': p} for p in ('Lee', 'Sam')]
        skills = [{'person': p, 'role': role} for p in ('Lee', 'Sam') for role in ('A', 'B')]
        data = (slots, available, skills, [])
        text = canopy.report(data, [('Sam', 'Lee')], summarize=True)
        self.assertTrue(text.startswith(
            'Most often uncovered in the displayed assignments (3/4 scenarios): S / B\n'
            'Other equally good assignments may leave different roles uncovered.\n'
            'Worst coverage (0/2 slots covered): without Sam, Lee\n'))
        covered = canopy.report((slots[:1], available, skills, []), summarize=True)
        self.assertTrue(covered.startswith('All slots covered in every scenario before training.\n'))
        self.assertNotIn('Worst coverage', covered)

    def test_shared_candidate_gap_is_stable_across_roster_orders(self):
        files = {'availability': 'shift,person\nS,Lee\n',
                 'qualifications': 'person,role\nLee,Door\nLee,Food\n',
                 'training': 'person,role\n'}
        for rows in ('S,Door,-\nS,Food,-\n', 'S,Food,-\nS,Door,-\n'):
            files['roster'] = 'shift,role,requires\n' + rows
            text = canopy.report(canopy.load_texts(files), summarize=True)
            self.assertTrue(text.startswith(
                'Most often uncovered in the displayed assignments (2/2 scenarios): S / Food\n'))
            self.assertIn('S / Door: Lee', text)

    def test_summary_includes_baseline_and_bounds_long_ties(self):
        slots, available, _, _ = self.data
        text = canopy.report((slots, available, [], []), summarize=True)
        self.assertIn('Worst coverage (0/2 slots covered): baseline | without Ada (+2 more tied)', text)

    def test_direct_calls_reject_blank_supervisor_identifiers(self):
        slots = [{'shift': 'S', 'role': 'Food', 'requires': 'Supervisor'},
                 {'shift': 'S', 'role': 'Supervisor', 'requires': '-'}]
        for blank in ('', ' \t'):
            available = [{'shift': 'S', 'person': p} for p in ('Bo', blank)]
            skills = [{'person': 'Bo', 'role': 'Food'},
                      {'person': blank, 'role': 'Supervisor'}]
            for operation in (canopy.solve, canopy.report):
                with self.subTest(blank=blank, operation=operation.__name__):
                    with self.assertRaisesRegex(ValueError, 'empty'):
                        operation((slots, available, skills, []))

    def test_direct_validation_preserves_iterator_rows(self):
        slots, available, skills, training = self.data
        data = (slots, iter(available), iter(skills), training)
        self.assertEqual(canopy.solve(data), canopy.solve(self.data))

    def test_invalid_pair(self):
        with self.assertRaises(ValueError): canopy.report(self.data, [('Ada', 'Ada')])
    def test_duplicate_pair_cannot_count_twice_in_training_scores(self):
        for other in [('Ada', 'Bo'), ('Bo', 'Ada')]:
            with self.subTest(other=other):
                with self.assertRaisesRegex(ValueError, 'only once'):
                    canopy.report(self.data, [('Ada', 'Bo'), other])
    def test_self_supervision_rejected(self):
        texts = {n: (Path(__file__).resolve().parents[1] / 'examples' / (n + '.csv')).read_text(encoding='utf-8-sig') for n in ('roster', 'availability', 'qualifications', 'training')}
        texts['roster'] = 'shift,role,requires\nMorning,Food,Food\n'
        with self.assertRaisesRegex(ValueError, 'cycle'): canopy.load_texts(texts)
    def test_extra_csv_field_rejected(self):
        texts = {n: (Path(__file__).resolve().parents[1] / 'examples' / (n + '.csv')).read_text(encoding='utf-8-sig') for n in ('roster', 'availability', 'qualifications', 'training')}
        texts['availability'] += 'Morning,Dee,extra\n'
        with self.assertRaisesRegex(ValueError, 'extra field'): canopy.load_texts(texts)
    def test_missing_supervisor_role_rejected(self):
        from tempfile import TemporaryDirectory
        import shutil
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            for p in (Path(__file__).resolve().parents[1] / 'examples').iterdir(): shutil.copy(p, tmp)
            (Path(tmp) / 'roster.csv').write_text('shift,role,requires\nMorning,Food,Supervisor\n')
            with self.assertRaises(ValueError): canopy.load(tmp)
    def test_impossible_supervisor_does_not_explore_every_assignment(self):
        count = 8
        slots = [{'shift': 'S', 'role': 'Supervisor', 'requires': '-'}]
        slots += [{'shift': 'S', 'role': f'R{i}', 'requires': 'Supervisor'} for i in range(count)]
        people = [f'P{i}' for i in range(count)]
        available = [{'shift': 'S', 'person': person} for person in people]
        qualified = [{'person': person, 'role': f'R{i}'} for person in people for i in range(count)]
        visits = 0
        def guard(frame, event, _arg):
            nonlocal visits
            if event == 'call' and frame.f_code.co_name == 'visit' and frame.f_code.co_filename == canopy.__file__:
                visits += 1
                if visits > 5000:
                    raise AssertionError('solver explored too many impossible assignments')
        prior = sys.getprofile()
        try:
            sys.setprofile(guard)
            result, _ = canopy.solve((slots, available, qualified, []))
        finally:
            sys.setprofile(prior)
        self.assertEqual(result[0], 0)
    def test_later_supervisor_still_uses_an_available_person(self):
        slots = [{'shift': 'S', 'role': 'Food', 'requires': 'Supervisor'},
                 {'shift': 'S', 'role': 'Supervisor', 'requires': '-'}]
        available = [{'shift': 'S', 'person': person} for person in ('Ada', 'Bo')]
        qualified = [{'person': 'Ada', 'role': 'Food'},
                     {'person': 'Ada', 'role': 'Supervisor'},
                     {'person': 'Bo', 'role': 'Food'}]
        result, _ = canopy.solve((slots, available, qualified, []))
        self.assertEqual(result, (2, ['Bo', 'Ada']))
    def test_search_limit_returns_error_instead_of_partial_result(self):
        with patch.object(canopy, 'MAX_SOLVE_VISITS', 2):
            with self.assertRaisesRegex(ValueError, 'too complex'):
                canopy.solve(self.data)

    def test_scenario_work_is_bounded_before_solver_calls(self):
        slots = [{'shift': 'S', 'role': 'Food', 'requires': '-'}]
        available = [{'shift': 'S', 'person': f'P{i:02d}'} for i in range(50)]
        training = [{'person': f'P{i:02d}', 'role': 'Food'} for i in range(20)]
        with patch.object(canopy, 'solve', side_effect=AssertionError('solver must not run')):
            with self.assertRaisesRegex(ValueError, 'scenario limit'):
                canopy.report((slots, available, [], training))

if __name__ == '__main__': unittest.main()

