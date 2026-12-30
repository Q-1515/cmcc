"""Classify actual dealt cards using the official GdPok card encodings."""

from collections import Counter
from dataclasses import dataclass

from .activities import ActivityError


@dataclass(frozen=True)
class CardPlay:
    type: int = 0
    order: int = 0
    cards: tuple = ()

    def beats(self, other):
        return (self.order > other.order if self.type == other.type
                else self.type >= 8 and self.type > other.type)


def checked_cards(cards):
    if (not isinstance(cards, (list, tuple)) or len(cards) > 108
            or any(type(card) is not int or not 0 < card < 160 or not 2 <= (card & 31) <= 17
                   or (card & 224) not in (0, 32, 64, 96, 128) for card in cards)):
        raise ActivityError("掼蛋真实牌面编码未核实")
    return list(cards)


def owned_cards(hand, selected):
    return not (Counter(checked_cards(selected)) - Counter(checked_cards(hand)))


def card_positions(hand, selected, level):
    """Official default vertical layout reverses each same-rank suit group."""
    hand, selected = checked_cards(hand), checked_cards(selected)
    if not owned_cards(hand, selected):
        raise ActivityError("掼蛋拟出牌面不属于真实手牌")
    if type(level) is not int or not 2 <= level <= 14:
        raise ActivityError("掼蛋服务端级牌未核实")
    displayed = sorted(hand, key=lambda card: (-(15 if card & 31 == level else card & 31), -(card & 224)))
    remaining, positions = Counter(selected), []
    for index, card in enumerate(displayed):
        if remaining[card]:
            positions.append(index)
            remaining[card] -= 1
    return positions


def classify(cards, level, hope=0):
    """GdPok.parseCards's standard game types; no game results are generated."""
    cards = checked_cards(cards)
    if type(level) is not int or not 2 <= level <= 14:
        raise ActivityError("掼蛋服务端级牌未核实")
    count = len(cards)
    if not 1 <= count <= 10:
        return CardPlay()
    wildcard = 32 + level
    power = lambda card: 15 if (card & 31) == level else card & 31
    cards.sort(key=lambda card: (-power(card), card & 224))

    def result(kind, order, ordered=None):
        return CardPlay(kind, order, tuple(cards if ordered is None else ordered))

    if count == 1:
        return result(1, power(cards[0]))
    if count == 2:
        if cards[0] == wildcard or (cards[0] & 31) == (cards[1] & 31):
            ordered = list(reversed(cards)) if cards[0] == wildcard and (cards[-1] & 31) != level else cards
            return result(2, power(cards[-1]), ordered)
        return CardPlay()
    if count == 4 and (cards[-1] & 31) >= 16:
        return result(20, cards[-1] & 31)
    nonwild = [card for card in cards if card != wildcard]
    if nonwild and (cards[0] & 31) < 16 and len({card & 31 for card in nonwild}) == 1:
        kind = {3: 3, 4: 8, 5: 9, 6: 11, 7: 12, 8: 14, 9: 15, 10: 17}.get(count)
        if kind:
            ordered = cards if (cards[-1] & 31) == level else nonwild + [wildcard] * (count - len(nonwild))
            return result(kind, power(cards[-1]), ordered)
    if count not in (5, 6):
        return CardPlay()
    groups = {}
    for card in nonwild:
        groups.setdefault(card & 31, []).append(card)
    wild_count = count - len(nonwild)
    maximum = max((len(group) for group in groups.values()), default=0)
    if count == 5 and len(groups) == 2 and maximum <= 3:
        ranks = list(groups)
        first, second = ranks
        first_power, second_power = power(groups[first][0]), power(groups[second][0])
        if first >= 16 and len(groups[first]) < 2 or second >= 16 and len(groups[second]) < 2:
            return CardPlay()
        if first >= 16 and second >= 16:
            return CardPlay()
        triple, pair = (first, second) if len(groups[second]) < 3 and first < 16 else (second, first)
        ordered = groups[triple] + [wildcard] * (3 - len(groups[triple]))
        ordered += groups[pair] + [wildcard] * (2 - len(groups[pair]))
        if len(ordered) == 5:
            return result(4, first_power if triple == first else second_power, ordered)
    if count == 5 and maximum == 1 and cards and (cards[0] & 31) < 16:
        ranks = set(groups)
        for highest in range(14, 4, -1):
            sequence = list(range(highest - 4, highest + 1))
            actual = [14 if rank == 1 else rank for rank in sequence]
            if ranks.issubset(actual) and len(actual) - len(ranks) == wild_count:
                ordered = [groups[rank][0] if rank in groups else wildcard for rank in actual]
                same_suit = len({card & 224 for card in nonwild}) == 1
                return result(10 if same_suit else 5, highest, ordered)
    if count == 6 and cards and (cards[0] & 31) < 16:
        ranks = set(groups)
        if hope in (0, 7) and len(groups) == 2 and maximum <= 3:
            for highest in range(14, 1, -1):
                sequence = [14, 2] if highest == 2 else [highest - 1, highest]
                if ranks == set(sequence):
                    ordered = []
                    for rank in sequence:
                        ordered.extend(groups[rank] + [wildcard] * (3 - len(groups[rank])))
                    if len(ordered) == 6:
                        return result(7, highest, ordered)
        if hope in (0, 6) and len(groups) in (2, 3) and maximum <= 2:
            for highest in range(14, 2, -1):
                sequence = [14, 2, 3] if highest == 3 else [highest - 2, highest - 1, highest]
                if ranks.issubset(sequence):
                    ordered = []
                    for rank in sequence:
                        ordered.extend(groups.get(rank, []) + [wildcard] * (2 - len(groups.get(rank, []))))
                    if len(ordered) == 6 and owned_cards(cards, ordered):
                        return result(6, highest, ordered)
    return CardPlay()


def safe_fallback(hand, level, previous=None):
    """A legal single, or a legal pass, using only cards in the real hand."""
    plays = [classify([card], level) for card in checked_cards(hand)]
    allowed = [play for play in plays if previous is None or play.beats(previous)]
    return min(allowed, key=lambda play: play.order) if allowed else CardPlay()


def choose_play(hand, level, previous=None):
    """Choose a legal combination from the actual hand, without score writes."""
    hand = checked_cards(hand)
    wildcard = 32 + level
    wild = [card for card in hand if card == wildcard]
    groups, candidates = {}, {}
    for card in hand:
        if card != wildcard:
            groups.setdefault(card & 31, []).append(card)

    def add(cards):
        if cards and owned_cards(hand, cards):
            play = classify(cards, level, previous.type if previous and previous.type in (6, 7) else 0)
            if play.type and (previous is None or play.beats(previous)):
                candidates[(play.type, play.order, play.cards)] = play

    for card in hand:
        add([card])
    for rank, cards in groups.items():
        for count in range(2, min(10, len(cards) + len(wild)) + 1):
            actual = cards[:count]
            if rank < 16:
                actual += wild[:count - len(actual)]
            add(actual)
    if len(wild) >= 2:
        add(wild)
    add(groups.get(16, [])[:2] + groups.get(17, [])[:2])
    for triple, cards in groups.items():
        if triple >= 16:
            continue
        for pair, paired in groups.items():
            if pair == triple:
                continue
            body = cards[:3] + paired[:2]
            needed = max(0, 3 - len(cards)) + max(0, 2 - len(paired))
            if pair < 16 or len(paired) >= 2:
                add(body + wild[:needed])

    def sequence(ranks, required, suit=None):
        selected, missing = [], 0
        for rank in ranks:
            available = [card for card in groups.get(rank, []) if suit is None or card & 224 == suit]
            selected += available[:required]
            missing += max(0, required - len(available))
        if missing <= len(wild):
            add(selected + wild[:missing])

    for highest in range(5, 15):
        ranks = [14 if rank == 1 else rank for rank in range(highest - 4, highest + 1)]
        sequence(ranks, 1)
        for suit in (32, 64, 96, 128):
            sequence(ranks, 1, suit)
    for highest in range(3, 15):
        sequence([14, 2, 3] if highest == 3 else [highest - 2, highest - 1, highest], 2)
    for highest in range(2, 15):
        sequence([14, 2] if highest == 2 else [highest - 1, highest], 3)
    if not candidates:
        return CardPlay()
    if previous is None:
        return min(candidates.values(), key=lambda play: (-len(play.cards), play.type, play.order))
    return min(candidates.values(), key=lambda play: (play.type, play.order, -len(play.cards)))
