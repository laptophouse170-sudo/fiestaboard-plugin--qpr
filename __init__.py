"""QPR on a Vestaboard Note: next match, last result, table position, and live coverage."""
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests
from src.plugins.base import PluginBase, PluginResult

TEAM = "334"
BOARD = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.2/scoreboard"
TABLE = "https://site.api.espn.com/apis/v2/sports/soccer/eng.2/standings"
UK = ZoneInfo("Europe/London")
TILE = {"W": "{66}", "D": "{65}", "L": "{63}"}


def get(url, **params):
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    return r.json()


def parse(event):
    comp = event["competitions"][0]
    sides = {c["homeAway"]: c for c in comp["competitors"]}
    h, a = sides["home"], sides["away"]
    status = event["status"]
    return {
        "kick": datetime.fromisoformat(event["date"].replace("Z", "+00:00")),
        "state": status["type"]["state"], "name": status["type"].get("name", ""),
        "clock": status.get("displayClock", "").replace("'", ""),
        "home": h["team"]["abbreviation"], "away": a["team"]["abbreviation"],
        "hid": str(h["team"]["id"]), "aid": str(a["team"]["id"]),
        "hs": int(h.get("score") or 0), "as": int(a.get("score") or 0),
        "details": comp.get("details") or [],
    }


def score(m):
    return f"{m['home']} {m['hs']}-{m['as']} {m['away']}"


def incidents(m):
    """Goals and red cards, oldest first. Returns (lines, has_scorers)."""
    lines, named = [], 0
    for d in m["details"]:
        goal, red = d.get("scoringPlay"), d.get("redCard")
        if not (goal or red):
            continue
        who = (d.get("athletesInvolved") or [{}])[0]
        name = (who.get("shortName") or who.get("displayName") or "").split(". ")[-1].upper()
        if not name:
            continue
        named += bool(goal)
        tag = " RED" if red else " OG" if d.get("ownGoal") else " P" if d.get("penaltyKick") else ""
        minute = d.get("clock", {}).get("displayValue", "").replace("'", "")
        side = m["home"] if str(d.get("team", {}).get("id")) == m["hid"] else m["away"]
        lines.append(f"{side} {minute} {name[:15 - len(side) - len(minute) - len(tag) - 2]}{tag}")
    return lines, named > 0 or m["hs"] + m["as"] == 0


class QprPlugin(PluginBase):
    @property
    def plugin_id(self):
        return "qpr"

    def fetch_data(self):
        try:
            now = datetime.now(timezone.utc)
            span = f"{now - timedelta(days=45):%Y%m%d}-{now + timedelta(days=45):%Y%m%d}"
            matches = [parse(e) for e in get(BOARD, dates=span, limit=1000)["events"]]
            table = None
            try:
                table = get(TABLE)
            except Exception:
                pass
            return self.render(matches, table, now, int(time.time() // 60))
        except Exception as e:
            return PluginResult(available=False, error=str(e))

    def render(self, matches, table, now, tick):
        ours = sorted((m for m in matches if TEAM in (m["hid"], m["aid"])), key=lambda m: m["kick"])
        live = next((m for m in ours if m["state"] == "in"), None)
        done = [m for m in ours if m["state"] == "post" and not any(
            x in m["name"] for x in ("POSTPONED", "CANCELED", "ABANDONED"))]
        coming = [m for m in ours if m["state"] == "pre" and m["kick"] > now - timedelta(hours=1)]
        last, nxt = (done[-1] if done else None), (coming[0] if coming else None)
        before = timedelta(minutes=self.config.get("minutes_before", 30))
        after = timedelta(minutes=self.config.get("minutes_after", 180))

        if live:
            mode, rows = "live", self.live_rows(live, matches, tick)
        elif nxt and nxt["kick"] - now <= before:
            mins = max(0, int((nxt["kick"] - now).total_seconds() // 60))
            mode = "soon"
            rows = [f"{nxt['home']} V {nxt['away']}", f"KICK OFF {nxt['kick'].astimezone(UK):%H%M}",
                    f"IN {mins} MINS" if mins else "ANY MINUTE"]
        elif last and now - last["kick"] <= after:
            lines, _ = incidents(last)
            shown = self.page(lines, tick)
            mode, rows = "full_time", [f"FT {score(last)}", *shown]
        else:
            mode, rows = "idle", [self.next_row(nxt), self.last_row(last), self.position(table)]

        rows = (rows + ["", "", ""])[:3]
        lines = [r if "{" in r else r[:15].center(15) for r in rows]
        return PluginResult(available=True, formatted_lines=lines,
                            data={"block": "\n".join(lines), "mode": mode})

    def page(self, lines, tick):
        """Two lines at a time, moving on each minute."""
        pages = [lines[i:i + 2] for i in range(0, len(lines), 2)] or [[]]
        return pages[tick % len(pages)]

    def live_rows(self, m, matches, tick):
        lines, has_scorers = incidents(m)
        how = self.config.get("live_mode", "auto")
        head = score(m)
        clock = "HT" if "HALFTIME" in m["name"] else m["clock"]
        if how == "detail" or (how == "auto" and has_scorers):
            head = f"{head} {clock}" if len(f"{head} {clock}") <= 15 else head
            return [head, *(self.page(lines, tick) or ["NO GOALS YET"])]
        others = [score(x) for x in matches if x is not m and x["state"] in ("in", "post")
                  and abs(x["kick"] - m["kick"]) < timedelta(hours=3)]
        if not others:
            return [head, clock]
        return [head, *self.page(others, tick)]

    def next_row(self, m):
        if not m:
            return "NO FIXTURE YET"
        home = m["hid"] == TEAM
        opp = m["away"] if home else m["home"]
        k = m["kick"].astimezone(UK)
        return f"{k.day}{k:%b} {opp} {'H' if home else 'A'} {k:%H%M}".upper()

    def last_row(self, m):
        if not m:
            return ""
        home = m["hid"] == TEAM
        us, them = (m["hs"], m["as"]) if home else (m["as"], m["hs"])
        opp = m["away"] if home else m["home"]
        res = "W" if us > them else "L" if us < them else "D"
        text = f"{res} {us}-{them} V {opp}"
        pad = (14 - len(text)) // 2
        return " " * pad + TILE[res] + text + " " * (14 - len(text) - pad)

    def position(self, table):
        try:
            groups = table.get("children") or [table]
            for e in groups[0]["standings"]["entries"]:
                if str(e["team"]["id"]) == TEAM:
                    s = {x["name"]: int(x["value"]) for x in e["stats"] if "value" in x}
                    n = s["rank"]
                    end = "TH" if 10 <= n % 100 <= 20 else {1: "ST", 2: "ND", 3: "RD"}.get(n % 10, "TH")
                    return f"{n}{end} {s['points']}PTS P{s['gamesPlayed']}"
        except Exception:
            pass
        return "TABLE N/A"


Plugin = QprPlugin
