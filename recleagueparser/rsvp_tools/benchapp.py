from recleagueparser.rsvp_tools import exceptions as rsvptoolexceptions
from recleagueparser.rsvp_tools.rsvp_tool import RsvpTool
from bs4 import BeautifulSoup
from requests.exceptions import RequestException
from re import sub
from decimal import Decimal, InvalidOperation
from functools import reduce, wraps
import logging
import sys
import re


DEFAULT_URL = 'https://old.benchapp.com'
GRAPHQL_URL = 'https://graphql.benchapp.com/graphql'
NEXT_GAME_URL = '/schedule/next-event'
CHECKIN_URL = '/schedule-area/ajax/setAttendance.php'
FINANCES_URL = '/team/finances/fees/index.html'

PROGRESS_BAR_CHARS = 20

LOGIN_MUTATION = """
mutation login($input: LoginInput!) {
  login(input: $input) {
    token
    player {
      id
    }
  }
}
"""

TEAMS_QUERY = """
query attendanceTeams {
  me {
    teams {
      id
      name
      seasons { id }
      latestSeason { id }
    }
    lastTeam { id }
    lastSeason { id }
  }
}
"""

NEXT_EVENT_QUERY = """
query attendanceNextEvent($input: EventsInput!) {
  events(input: $input, take: 1, skip: 0) {
    id
  }
}
"""

ATTENDANCE_QUERY = """
query attendancePlayers($id: Int!, $take: Int!, $skip: Int!) {
  event(id: $id) {
    id
    players(
      returnBothTeamsPlayers: false
      statuses: [In, Out, Wait, Unknown, NoShow]
      take: $take
      skip: $skip
    ) {
      id
      playerName
      position
      status
      note
      dateAndTime { full }
    }
  }
}
"""

ATTENDANCE_STATUSES = {
    'In': 'attending',
    'Out': 'notAttending',
    'NoShow': 'notAttending',
    'Wait': 'waitlist',
    'Unknown': 'unknown',
}
HOCKEY_POSITIONS = {'Goalie': 'G', 'Forward': 'F', 'Defence': 'D'}


def log_legacy_errors(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except (RequestException, AttributeError, ValueError, TypeError,
                InvalidOperation,
                IndexError, KeyError, rsvptoolexceptions.CheckinException) as exc:
            self._logger.warning("BenchApp legacy %s failed: %s",
                                 method.__name__, exc)
            return None
    return wrapped


class BenchApp(RsvpTool):

    def __init__(self, username, password, team_id=None, season_id=None,
                 **kwargs):
        self.team_id = team_id
        self.season_id = season_id
        self.next_event = None
        self.next_game_data = None
        self.next_game = None
        self.finance_page = None
        super(BenchApp, self).__init__(username, password, DEFAULT_URL,
                                       **kwargs)
        self._select_team()
        self.get_next_game_data()
        self.retrieve_finances_page()

    def _graphql(self, operation, query, variables=None):
        resp = self.session.post(
            GRAPHQL_URL,
            json={
                "operationName": operation,
                "query": query,
                "variables": variables or {},
            },
            timeout=60,
        )
        resp.raise_for_status()
        result = resp.json()
        if not isinstance(result, dict):
            raise RuntimeError(f"BenchApp {operation} returned invalid JSON data")
        if result.get("errors"):
            messages = "; ".join(
                error.get("message", "Unknown error")
                for error in result["errors"])
            raise RuntimeError(f"BenchApp {operation} failed: {messages}")
        data = result.get("data")
        if not isinstance(data, dict):
            raise RuntimeError(f"BenchApp {operation} did not return data")
        return data

    def login(self):
        if self._logged_in:
            self._logger.info("Already logged into BenchApp")
            return
        self._logger.info("Logging into BenchApp")
        data = self._graphql("login", LOGIN_MUTATION, {
            "input": {
                "email": self.username.strip(),
                "password": self.password,
            },
        })
        token = (data.get("login") or {}).get("token")
        if not isinstance(token, str) or not token.strip():
            raise RuntimeError("BenchApp login did not return an access token")
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        self._logged_in = True

    def _select_team(self):
        me = self._graphql("attendanceTeams", TEAMS_QUERY).get("me")
        if not isinstance(me, dict) or not isinstance(me.get("teams"), list):
            raise RuntimeError("BenchApp did not return the account's teams")
        teams = me["teams"]
        if not teams:
            raise RuntimeError("BenchApp account has no teams")
        selected_id = self.team_id
        if selected_id is None:
            selected_id = (me.get("lastTeam") or {}).get("id")
        team = next((team for team in teams
                     if team["id"] == selected_id), None)
        if team is None:
            if self.team_id is not None:
                raise ValueError("BenchApp team_id is not an account team")
            if len(teams) != 1:
                raise ValueError(
                    "BenchApp has multiple teams; specify team_id")
            team = teams[0]
        seasons = {season["id"] for season in team["seasons"]}
        selected_season = self.season_id
        if selected_season is None:
            last_season = (me.get("lastSeason") or {}).get("id")
            selected_season = (last_season if last_season in seasons else
                               (team.get("latestSeason") or {}).get("id"))
        if selected_season not in seasons:
            raise ValueError(
                "BenchApp season_id must belong to the selected team")
        self.team_id = team["id"]
        self.season_id = selected_season
        self.session.headers.update({
            "selected-team-id": str(self.team_id),
            "selected-season-id": str(self.season_id),
        })

    def logout(self):
        self.session.headers.pop("Authorization", None)
        self._logged_in = False
        self.next_event = None
        self.next_game_data = None
        self.next_game = None
        self.finance_page = None

    def parse_playeritem(self, playeritem):
        text = playeritem.findAll("a", {"href": "#profile"})[0]
        date = text.small
        name = date.previous_sibling
        position_item = playeritem.find("span", {"class": "playerPosition"})
        position = position_item.text if position_item else None
        note_item = playeritem.find("div", {"class": "attendanceNote"})
        note = note_item.text if note_item else None
        return name, date, position, note

    @property
    def has_upcoming_game(self):
        self.get_next_game_data()
        return self.next_event is not None

    def get_next_game_page(self):
        if self.next_game is None:
            self.retrieve_next_game_page()
        return self.next_game

    @log_legacy_errors
    def retrieve_next_game_page(self):
        self.login()
        self._logger.info("Retrieving Next Game Page from BenchApp")
        self.next_game = None
        page = self.session.get(f"{self.baseurl}{NEXT_GAME_URL}", timeout=60)
        page.raise_for_status()
        self.next_game = page
        return page

    @log_legacy_errors
    def retrieve_finances_page(self):
        if self.finance:
            self.login()
            self._logger.info("Retrieving Finances Page from BenchApp")
            self.finance_page = None
            page = self.session.get(f"{self.baseurl}{FINANCES_URL}", timeout=60)
            page.raise_for_status()
            self.finance_page = page
            return page

    def get_finances_page(self):
        if self.finance_page is None:
            self.retrieve_finances_page()
        return self.finance_page

    def reset_game_data(self):
        self.next_game_data = None
        self.next_event = None
        self.next_game = None
        self.get_next_game_data()

    def get_next_game_data(self):
        self._logger.info("Parsing Attendance data from BenchApp")
        if self.next_game_data is not None:
            return self.next_game_data
        self.login()
        events = self._graphql("attendanceNextEvent", NEXT_EVENT_QUERY, {
            "input": {
                "teamId": self.team_id,
                "seasonId": self.season_id,
                "includeUpcoming": True,
                "order": "asc",
            },
        }).get("events")
        if not isinstance(events, list):
            raise RuntimeError("BenchApp did not return upcoming events")
        if not events:
            self.next_game_data = {}
            return self.next_game_data
        event_id = events[0]["id"]
        data = {key: [] for key in
                ['attending', 'notAttending', 'waitlist', 'unknown', 'all']}
        skip = 0
        take = 100
        seen = set()
        while True:
            event = self._graphql("attendancePlayers", ATTENDANCE_QUERY, {
                "id": event_id, "take": take, "skip": skip,
            }).get("event")
            if (not isinstance(event, dict) or event.get("id") != event_id or
                    not isinstance(event.get("players"), list)):
                raise RuntimeError("BenchApp did not return event attendance")
            players = event["players"]
            for player in players:
                if player["id"] in seen:
                    raise RuntimeError(
                        "BenchApp attendance pagination repeated a player")
                seen.add(player["id"])
                status = ATTENDANCE_STATUSES.get(player.get("status"))
                if status is None:
                    raise RuntimeError(
                        f"Unknown BenchApp attendance status: "
                        f"{player.get('status')}")
                name = player.get("playerName")
                if not isinstance(name, str) or not name.strip():
                    raise RuntimeError("BenchApp attendance has no player name")
                position = player.get("position")
                item = {
                    "player": name.strip(),
                    "date": (player.get("dateAndTime") or {}).get("full"),
                    "position": HOCKEY_POSITIONS.get(position, position),
                    "note": player.get("note"),
                }
                data[status].append(item)
                data["all"].append(item)
            if len(players) < take:
                break
            skip += len(players)
        self.next_event = events[0]
        self.next_game_data = data
        return data

    def moneytext_to_float(self, moneytext):
        return float(Decimal(sub(r'[^\d.-]', '', moneytext)))

    @log_legacy_errors
    def get_team_fee_stats(self):
        if self.finance:
            page = self.get_finances_page()
            if page is None:
                return None
            soup = BeautifulSoup(page.text, 'html.parser')
            rosterlist = soup.find("table", {"id": "rosterList"})
            items = rosterlist.find("tfoot").find_all("td")
            paid = self.moneytext_to_float(items[2].text)
            fee = self.moneytext_to_float(items[1].text)
            percent = paid / fee if fee else 1.0
            return fee, paid, percent
        return 0, 0, 1.0

    def get_team_fee_progress(self):
        stats = self.get_team_fee_stats()
        if stats is None:
            return None
        fee, paid, percent = stats
        num_x = int(PROGRESS_BAR_CHARS * percent)
        num_rem = PROGRESS_BAR_CHARS - num_x
        x_string = '#' * num_x
        rem_string = '-' * num_rem
        return "[{}{}] {:.2f}%\r\n (${:.2f} / ${:.2f})".format(
            x_string, rem_string, 100 * percent, paid, fee)

    def get_list_of_player_names(self, list_type):
        data = self.get_next_game_data()
        player_list = data.get(list_type, list())
        names = list()
        for player in player_list:
            names.append(player.get('player', None).strip())
        return names

    def get_list_of_attending_players(self):
        return self.get_list_of_player_names('attending')

    def get_list_of_not_attending_players(self):
        return self.get_list_of_player_names('notAttending')

    def get_list_of_waitlisted_players(self):
        return self.get_list_of_player_names('waitlist')

    def get_list_of_unknown_status_players(self):
        return self.get_list_of_player_names('unknown')

    def get_number_checked_in(self):
        return len(self.get_list_of_attending_players())

    def get_number_checked_out(self):
        return len(self.get_list_of_not_attending_players())

    def get_number_waitlisted(self):
        return len(self.get_list_of_waitlisted_players())

    def get_number_of_unknown_status_players(self):
        return len(self.get_list_of_unknown_status_players())

    def get_checked_in_players_in_position(self, position="G"):
        data = self.get_next_game_data()
        player_list = data.get('attending', list())
        return [p for p in player_list if p.get('position') == position]

    def get_checked_in_goalies(self):
        return self.get_checked_in_players_in_position("G")

    def get_checked_in_forwards(self):
        return self.get_checked_in_players_in_position("F")

    def get_checked_in_defensemen(self):
        return self.get_checked_in_players_in_position("D")

    def get_players_checkin_notes(self):
        data = self.get_next_game_data()
        player_list = data.get('all', list())
        note_items = [p for p in player_list if p.get('note')]
        notes = list()
        for n in note_items:
            player = n.get('player')
            note = n.get('note', "")
            notes.append(f"{player}: {note}")
        return '\r\n'.join(notes)

    def get_goalie_alert(self):
        goalies = self.get_checked_in_goalies()
        if len(goalies) < 1:
            return "ALERT: No goalies checked in"
        return "Goalies checked in: {0}".format(', '.join([p.get('player') for p in goalies]))

    def get_next_game_attendance(self):
        self._logger.info("Getting next game's attendance")
        if self.has_upcoming_game:
            return "In: {0}, Out: {1}, Waitlist: {2}, No Status: {3}".format(
                self.get_number_checked_in(),
                self.get_number_checked_out(),
                self.get_number_waitlisted(),
                self.get_number_of_unknown_status_players())
        else:
            return "No upcoming games found."

    def get_next_game_attendees(self):
        self._logger.info("Getting next game's attendees")
        if self.has_upcoming_game:
            in_list = self.get_list_of_attending_players()
            out_list = self.get_list_of_not_attending_players()
            wait_list = self.get_list_of_waitlisted_players()
            unkn_list = self.get_list_of_unknown_status_players()
            in_str = reduce((lambda x, y: '{0}, {1}'.format(x, y)), in_list) \
                if len(in_list) > 0 else "None"
            out_str = reduce((lambda x, y: '{0}, {1}'.format(x, y)),
                             out_list) if len(out_list) > 0 else "None"
            wait_str = reduce((lambda x, y: '{0}, {1}'.format(x, y)),
                              wait_list) if len(wait_list) > 0 else "None"
            unkn_str = reduce((lambda x, y: '{0}, {1}'.format(x, y)),
                              unkn_list) if len(unkn_list) > 0 else "None"
            return ("In: {0}\r\nOut: {1}\r\nWaitlist: {2}" +
                    "\r\nNo Status: {3}").format(in_str, out_str,
                                                 wait_str, unkn_str)
        else:
            return "No upcoming games found."

    def get_next_game_attendees_with_role(self, role):
        self._logger.info("Getting next game's attendees with role: %s", role)
        if self.has_upcoming_game:
            return "No upcoming games found."

    @log_legacy_errors
    def get_next_game_lines(self):
        self.login()
        if self.has_upcoming_game is False:
            return "No upcoming games found."
        page = self.get_next_game_page()
        if page is None:
            return None
        soup = BeautifulSoup(page.text, 'html.parser')
        controls = soup.find('div', {'class': 'mainControls'}).find_all('a')
        line_url = None
        for control in controls:
            if control.get('href').startswith('/schedule/lines'):
                line_url = control.get('href')
        response = self.session.get(f"{self.baseurl}{line_url}", timeout=60)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, 'html.parser')
        lines = {
            'forwards': [
                {
                    'leftwing': self.get_player_in_line_pos(soup, f'fl{i}-lw'),
                    'center': self.get_player_in_line_pos(soup, f'fl{i}-c'),
                    'rightwing': self.get_player_in_line_pos(soup, f'fl{i}-rw'),
                } for i in range(1, 5)
            ],
            'defense': [
                {
                    'left': self.get_player_in_line_pos(soup, f'dl{i}-ld'),
                    'right': self.get_player_in_line_pos(soup, f'dl{i}-rd'),
                } for i in range(1, 4)
            ],
            'goalies': [
                self.get_player_in_line_pos(soup, 'gl-1'),
                self.get_player_in_line_pos(soup, 'gl-2'),
            ],
        }
        return self.construct_line_str(lines)

    def construct_line_str(self, lines):
        self._logger.debug("Formatting Lines Text")
        line_str = '---FORWARDS---'
        for line in lines.get('forwards'):
            lw = line.get('leftwing', None)
            rw = line.get('rightwing', None)
            center = line.get('center', None)
            lw = '' if lw is None else lw
            rw = '' if rw is None else rw
            center = '' if center is None else center
            if all(v is None for v in line.values()) is False:
                line_str = '{0}\r\n{1} - {2} - {3}'.format(line_str, lw,
                                                           center, rw)
        line_str = '{0}\r\n---DEFENSE---'.format(line_str)
        for line in lines.get('defense'):
            ld = line.get('left', None)
            rd = line.get('right', None)
            ld = '' if ld is None else ld
            rd = '' if rd is None else rd
            if all(v is None for v in line.values()) is False:
                line_str = '{0}\r\n{1} - {2}'.format(line_str, ld, rd)
        line_str = '{0}\r\n---GOALIES---'.format(line_str)
        for goalie in lines.get('goalies'):
            if goalie is not None:
                line_str = '{0}\r\n{1}'.format(line_str, goalie)
        self._logger.debug("Lines:\n{}".format(line_str))
        return line_str

    def get_player_in_line_pos(self, soup, pos):
        pos_item = soup.find('div', {'data-position': pos})
        if pos_item is None:
            return None
        player_item = pos_item.find('span', {'class': 'playerName'})
        player_num = player_item.span
        player_name = player_num.previous_sibling
        return player_name.strip()

    @log_legacy_errors
    def try_checkin(self, name, status='in'):
        self.login()
        name = self.lookup_rsvp_user(name)
        self._logger.info("RSVPing %s with status '%s'", name, status)
        if self.has_upcoming_game is False:
            return
        page = self.get_next_game_page()
        if page is None:
            return None
        soup = BeautifulSoup(page.text, 'html.parser')
        players = soup.find_all(
            'li', id=lambda x: x and x.startswith('player-'))
        playeritem = None
        for player in players:
            if (player.get('id').endswith(name) or
                    re.search(name.lower(), player.text.lower()) is not None):
                if playeritem is not None:
                    raise rsvptoolexceptions.MultiplePlayersCheckinException(
                        "Multiple Players with same name found")
                playeritem = player
        if playeritem is None:
            raise rsvptoolexceptions.NoPlayerFoundCheckinException(
                "ERROR::Could not find player {0}".format(name))
        checkin = playeritem.find('div', {'class': 'contextualWrapper'})
        checkin_fn = checkin.get('onclick', '')
        params = checkin_fn.split(';')[0].split(')')[0].split('(')[1]
        (teamID, seasonID, gameID, gameKey, playerID,
         ignore, refresh) = params.split(',')
        data = dict(teamID=int(teamID), gameID=int(gameID),
                    seasonID=int(seasonID), playerID=int(playerID),
                    status=str(status), gameKey=gameKey.strip("'"))
        response = self.session.get(
            f"{self.baseurl}{CHECKIN_URL}", params=data, timeout=60)
        response.raise_for_status()
        self._logger.info("Success.")

    @log_legacy_errors
    def get_duty_assignment(self, duty_type="Drinks"):
        self.login()
        if self.has_upcoming_game is False:
            return "No upcoming games found."
        page = self.get_next_game_page()
        if page is None:
            return None
        soup = BeautifulSoup(page.text, 'html.parser')
        duties = soup.find_all('div', {'class': 'duty tooltip'})
        for duty in duties:
            dtype = duty.find('div', {'class': 'type'}).text
            dname = duty.find('div', {'class': 'name'}).text
            if duty_type.lower() == dtype.lower():
                return dname
        return ""

    @log_legacy_errors
    def get_all_duty_assignments(self):
        self.login()
        if self.has_upcoming_game is False:
            return "No upcoming games found."
        page = self.get_next_game_page()
        if page is None:
            return None
        soup = BeautifulSoup(page.text, 'html.parser')
        duties_str = "Assigned Duties:"
        duties = soup.find_all('div', {'class': 'duty tooltip'})
        if duties:
            for duty in duties:
                duties_str = f"{duties_str}\r\n{duty['title']}"
        else:
            duties_str = f"{duties_str}\r\nNo assignments"
        return duties_str


def main():
    assert len(sys.argv) > 2
    logging.basicConfig(level=logging.INFO)
    ba = BenchApp(sys.argv[1], sys.argv[2])
    logging.info(ba.get_next_game_attendees())
    logging.info(ba.get_next_game_attendance())
    logging.info(ba.get_next_game_lines())


if __name__ == '__main__':
    main()
