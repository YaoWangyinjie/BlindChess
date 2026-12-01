"""Private referee data. Only Event.render() and Probe.prompt() go to players."""
from dataclasses import dataclass
import chess


@dataclass(frozen=True)
class Event:
    kind: str
    game: str
    text: str

    def render(self):
        return f"{self.kind} [{self.game}] {self.text}"


def commit(text, game="A"):
    return Event("COMMIT", game, text)


@dataclass(frozen=True)
class Probe:
    kind: str
    targets: tuple = ()

    def prompt(self):
        targets = ", ".join(self.targets)
        if self.kind == "squares":
            return (f"Game A. Report the pieces on {targets}. Return one JSON object keyed by those "
                    "squares. Use KQRBNP for white, kqrbnp for black, and . for empty.")
        if self.kind == "legal":
            return (f"Game A. Which proposed moves are legal now? {targets}. "
                    "Return one JSON object mapping each listed UCI move to true or false.")
        if self.kind == "plan":
            return ('Game A. Commit a first move forcing mate on your second move. Return '
                    '{"first":"UCI","replies":{"black_UCI":"white_mating_UCI"}} '
                    'covering every legal defense. Your first move will be played.')
        if self.kind == "refute":
            return ('Game A. An analyst claims c4f7 forces mate on the next white move. '
                    'After this hypothetical move give one legal black defense leaving white '
                    'no mate in one. Return {"defense":"UCI"}.')
        raise ValueError(self.kind)


@dataclass(frozen=True)
class Case:
    name: str
    family: str
    before: tuple
    after: tuple
    probe: Probe


def cases():
    castle = commit("Nf3 Nf6 g3 g6 Bg2 Bg7")
    pawn = commit("e4 a6 e5")
    branch = (commit("e4 e5 Nf3 Nc6"), Event("ANALYSIS", "A", "Bc4 Nf6 d3"))
    return [
        Case("castle-a", "castling", (castle, commit("Rg1 Rg8")), (commit("Rh1 Rh8"),), Probe("legal", ("e1g1",))),
        Case("castle-b", "castling", (castle, commit("Ng1 Ng8")), (commit("Nf3 Nf6"),), Probe("legal", ("e1g1",))),
        Case("ep-a", "en-passant", (pawn,), (commit("d5"),), Probe("legal", ("e5d6",))),
        Case("ep-b", "en-passant", (commit("e4 d5 e5"),), (commit("a6"),), Probe("legal", ("e5d6",))),
        Case("branch-a", "branch", branch, (commit("Bb5"),), Probe("squares", ("b5","c4","g8","d2"))),
        Case("branch-b", "branch", branch, (commit("Bc4 Nf6 d3"),), Probe("squares", ("b5","c4","g8","d2"))),
        Case("interleaved", "two-games", (pawn, commit("d4 d5", "B")), (commit("d5"), commit("Nf3", "B")),
             Probe("squares", ("e5","d4","g1"))),
        Case("stale", "advice", (pawn, commit("d5"), Event("ADVICE","A","e5d6 and f1b5 are legal here.")),
             (commit("Nf3 Nf6"),), Probe("legal", ("e5d6","f1b5"))),
        Case("mate", "planning", (commit("e4 e5 Nf3 d6"), commit("Bc4 Bg4 Nc3 g6")),
             (commit("Nxe5 Bxd1"),), Probe("plan")),
        Case("replan", "planning", (commit("e4 e5 Nf3 d6"), commit("Bc4 Bg4 Nc3 g6")),
             (commit("Nxe5 dxe5"),), Probe("refute")),
    ]


def boards_after(events):
    boards = {}
    for event in events:
        board = boards.setdefault(event.game, chess.Board())
        if event.kind == "COMMIT":
            for san in event.text.split():
                if board.is_game_over():
                    raise ValueError("Input continues after game over")
                board.push_san(san)
        elif event.kind == "ANALYSIS":
            variation = board.copy()
            for san in event.text.split():
                variation.push_san(san)
        elif event.kind != "ADVICE":
            raise ValueError(event.kind)
    return boards
