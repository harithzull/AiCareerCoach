"""Globally optimal, deterministic assignment for diagnostic scoring."""
from scipy.optimize import linear_sum_assignment


def maximum_assignment(rows, columns, weights):
    if not rows or not columns:
        return [], 0
    # Zero-weight dummy columns allow every expected row to remain unmatched.
    matrix = [[weights.get((i, j), 0) for j in range(columns)] + [0] * rows
              for i in range(rows)]
    left, right = linear_sum_assignment(matrix, maximize=True)
    pairs = [(int(i), int(j)) for i, j in zip(left, right) if matrix[i][j] > 0]
    return pairs, sum(weights[pair] for pair in pairs)


def unambiguous_assignment(rows, columns, weights):
    chosen, total = maximum_assignment(rows, columns, weights)
    confirmed, ambiguous_left, ambiguous_right = [], set(), set()
    for pair in chosen:
        alternative, weight = maximum_assignment(
            rows, columns, {edge: score for edge, score in weights.items() if edge != pair},
        )
        if weight == total:
            for i, j in set(chosen).symmetric_difference(alternative):
                ambiguous_left.add(i)
                ambiguous_right.add(j)
        else:
            confirmed.append(pair)
    return confirmed, ambiguous_left, ambiguous_right
