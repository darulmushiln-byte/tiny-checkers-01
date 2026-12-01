# Tiny checkers engine: 8x8 English draughts, OpenSpiel dialect.
# Fixed node budget search (never a clock) so the replay matches.
# Board: list of 32 chars in env order a1 c1 e1 g1 b2 ... h8.
# Square i: rank = i >> 2, file = (i & 3) * 2 + ((i >> 2) & 1).
import json
import os
import sys
import urllib.error
import urllib.request

sys.setrecursionlimit(10000)

MATE = 100000
PER_MOVE_NODES = 12000  # nodes shared by all depths of one move (tuned by self-play)
KING = 290          # king value (house ladder uses 130, baseline 300)
MAN = 100
FILES = "abcdefgh"

URL = os.environ.get("MAKEFUN_ENV_URL") or sys.exit("MAKEFUN_ENV_URL is not set")

# Directions: (rank delta, file delta): 0,1 forward for Black; 2,3 for White.
DR = (1, 1, -1, -1)
DF = (-1, 1, -1, 1)


def sq_name(i):
    r = i >> 2
    f = (i & 3) * 2 + (r & 1)
    return FILES[f] + str(r + 1)


# Neighbour tables built from geometry at startup.
STEP = [[-1] * 4 for _ in range(32)]
JUMP = [[-1] * 4 for _ in range(32)]
for _sq in range(32):
    _r = _sq >> 2
    _f = (_sq & 3) * 2 + (_r & 1)
    for _d in range(4):
        _r1 = _r + DR[_d]
        _f1 = _f + DF[_d]
        if 0 <= _r1 < 8 and 0 <= _f1 < 8:
            STEP[_sq][_d] = _r1 * 4 + (_f1 >> 1)
            _r2 = _r1 + DR[_d]
            _f2 = _f1 + DF[_d]
            if 0 <= _r2 < 8 and 0 <= _f2 < 8:
                JUMP[_sq][_d] = _r2 * 4 + (_f2 >> 1)


def crown_sq(side, sq):
    return sq >= 28 if side == "b" else sq < 4


# Piece-square tables (black perspective; white mirrors with 31 - i).
MPST = [0] * 32
KPST = [0] * 32
for _i in range(32):
    _r = _i >> 2
    _f = (_i & 3) * 2 + (_r & 1)
    MPST[_i] = _r * 6 + (7 - abs(2 * _f - 7)) // 2 + (6 if _i in (0, 3) else 0)
    KPST[_i] = 10 - (abs(2 * _f - 7) + abs(2 * _r - 7)) // 2


# Transposition table shared across moves of the trial (keys carry the
# exact board, side and quiet count, so no cross-game contamination).
TT = {}


class Engine:
    def __init__(self, board, side, quiet, base_ply):
        self.b = board
        self.side = side
        self.quiet = quiet
        self.base = base_ply
        self.kill = [[None, None] for _ in range(200)]
        self.hist = {}
        self.nodes = 0
        self.limit = 0
        self.abort = False
        self.undo = []

    # ---- move generation: list of (path tuple, captured tuple) ----
    def jumps(self, sq, pc, path, taken, out):
        b = self.b
        us = self.side
        king = pc.isupper()
        dirs = range(4) if king else (range(2) if us == "b" else range(2, 4))
        any_jump = False
        for d in dirs:
            land = JUMP[sq][d]
            if land < 0 or b[land] != ".":
                continue
            mid = STEP[sq][d]
            mp = b[mid]
            if mp == "." or (mp in "bB") == (us == "b"):
                continue
            # enemy piece: jump it, removing it at once
            any_jump = True
            b[mid] = "."
            path = path + (land,)
            taken = taken + (mid,)
            if not king and crown_sq(us, land):
                out.append((path, taken))
            else:
                self.jumps(land, pc, path, taken, out)
            b[mid] = mp
        if not any_jump and taken:
            out.append((path, taken))

    def gen(self):
        b = self.b
        us = self.side
        out = []
        for sq in range(32):
            pc = b[sq]
            if pc == "." or (pc in "bB") != (us == "b"):
                continue
            b[sq] = "."
            self.jumps(sq, pc, (sq,), (), out)
            b[sq] = pc
        if out:
            return out, True
        for sq in range(32):
            pc = b[sq]
            if pc == "." or (pc in "bB") != (us == "b"):
                continue
            king = pc.isupper()
            dirs = range(4) if king else (range(2) if us == "b" else range(2, 4))
            for d in dirs:
                to = STEP[sq][d]
                if to >= 0 and b[to] == ".":
                    out.append(((sq, to), ()))
        return out, False

    # ---- make / unmake ----
    def make(self, mv):
        path, taken = mv
        b = self.b
        frm, to = path[0], path[-1]
        pc = b[frm]
        saved = tuple(b[t] for t in taken)
        for t in taken:
            b[t] = "."
        b[frm] = "."
        placed = pc
        if not pc.isupper() and crown_sq(self.side, to):
            placed = "B" if self.side == "b" else "W"
        b[to] = placed
        self.undo.append((frm, to, pc, taken, saved, self.quiet))
        self.quiet = 0 if taken else self.quiet + 1
        self.side = "w" if self.side == "b" else "b"

    def unmake(self):
        frm, to, pc, taken, saved, q = self.undo.pop()
        b = self.b
        b[to] = "."
        b[frm] = pc
        for t, p in zip(taken, saved):
            b[t] = p
        self.quiet = q
        self.side = "w" if self.side == "b" else "b"

    # ---- evaluation, from the side to move ----
    def ev(self):
        b = self.b
        us = self.side
        mat = 0
        pos = 0
        n = 0
        for i in range(32):
            p = b[i]
            if p == ".":
                continue
            n += 1
            own = (p in "bB") == (us == "b")
            if p in "bB":
                v = KING if p == "B" else MAN
                t = KPST[i] if p == "B" else MPST[i]
            else:
                v = KING if p == "W" else MAN
                t = KPST[31 - i] if p == "W" else MPST[31 - i]
            if own:
                mat += v
                pos += t
            else:
                mat -= v
                pos -= t
        return mat + pos + mat * (24 - n) // 96

    # ---- search ----
    def order(self, moves, tt_mv, ply):
        def score(mv):
            if mv == tt_mv:
                return 1000000
            s = 0
            path, taken = mv
            for t in taken:
                s += 2900 if self.b[t].isupper() else 1000
            pc = self.b[path[0]]
            if not pc.isupper() and crown_sq(self.side, path[-1]):
                s += 500
            k = self.kill[ply]
            if mv == k[0]:
                s += 400
            elif mv == k[1]:
                s += 300
            s += self.hist.get((path[0], path[-1]), 0)
            return s
        moves.sort(key=score, reverse=True)

    def search(self, depth, alpha, beta, ply, quiet):
        self.nodes += 1
        if self.limit and self.nodes > self.limit:
            self.abort = True
            return 0
        if quiet >= 40:
            return 0
        moves, caps = self.gen()
        if not moves:
            return -MATE + ply
        if self.base + ply >= 400:
            return 0
        if depth <= 0 and not caps:
            return self.ev()
        key = ("".join(self.b), self.side, quiet, self.base)
        tt = TT.get(key)
        tt_mv = None
        if tt is not None:
            td, tv, tf, tm = tt
            tt_mv = tm
            if td >= depth:
                v = tv
                if v > MATE - 1000:
                    v -= ply
                elif v < -MATE + 1000:
                    v += ply
                if tf == 1 or (tf == 2 and v >= beta) or (tf == 3 and v <= alpha):
                    return v
        self.order(moves, tt_mv, ply)
        a0 = alpha
        best = -MATE - 1
        best_mv = moves[0]
        for mv in moves:
            self.make(mv)
            q = 0 if mv[1] else quiet + 1
            s = -self.search(depth - 1, -beta, -alpha, ply + 1, q)
            self.unmake()
            if self.abort:
                return 0
            if s > best:
                best = s
                best_mv = mv
            if s > alpha:
                alpha = s
            if alpha >= beta:
                if not mv[1]:
                    k = self.kill[ply]
                    if mv != k[0]:
                        k[1] = k[0]
                        k[0] = mv
                    self.hist[(mv[0][0], mv[0][-1])] = \
                        self.hist.get((mv[0][0], mv[0][-1]), 0) + depth * depth
                break
        v = best
        if v > MATE - 1000:
            v += ply
        elif v < -MATE + 1000:
            v -= ply
        if best <= a0:
            flag = 3
        elif best >= beta:
            flag = 2
        else:
            flag = 1
        TT[key] = (depth, v, flag, best_mv)
        return best

    def root(self):
        moves, caps = self.gen()
        if len(moves) == 1:
            return moves[0]
        pieces = sum(1 for p in self.b if p != ".")
        self.limit = PER_MOVE_NODES * 2 if pieces <= 8 else PER_MOVE_NODES
        self.nodes = 0
        order = list(moves)
        best = moves[0]
        best_sc = 0
        d = 1
        while d <= 64:
            self.abort = False
            alpha = -MATE - 1
            scored = []
            for mv in order:
                self.make(mv)
                q = 0 if mv[1] else self.quiet + 1
                s = -self.search(d - 1, -MATE - 1, -alpha, 1, q)
                self.unmake()
                if self.abort:
                    break
                scored.append((s, mv))
                if s > alpha:
                    alpha = s
            if self.abort:
                break
            scored.sort(key=lambda t: -t[0])
            order = [m for _, m in scored]
            best = order[0]
            best_sc = scored[0][0]
            if best_sc >= MATE - 100:
                break
            d += 1
        return best


def choose(position, legal):
    fields = position.split()
    board = list(fields[0])
    side = fields[1]
    quiet = int(fields[2])
    # base ply comes from the game answer, passed via choose caller; default 0
    eng = Engine(board, side, quiet, choose.base_ply)
    mv = eng.root()
    text = "".join(sq_name(s) for s in mv[0])
    if text not in legal:
        # safety net: our move must be one the env lists
        return legal[0]
    return text


choose.base_ply = 0


def post(path, body):
    req = urllib.request.Request(
        URL + path,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req) as res:
        return json.load(res)


if __name__ == "__main__":
    while True:
        g = post("/game", {})
        if g["status"] == "done":
            break
        while g["status"] == "your_move":
            choose.base_ply = g.get("plies", 0)
            legal = g["legal_moves"]
            mv = choose(g["position"], legal)
            moved = False
            for cand in [mv] + [m for m in legal if m != mv]:
                try:
                    g = post("/move", {"game": g["game"], "move": cand})
                    moved = True
                    break
                except urllib.error.HTTPError:
                    pass
            if not moved:
                try:
                    g = post("/resign", {"game": g["game"]})
                except urllib.error.HTTPError:
                    break
        print(f"game {g['game']}: {g.get('outcome')} by {g.get('reason')}",
              file=sys.stderr)
    print(f"done: {g.get('wins')} won, {g.get('draws')} drawn, "
          f"{g.get('losses')} lost", file=sys.stderr)
