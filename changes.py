"""What changed between two revisions of a procedure, step by step and word by word."""
from difflib import SequenceMatcher


def words(old, new):
    """[(kind, text)] with kind 'same', 'removed' or 'added'."""
    a, b, out = old.split(), new.split(), []
    for tag, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal': out.append(('same', ' '.join(a[i:j])))
        else:
            if j > i: out.append(('removed', ' '.join(a[i:j])))
            if m > k: out.append(('added', ' '.join(b[k:m])))
    return out


def alike(a, b): return SequenceMatcher(None, a.casefold().split(), b.casefold().split(), autojunk=False).ratio()


def pair_steps(old, new):
    """{new index: old index}. Identical steps pair first, wherever they moved to; then reworded ones, most alike first."""
    pairs, free = {}, set(range(len(old)))
    for block in SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks():
        for n in range(block.size):
            pairs[block.b + n] = block.a + n; free.discard(block.a + n)
    for n, step in enumerate(new):
        if n not in pairs:
            match = next((o for o in sorted(free) if old[o] == step), None)
            if match is not None: pairs[n] = match; free.discard(match)
    scores = sorted(((-alike(old[o], new[n]), abs(o - n), n, o) for n in range(len(new)) if n not in pairs for o in free))
    for score, _, n, o in scores:
        if -score >= .4 and n not in pairs and o in free: pairs[n] = o; free.discard(o)
    return pairs


def compare(old, new):
    """Both are snapshots (see app.load_snapshot). Returns {'title', 'steps', 'exceptions', 'any'}."""
    pairs = pair_steps(old['steps'], new['steps'])
    # A step moved if it is out of order among the steps that both revisions share.
    kept = [pairs[n] for n in sorted(pairs)]
    in_order = {o for block in SequenceMatcher(None, sorted(kept), kept, autojunk=False).get_matching_blocks() for o in kept[block.b:block.b + block.size]}
    photo = lambda snap, n: snap['photo_ids'][n] if snap['photo_ids'] else None
    rows, gone = [], [o for o in range(len(old['steps'])) if o not in pairs.values()]
    for n, step in enumerate(new['steps']):
        o = pairs.get(n)
        if o is None:
            rows.append({'kind': 'added', 'number': n + 1, 'words': [('added', step)], 'notes': []}); continue
        notes = [f'Was step {o + 1}'] if o not in in_order else []
        if photo(old, o) != photo(new, n): notes.append('Photo removed' if not photo(new, n) else 'Photo changed' if photo(old, o) else 'Photo added')
        same = old['steps'][o] == step
        rows.append({'kind': 'same' if same and not notes else 'changed', 'number': n + 1, 'words': words(old['steps'][o], step), 'notes': notes})
    for o in gone:  # show a removed step after the last surviving step that came before it
        before = [n for n, p in pairs.items() if p < o]
        position = max((k for k, row in enumerate(rows) if before and row['number'] == max(before) + 1), default=-1) + 1
        while position < len(rows) and rows[position]['kind'] == 'removed': position += 1
        rows.insert(position, {'kind': 'removed', 'number': None, 'words': [('removed', old['steps'][o])], 'notes': [f'Was step {o + 1}']})
    now = {o: n for n, o in pairs.items()}
    before, after = {(now.get(s), c, a): s for s, c, a in old['exceptions']}, {(s, c, a): s for s, c, a in new['exceptions']}
    line = lambda step, rule: f'Before step {step + 1}: if {rule[1]}, then {rule[2]}'
    exceptions = [('removed', line(s, k)) for k, s in before.items() if k not in after] + [('added', line(s, k)) for k, s in after.items() if k not in before]
    title = words(old['title'], new['title']) if old['title'] != new['title'] else None
    return {'title': title, 'steps': rows, 'exceptions': exceptions, 'any': bool(title or exceptions or any(row['kind'] != 'same' for row in rows))}
