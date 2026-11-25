"""Persistência SQLite do bot."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from hlbot.models import Decision, Leg, LegState, OrderIntent, OrderResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pernas(
    leader TEXT NOT NULL, coin TEXT NOT NULL, state TEXT NOT NULL, side INTEGER NOT NULL,
    ratio REAL NOT NULL, leader_pos REAL NOT NULL, reason TEXT, ts TEXT NOT NULL,
    PRIMARY KEY(leader, coin));
CREATE TABLE IF NOT EXISTS eventos_lider(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, leader TEXT, coin TEXT,
    old REAL, new REAL, source TEXT);
CREATE TABLE IF NOT EXISTS decisoes(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, leader TEXT, coin TEXT,
    action TEXT, reason TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS ordens(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, coin TEXT, is_buy INTEGER,
    sz REAL, reduce_only INTEGER, increase INTEGER, px REAL, ok INTEGER,
    filled_sz REAL, avg_px REAL, error TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS patrimonio(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, equity REAL NOT NULL);
CREATE TABLE IF NOT EXISTS estado(
    key TEXT PRIMARY KEY, value TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sim_posicoes(
    coin TEXT PRIMARY KEY, size REAL NOT NULL, entry_px REAL NOT NULL, ts TEXT NOT NULL);
"""

_SIM_CASH_KEY = "sim_caixa"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def _exec(self, sql: str, params: tuple = ()) -> None:
        self._conn.execute(sql, params)
        self._conn.commit()

    # pernas
    def load_legs(self) -> dict[tuple[str, str], Leg]:
        rows = self._conn.execute(
            "SELECT leader, coin, state, side, ratio, leader_pos, reason FROM pernas").fetchall()
        return {(r[0], r[1]): Leg(r[0], r[1], LegState(r[2]), r[3], r[4], r[5], r[6])
                for r in rows}

    def save_leg(self, leg: Leg) -> None:
        self._exec(
            "INSERT OR REPLACE INTO pernas(leader, coin, state, side, ratio, leader_pos, reason, ts)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (leg.leader, leg.coin, LegState(leg.state).value, leg.side, leg.ratio,
             leg.leader_pos, leg.reason, _now()))

    def delete_leg(self, leader: str, coin: str) -> None:
        self._exec("DELETE FROM pernas WHERE leader=? AND coin=?", (leader, coin))

    # logs
    def log_leader_event(self, leader: str, coin: str, old: float, new: float,
                         source: str) -> None:
        self._exec(
            "INSERT INTO eventos_lider(ts, leader, coin, old, new, source) VALUES(?,?,?,?,?,?)",
            (_now(), leader, coin, old, new, str(getattr(source, "value", source))))

    def log_decision(self, d: Decision) -> None:
        self._exec(
            "INSERT INTO decisoes(ts, leader, coin, action, reason, detail) VALUES(?,?,?,?,?,?)",
            (_now(), d.leader, d.coin, d.action, d.reason, d.detail))

    def log_order(self, intent: OrderIntent, result: OrderResult, px: float) -> None:
        try:
            raw = json.dumps(result.raw, default=repr)
        except (TypeError, ValueError):
            raw = repr(result.raw)
        self._exec(
            "INSERT INTO ordens(ts, coin, is_buy, sz, reduce_only, increase, px, ok,"
            " filled_sz, avg_px, error, raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (_now(), intent.coin, int(intent.is_buy), intent.sz, int(intent.reduce_only),
             int(intent.increase), px, int(result.ok), result.filled_sz, result.avg_px,
             result.error, raw))

    def log_equity(self, equity: float) -> None:
        self._exec("INSERT INTO patrimonio(ts, equity) VALUES(?,?)", (_now(), equity))

    # estado
    def get_state(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM estado WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_state(self, key: str, value: str) -> None:
        self._exec("INSERT OR REPLACE INTO estado(key, value, ts) VALUES(?,?,?)",
                   (key, value, _now()))

    # simulação
    def load_sim(self) -> tuple[float | None, dict[str, tuple[float, float]]]:
        cash = self.get_state(_SIM_CASH_KEY)
        rows = self._conn.execute("SELECT coin, size, entry_px FROM sim_posicoes").fetchall()
        return (float(cash) if cash is not None else None,
                {r[0]: (r[1], r[2]) for r in rows})

    def save_sim(self, cash: float, positions: dict[str, tuple[float, float]]) -> None:
        ts = _now()
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO estado(key, value, ts) VALUES(?,?,?)",
                               (_SIM_CASH_KEY, repr(float(cash)), ts))
            self._conn.execute("DELETE FROM sim_posicoes")
            self._conn.executemany(
                "INSERT INTO sim_posicoes(coin, size, entry_px, ts) VALUES(?,?,?,?)",
                [(c, sz, px, ts) for c, (sz, px) in positions.items()])

    def close(self) -> None:
        self._conn.close()
