# rec-league-parser
Web scrapers for various recreational sports league websites

## Playoff qualification

For a division that awards two points for a win, one for a tie and zero
for a loss, use the current standings and the remaining fixtures together.
Given a Dash or SportsEngine team stats parser and a list of remaining
division games, check each team returned by the name search.

```python
for team in stats.get_team("Ice"):
    print(team.name, stats.playoff_status(team, remaining_games, playoff_spots=4))
```

Supply every remaining game in the division exactly once, including games
between other teams. A single team's schedule can give an incorrect result.
When combining team schedules, remove duplicate games and results already
included in the standings. The check skips games marked `final` or
`cancelled`, but a score alone does not establish that a game is over.
Team names must match the standings exactly. The check makes no network
requests. Omit `playoff_spots` to use half the division, rounded up.

- `clinched` means the team qualifies even if it loses out and loses every
  tiebreaker.
- `eliminated` means it cannot qualify even if it wins out and wins every
  tiebreaker.
- `in_contention` covers all other cases, including a tie at the cutoff.

For example, a team on 10 points with no games left has clinched a top-two
spot if the two other teams have 8 points each and play only each other.
Both could reach 10 individually, but they cannot both win the same game.
The check accounts for these shared games. It considers combinations of
rivals still near the cutoff, so it is intended for small recreational
divisions. It does not model overtime points or division-specific tiebreakers.
