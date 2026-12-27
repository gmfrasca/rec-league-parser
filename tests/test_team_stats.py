import unittest
from unittest.mock import patch

from recleagueparser.team_stats import TeamStatsFactory
from recleagueparser.team_stats.team import Team


def standings_html(names):
    # Both providers list the team name first. All teams are tied.
    rows = ''.join('<tr><td>{}</td>{}</tr>'.format(name, '<td>0</td>' * 10)
                   for name in names)
    return '<table class="statTable table-striped">{}</table>'.format(rows)


class TestPlayoffPosition(unittest.TestCase):

    def setUp(self):
        request = patch('recleagueparser.team_stats.team_stats.get')
        self.get = request.start()
        self.addCleanup(request.stop)

    def stats(self, names, **kwargs):
        self.get.return_value.text = standings_html(names)
        return TeamStatsFactory.create('sportsengine', league_id=1,
                                       season_id=2, **kwargs)

    def test_default_rounds_up(self):
        for size in (7, 8):
            with self.subTest(size=size):
                stats = self.stats(range(size))
                fourth, fifth = stats.standings[3:5]
                self.assertTrue(stats.is_in_playoff_position(fourth))
                self.assertFalse(stats.is_in_playoff_position(fifth))

    def test_configured_spots_for_both_providers(self):
        self.get.return_value.text = standings_html(range(8))
        providers = {
            'sportsengine': dict(league_id=1, season_id=2),
            'dash': dict(team_id=1, company_id=2),
        }
        for provider, params in providers.items():
            with self.subTest(provider=provider):
                stats = TeamStatsFactory.create(provider, playoff_spots=2,
                                                **params)
                second, third = stats.standings[1:3]
                self.assertTrue(stats.is_in_playoff_position(second))
                self.assertFalse(stats.is_in_playoff_position(third))

    def test_selected_team_with_duplicate_names(self):
        stats = self.stats(['Ice', 'Ice', 'Ice Blue'], playoff_spots=1)
        first, second, third = stats.get_team('ice')
        self.assertTrue(stats.is_in_playoff_position(first))
        self.assertFalse(stats.is_in_playoff_position(second))
        self.assertFalse(stats.is_in_playoff_position(third))
        self.assertFalse(stats.is_in_playoff_position(Team('Ice')))
        self.get.assert_called_once()

    def test_default_tracks_refreshed_standings(self):
        stats = self.stats(['A'])
        self.assertTrue(stats.is_in_playoff_position(stats.standings[0]))
        self.get.return_value.text = standings_html(['A', 'B', 'C'])
        stats.html_doc = None
        stats.refresh_stats()
        self.assertTrue(stats.is_in_playoff_position(stats.standings[1]))

    def test_empty_and_zero_spots(self):
        self.assertFalse(self.stats([]).is_in_playoff_position(Team('A')))
        stats = self.stats(['A'], playoff_spots=0)
        self.assertFalse(stats.is_in_playoff_position(stats.standings[0]))

    def test_invalid_spots(self):
        for spots in (-1, True, 1.5, '2'):
            with self.subTest(spots=spots):
                with self.assertRaises(ValueError):
                    self.stats(['A'], playoff_spots=spots)
        self.get.assert_not_called()
