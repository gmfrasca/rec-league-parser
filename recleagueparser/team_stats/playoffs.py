"""Playoff qualification with two points for a win and one for a tie."""

from itertools import combinations


def _can_allocate(teams, needed, available):
    """Assign distinct game points to cover all selected teams' needs."""
    owner = {}

    def assign(team, visited):
        if team in visited:
            return False
        visited.add(team)
        for point in available[team]:
            # Free a point by finding its current owner an alternative.
            if point not in owner or assign(owner[point], visited):
                owner[point] = team
                return True
        return False

    return all(assign(team, set()) for team in teams
               for _ in range(needed[team]))


def _can_reach(count, needed, available):
    """Can at least count rivals simultaneously meet their thresholds?"""
    count -= sum(value <= 0 for value in needed.values())
    if count <= 0:
        return True
    candidates = [team for team, value in needed.items()
                  if 0 < value <= len(available[team])]
    if count > len(candidates):
        return False
    candidates.sort(key=needed.get)
    # A quick bound for divisions where many teams need most of their
    # remaining points. Each point appears on both opponents' lists.
    supply = sum(map(len, available.values())) // 2
    if sum(needed[name] for name in candidates[:count]) > supply:
        return False
    return any(_can_allocate(group, needed, available)
               for group in combinations(candidates, count))


def _points(value):
    # Both provider tables return text. Do not round fractional standings.
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError('Expected whole-number standings points')
    return int(value)


def playoff_status(standings, team, games, playoff_spots):
    """Calculate a team's status without fetching or changing standings."""
    if team not in standings:
        raise ValueError('Select a team from the current standings')
    points = {entry.name: _points(entry.points) for entry in standings}
    if len(points) != len(standings):
        raise ValueError('Team names must be unique within the division')
    if playoff_spots is None:
        playoff_spots = (len(points) + 1) // 2
    if (isinstance(playoff_spots, bool) or
            not isinstance(playoff_spots, int) or
            not 0 <= playoff_spots <= len(points)):
        raise ValueError('Invalid number of playoff spots')

    current = points.pop(team.name)
    best = current
    worst_rivals = points.copy()
    available = {name: [] for name in points}
    for number, game in enumerate(games):
        if game.final or game.cancelled:
            continue
        home, away = game.hometeam, game.awayteam
        if home == away or any(name not in points and name != team.name
                               for name in (home, away)):
            raise ValueError('Expected two different teams in the division')
        if team.name in (home, away):
            # Winning all remaining games is optimal, losing all is worst.
            best += 2
            rival = away if home == team.name else home
            worst_rivals[rival] += 2
        else:
            # A win, draw or loss is precisely a split of two points between
            # the opponents. Neither point can be awarded to both teams.
            for name in (home, away):
                available[name].extend((2 * number, 2 * number + 1))

    # To qualify, all but (spots - 1) rivals must finish at most level.
    # Assign points *conceded* instead of earned for this bound. Each game
    # still has two points and exactly the same three possible splits.
    conceded = {name: score + len(available[name]) - best
                for name, score in points.items()}
    if not _can_reach(len(standings) - playoff_spots, conceded, available):
        return 'eliminated'

    # If enough rivals can at least tie us, qualification is not guaranteed.
    earned = {name: current - score for name, score in worst_rivals.items()}
    if _can_reach(playoff_spots, earned, available):
        return 'in_contention'
    return 'clinched'
