# Tiny Checkers

A checkers engine in 4 KB of Python: 8x8 English draughts (OpenSpiel
dialect) played through the make.fun env at `MAKEFUN_ENV_URL`.

`main.py` is the whole engine: a fixed-node-budget alpha-beta search
(iterative deepening, capture quiescence, transposition table, killers,
history) with an evaluation of material (man 100, king 290), piece-square
terms, a back-rank guard and an endgame material-lead amplifier. No clock
is ever read and no randomness is used, so a trial replays move for move.

Build: the readable source is `engine_src.py` in the builder's scratch
directory; `main.py` is produced from it with `makefun compress`, which
the transcript gate counts as the source. Python 3.13, standard library
only, no model calls.

License: MIT (see LICENSE).
