"""Small, exhaustive coverage analysis; no allocation is made."""

import argparse
import csv
import io
from pathlib import Path

MAX_SOLVE_VISITS = 100_000
MAX_REPORT_VISITS = 500_000
MAX_CSV_ROWS = 500
MAX_PEOPLE = 100
MAX_SCENARIO_SOLVES = 500
MAX_IDENTIFIER_CHARS = 256
MAX_REPORT_JSON_BYTES = 1_000_000


def validate_identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('identifier must be a non-empty string')
    if len(value) > MAX_IDENTIFIER_CHARS:
        raise ValueError(
            f'identifier exceeds the {MAX_IDENTIFIER_CHARS}-character limit'
        )
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError('identifiers must contain valid Unicode')


class ReportBuilder:
    """Bound the UI JSON response before joining any report fragments."""

    def __init__(self):
        # json.dumps({'report': ''}) contributes this many ASCII bytes.
        self.remaining = MAX_REPORT_JSON_BYTES - 14
        self.parts = []

    def add(self, text, *, prepend=False):
        for char in text:
            code = ord(char)
            if 0xD800 <= code <= 0xDFFF:
                raise ValueError('identifiers must contain valid Unicode')
            if char in '"\\\b\f\n\r\t':
                cost = 2
            elif code < 0x20 or 0x7F <= code <= 0xFFFF:
                cost = 6
            elif code > 0xFFFF:
                cost = 12
            else:
                cost = 1
            self.remaining -= cost
            if self.remaining < 0:
                raise ValueError(
                    'report exceeds the output size limit; reduce the input'
                )
        if prepend:
            self.parts.insert(0, text)
        else:
            self.parts.append(text)

    def line(self, *parts):
        for part in parts:
            self.add(part)
        self.add('\n')

    def separated(self, values):
        for index, value in enumerate(values):
            if index:
                self.add(', ')
            self.add(value)

    def finish(self):
        return ''.join(self.parts)


def read_text(text, name, fields):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        if reader.fieldnames != fields:
            raise ValueError(f'{name}: expected columns {fields}')
        for row in reader:
            if len(rows) >= MAX_CSV_ROWS:
                raise ValueError(f'{name}: at most {MAX_CSV_ROWS} rows')
            if (
                None in row
                or not all(row.values())
                or any(not v.strip() for v in row.values())
            ):
                raise ValueError(f'{name}: empty or extra field')
            for value in row.values():
                validate_identifier(value)
            rows.append(row)
    except csv.Error as exc:
        raise ValueError(
            f'{name}: invalid or oversized CSV field. Check quoting and field length.'
        ) from exc
    if len({tuple(r.values()) for r in rows}) != len(rows):
        raise ValueError(f'{name}: duplicate row')
    return rows


def load(folder):
    folder = Path(folder)
    names = ('roster', 'availability', 'qualifications', 'training')
    texts = {}
    for name in names:
        path = folder / (name + '.csv')
        try:
            texts[name] = path.read_text(encoding='utf-8-sig')
        except UnicodeDecodeError as exc:
            raise ValueError(f'{path.name} is not valid UTF-8. Save it as UTF-8.') from exc
    return load_texts(texts)


def load_texts(texts):
    slots = read_text(texts['roster'], 'roster.csv', ['shift', 'role', 'requires'])
    avail = read_text(texts['availability'], 'availability.csv', ['shift', 'person'])
    skills = read_text(
        texts['qualifications'], 'qualifications.csv', ['person', 'role']
    )
    training = read_text(texts['training'], 'training.csv', ['person', 'role'])
    if not slots or len(slots) > 18:
        raise ValueError('roster must have 1-18 role slots')
    if len({(r['shift'], r['role']) for r in slots}) != len(slots):
        raise ValueError('each role must be unique within a shift')
    shifts = {r['shift'] for r in slots}
    people = {r['person'] for r in avail}
    if len(people) > MAX_PEOPLE:
        raise ValueError(f'availability.csv: at most {MAX_PEOPLE} people')
    if any(r['shift'] not in shifts for r in avail):
        raise ValueError('availability references unknown shift')
    if any(r['person'] not in people for r in skills + training):
        raise ValueError('qualification or training references unknown person')
    for s in slots:
        if s['requires'] != '-' and not any(
            t['shift'] == s['shift'] and t['role'] == s['requires'] for t in slots
        ):
            raise ValueError('required supervisor role missing in shift')
    # A role cannot supervise itself, directly or through a cycle.
    for shift in shifts:
        dependencies = {
            s['role']: s['requires']
            for s in slots
            if s['shift'] == shift and s['requires'] != '-'
        }
        for role in dependencies:
            seen = set()
            current = role
            while current in dependencies:
                if current in seen:
                    raise ValueError('supervision rules contain a cycle')
                seen.add(current)
                current = dependencies[current]
    return slots, avail, skills, training


def _validated_data(data):
    # A direct caller can supply iterators. Keep the rows for the solver.
    tables = tuple(list(rows) for rows in data)
    for rows in tables:
        for row in rows:
            for value in row.values():
                validate_identifier(value)
    return tables


def solve(data, absent=(), extra=None, budget=None):
    data = _validated_data(data)
    if extra is not None:
        for value in extra:
            validate_identifier(value)
    return _solve(data, absent, extra, budget)


def _solve(data, absent, extra=None, budget=None):
    slots, avail, skills, _ = data
    availability = {(r['shift'], r['person']) for r in avail}
    qualifications = {(r['person'], r['role']) for r in skills}
    if extra:
        qualifications.add(extra)
    candidates = [
        sorted(
            p
            for sh, p in availability
            if sh == s['shift'] and p not in absent and (p, s['role']) in qualifications
        )
        for s in slots
    ]
    role_index = {(s['shift'], s['role']): i for i, s in enumerate(slots)}
    # Spare workers on one shift cannot cover another shift's shortage.
    workers = {}
    nonempty_slots = {}
    for slot, eligible in zip(slots, candidates):
        if eligible:
            shift = slot['shift']
            workers.setdefault(shift, set()).update(eligible)
            nonempty_slots[shift] = nonempty_slots.get(shift, 0) + 1
    capacity = sum(min(len(workers[shift]), nonempty_slots[shift]) for shift in workers)
    best = None
    visits = 0

    def visit(i, assignments, used):
        nonlocal best, visits
        visits += 1
        if visits > MAX_SOLVE_VISITS or (budget is not None and budget[0] <= 0):
            raise ValueError('analysis is too complex; reduce roles or candidates')
        if budget is not None:
            budget[0] -= 1
        # An assigned dependent role cannot remain valid if its supervisor was
        # omitted or all remaining eligible supervisors are already occupied.
        for j, person in enumerate(assignments):
            required = slots[j]['requires']
            if person is None or required == '-':
                continue
            supervisor = role_index[(slots[j]['shift'], required)]
            if supervisor < i:
                if assignments[supervisor] is None:
                    return
            elif not any(
                (slots[supervisor]['shift'], p) not in used
                for p in candidates[supervisor]
            ):
                return
        if i == len(slots):
            if best is None or len(used) > best[0]:
                best = (len(used), assignments)
            return
        if best and (best[0] == capacity or len(used) + len(slots) - i <= best[0]):
            return
        for person in candidates[i]:
            key = (slots[i]['shift'], person)
            if key not in used:
                visit(i + 1, assignments + [person], used | {key})
        visit(i + 1, assignments + [None], used)

    visit(0, [], set())
    return best, candidates


def coverage_summary(slots, gaps, scenarios, scores):
    def leaders(names):
        shown = ' | '.join(names[:2])
        return shown if len(names) <= 2 else f'{shown} (+{len(names) - 2} more tied)'

    most = max(gaps)
    if not most:
        return 'All slots covered in every scenario before training.\n'
    roles = [
        f"{s['shift']} / {s['role']}" for s, count in zip(slots, gaps) if count == most
    ]
    lowest = min(scores)
    worst = [
        'without ' + ', '.join(absent) if absent else 'baseline'
        for absent, score in zip(scenarios, scores)
        if score == lowest
    ]
    return (
        f'Most often uncovered in the displayed assignments ({most}/{len(scenarios)} scenarios): {leaders(roles)}\n'
        'Other equally good assignments may leave different roles uncovered.\n'
        f'Worst coverage ({lowest}/{len(slots)} slots covered): {leaders(worst)}\n'
    )


def report(data, pairs=(), *, summarize=False):
    # Validate once for all scenarios, including direct calls without CSV parsing.
    slots, avail, skills, training = _validated_data(data)
    # The search keeps the first optimum. Use a stable order for every scenario.
    slots = sorted(slots, key=lambda s: (s['shift'], s['role']))
    data = slots, avail, skills, training
    people = sorted({r['person'] for r in avail})
    if len(people) > MAX_PEOPLE:
        raise ValueError(f'analysis allows at most {MAX_PEOPLE} people')
    pairs = list(pairs)
    if any(len(x) != 2 or len(set(x)) != 2 or not set(x) <= set(people) for x in pairs):
        raise ValueError('each pair must contain two distinct known people')
    if len({frozenset(pair) for pair in pairs}) != len(pairs):
        raise ValueError('each absence pair may appear only once, in either order')
    if (1 + len(people) + len(pairs)) * (1 + len(training)) > MAX_SCENARIO_SOLVES:
        raise ValueError(
            f'analysis exceeds the {MAX_SCENARIO_SOLVES} scenario limit; reduce people, pairs, or training options'
        )
    scenarios = [()] + [(p,) for p in people] + pairs
    output = ReportBuilder()
    output.line('CANOPY - coverage evidence')
    output.line(
        'Planning only: assignments below are hypothetical, not invitations or permission.'
    )
    output.line(
        'Assumptions: each person covers at most one role per shift; availability and qualifications are complete; required supervisor roles must be covered in the same shift.'
    )
    output.line('')
    gaps = [0] * len(slots)
    baseline_scores = []
    budget = [MAX_REPORT_VISITS]
    for absent in scenarios:
        (score, assignment), candidates = _solve(data, absent, budget=budget)
        if not absent:
            for slot, eligible in zip(slots, candidates):
                if len(eligible) <= 1:
                    reason = (
                        f'only {eligible[0]} is eligible'
                        if eligible
                        else 'no eligible person'
                    )
                    output.line(
                        '! Vulnerable role: ',
                        slot['shift'],
                        ' / ',
                        slot['role'],
                        ' - ',
                        reason,
                        '.',
                    )
                    for other in slots:
                        if (
                            other['shift'] == slot['shift']
                            and other['requires'] == slot['role']
                        ):
                            output.line(
                                '  ', other['role'], ' also needs this role covered.'
                            )
        if summarize:
            for i, person in enumerate(assignment):
                if person is None:
                    gaps[i] += 1
        baseline_scores.append(score)
        output.add('Absent: ')
        if absent:
            output.separated(absent)
        else:
            output.add('nobody')
        output.line(f' - {score}/{len(slots)} slots covered')
        for s, p, c in zip(slots, assignment, candidates):
            output.add('  ')
            output.add(s['shift'])
            output.add(' / ')
            output.add(s['role'])
            output.add(': ')
            output.add(p or 'UNCOVERED')
            output.add(' (eligible: ')
            if c:
                output.separated(c)
            else:
                output.add('none')
            output.line('; supervisor: ', s['requires'], ')')
    output.line('')
    if summarize:
        output.add(
            coverage_summary(slots, gaps, scenarios, baseline_scores), prepend=True
        )
    output.line(
        'TRAINING OPTIONS - one at a time; improvement summed across listed scenarios'
    )
    options = []
    for row in training:
        extra = (row['person'], row['role'])
        if any((s['person'], s['role']) == extra for s in skills):
            raise ValueError('training option already qualified')
        scores = [
            _solve(data, absent, extra, budget=budget)[0][0] for absent in scenarios
        ]
        options.append(
            (sum(a - b for a, b in zip(scores, baseline_scores)), extra, scores)
        )
    for gain, (person, role), scores in sorted(options, key=lambda x: (-x[0], x[1])):
        output.add('  ')
        output.add(person)
        output.add(' -> ')
        output.add(role)
        output.line(f': +{gain} covered slots across scenarios')
        if summarize:
            # Options are ranked by total gain, then alphabetically.
            output.add(
                f'Top training: {person} -> {role}, +{gain} covered slots across scenarios\n'
                'The gain counts extra slots across scenarios. Team size stays the same.\n',
                prepend=True,
            )
            summarize = False
        for absent, score in zip(scenarios, scores):
            output.add('    ')
            if absent:
                output.add('Without ')
                output.separated(absent)
            else:
                output.add('Baseline')
            output.line(f': {score}/{len(slots)} slots covered')
    if not options:
        output.line('  No user-proposed options.')
    return output.finish()


def parse_pair(value):
    try:
        (pair,) = csv.reader(io.StringIO(value, newline=''), strict=True)
    except (csv.Error, ValueError) as exc:
        raise argparse.ArgumentTypeError('expected one valid CSV record') from exc
    if len(pair) != 2:
        raise argparse.ArgumentTypeError('expected two person IDs. Quote IDs containing commas.')
    return pair


def main():
    parser = argparse.ArgumentParser(
        description='Compare small volunteer coverage scenarios offline.'
    )
    parser.add_argument('folder', help='folder containing the four CSV files')
    parser.add_argument(
        '--pair',
        action='append',
        type=parse_pair,
        default=[],
        metavar='PERSON,PERSON',
        help='add two absent person IDs as one CSV record (quote IDs containing commas)',
    )
    args = parser.parse_args()
    try:
        print(report(load(args.folder), args.pair, summarize=True), end='')
    except (OSError, ValueError) as exc:
        parser.exit(2, f'Canopy: {exc}\n')


if __name__ == '__main__':
    main()
