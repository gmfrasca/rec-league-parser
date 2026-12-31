import itertools
import unittest
from unittest.mock import patch

from recleagueparser.schedules.game import Game
from recleagueparser.team_stats import TeamStatsFactory
from recleagueparser.team_stats.team import Team
from recleagueparser.team_stats.team_stats import TeamStats


def game(home, away, **kwargs):
    return Game('Thu Aug 31', '7:22 PM', home, None, away, None,
                year=2017, **kwargs)


def standings(*points):
    with patch.object(TeamStats, 'get_stats_url'), \
            patch.object(TeamStats, 'refresh_stats'):
        stats = TeamStats(1, 2)
    stats.teams = [Team(name, points=value)
                   for name, value in zip('ABCD', points)]
    return stats


class TestPlayoffs(unittest.TestCase):

    def test_clinched_despite_two_rivals_within_reach(self):
        # Both need a win to tie A. Only one can win their remaining game.
        stats = standings(10, 8, 8)
        status = stats.playoff_status(stats.teams[0], [game('B', 'C')])
        self.assertEqual(status, 'clinched')

    def test_eliminated_by_rivals_playing_each_other(self):
        # Even a draw will put both rivals ahead of A.
        stats = standings(10, 10, 10)
        self.assertEqual(stats.playoff_status(stats.teams[0],
                                              [game('B', 'C')], 1),
                         'eliminated')

    def test_draw_is_the_only_way_to_stay_in_contention(self):
        stats = standings(10, 9, 9)
        self.assertEqual(stats.playoff_status(stats.teams[0],
                                              [game('B', 'C')], 1),
                         'in_contention')

    def test_skip_final_and_cancelled_games(self):
        stats = standings(2, 1)
        played = game('A', 'B', final=True)
        cancelled = game('A', 'B', cancelled=True)
        self.assertEqual(stats.playoff_status(stats.teams[0],
                                              [played, cancelled]),
                         'clinched')

    def test_no_games_and_spot_limits(self):
        stats = standings(1, 1)
        check = stats.playoff_status
        a = stats.teams[0]
        self.assertEqual(check(a, []), 'in_contention')
        self.assertEqual(check(a, [], 0), 'eliminated')
        self.assertEqual(check(a, [], 2), 'clinched')

    def test_bad_inputs(self):
        stats = standings(1, 2)
        a = stats.teams[0]
        for spots in (-1, 3, True, '1', 0.5):
            with self.subTest(spots=spots), self.assertRaises(ValueError):
                stats.playoff_status(a, [], spots)
        with self.assertRaises(ValueError):
            stats.playoff_status(Team('A'), [])
        for games in ([game('A', 'C')], [game('A', 'A')]):
            with self.assertRaises(ValueError):
                stats.playoff_status(a, games)
        stats.teams.append(Team('A'))
        with self.assertRaises(ValueError):
            stats.playoff_status(a, [])
        for invalid in ('-', '2.5', 1.5, True, None):
            stats = standings(2, invalid)
            with self.subTest(points=invalid), self.assertRaises(ValueError):
                stats.playoff_status(stats.teams[0], [])

    @patch('recleagueparser.team_stats.team_stats.get')
    def test_provider_standings(self, http):
        for provider, css, args, index in (
                ('sportsengine', 'statTable',
                 dict(league_id=1, season_id=2), 2),
                ('dash', 'table-striped',
                 dict(team_id=1, company_id=2), 5)):
            rows = []
            for name, points in [('North', '12'), ('South', '9')]:
                cells = [name] + ['0'] * 10
                cells[index] = points
                rows.append('<tr><td>' + '</td><td>'.join(cells)
                            + '</td></tr>')
            http.return_value.text = (
                '<table class="{}"><tbody>{}</tbody></table>'
                .format(css, ''.join(rows)))
            stats = TeamStatsFactory.create(provider, **args)
            team, = stats.get_team('South')
            match = game('North', 'South')
            self.assertEqual(stats.playoff_status(team, [match]),
                             'eliminated')
            rematch = game('South', 'North')
            games = iter([match, rematch])
            self.assertEqual(stats.playoff_status(team, games),
                             'in_contention')
            self.assertEqual(team.points, '9')
        self.assertEqual(http.call_count, 2)

    def test_against_all_results_of_small_divisions(self):
        fixtures = [(0, 1), (1, 2), (2, 3), (3, 1), (1, 2)]
        games = [game('ABCD'[a], 'ABCD'[b]) for a, b in fixtures]
        for points in itertools.product((0, 2, 5), repeat=4):
            stats = standings(*points)
            best, worst = 4, 1
            for results in itertools.product(range(3), repeat=len(fixtures)):
                scores = list(points)
                for (home, away), result in zip(fixtures, results):
                    scores[home] += result
                    scores[away] += 2 - result
                best = min(best, 1 + sum(p > scores[0] for p in scores[1:]))
                worst = max(worst, 1 + sum(p >= scores[0] for p in scores[1:]))
            for spots in range(1, 4):
                expected = ('eliminated' if best > spots else
                            'clinched' if worst <= spots else 'in_contention')
                with self.subTest(points=points, spots=spots):
                    self.assertEqual(stats.playoff_status(stats.teams[0],
                                                          games, spots),
                                     expected)
