import argparse
import random
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))

from utils.epic_generator import generate_demo_voters
from utils.hash_generator import generate_vote_hash
from utils.security import hash_identifier, hash_password

DB_PATH = ROOT_DIR / "database" / "evm_voting.db"

PARTIES = [
    ("BJP", "Lotus"),
    ("INC", "Hand"),
    ("NCP", "Clock"),
    ("Shiv Sena", "Bow & Arrow"),
    ("AAP", "Broom"),
    ("Independent", "None"),
]

ELECTIONS = [
    ("Maharashtra", "Pune", "Pune Lok Sabha", "MP", "Lok Sabha"),
    ("Maharashtra", "Mumbai", "Mumbai South", "MP", "Lok Sabha"),
    ("Delhi", "New Delhi", "Delhi Central", "MP", "Lok Sabha"),
    ("Maharashtra", "Pune", "Shivajinagar", "MLA", "Vidhan Sabha"),
    ("Maharashtra", "Pune", "Kothrud", "MLA", "Vidhan Sabha"),
    ("Maharashtra", "Pune", "Karvenagar", "MLA", "Vidhan Sabha"),
    ("Maharashtra", "Pune", "Kothrud Ward", "Nagar Sevak", "Municipal Corporation"),
    ("Maharashtra", "Pune", "Baner Ward", "Nagar Sevak", "Municipal Corporation"),
    ("Maharashtra", "Pune", "Aundh Ward", "Nagar Sevak", "Municipal Corporation"),
]

CANDIDATES = [
    ("Rajesh Patil", "BJP", "Pune Lok Sabha", "Lok Sabha"),
    ("Sneha Kulkarni", "INC", "Pune Lok Sabha", "Lok Sabha"),
    ("Akash Joshi", "AAP", "Pune Lok Sabha", "Lok Sabha"),
    ("Pratik Deshmukh", "Independent", "Pune Lok Sabha", "Lok Sabha"),
    ("Aarav Mehta", "BJP", "Mumbai South", "Lok Sabha"),
    ("Neha Shah", "INC", "Mumbai South", "Lok Sabha"),
    ("Rohan More", "Shiv Sena", "Mumbai South", "Lok Sabha"),
    ("Karan Jain", "AAP", "Mumbai South", "Lok Sabha"),
    ("Ankit Verma", "BJP", "Delhi Central", "Lok Sabha"),
    ("Priya Khanna", "INC", "Delhi Central", "Lok Sabha"),
    ("Rakesh Jain", "AAP", "Delhi Central", "Lok Sabha"),
    ("Deepak Malhotra", "Independent", "Delhi Central", "Lok Sabha"),
    ("Nikhil Shinde", "BJP", "Shivajinagar", "Vidhan Sabha"),
    ("Amit Deshpande", "INC", "Shivajinagar", "Vidhan Sabha"),
    ("Rohit Jadhav", "NCP", "Shivajinagar", "Vidhan Sabha"),
    ("Rohan More", "Independent", "Shivajinagar", "Vidhan Sabha"),
    ("Pooja Patil", "BJP", "Kothrud", "Vidhan Sabha"),
    ("Sagar Kulkarni", "INC", "Kothrud", "Vidhan Sabha"),
    ("Manish Pawar", "AAP", "Kothrud", "Vidhan Sabha"),
    ("Sonal Kale", "NCP", "Kothrud", "Vidhan Sabha"),
    ("Vivek Gokhale", "BJP", "Karvenagar", "Vidhan Sabha"),
    ("Tanvi Jagtap", "INC", "Karvenagar", "Vidhan Sabha"),
    ("Nandini Patwardhan", "AAP", "Karvenagar", "Vidhan Sabha"),
    ("Harsh Jadhav", "Independent", "Karvenagar", "Vidhan Sabha"),
    ("Pooja Patil", "BJP", "Kothrud Ward", "Municipal Corporation"),
    ("Sagar Kulkarni", "INC", "Kothrud Ward", "Municipal Corporation"),
    ("Manish Pawar", "AAP", "Kothrud Ward", "Municipal Corporation"),
    ("Kavita Kale", "BJP", "Baner Ward", "Municipal Corporation"),
    ("Ritu Pawar", "INC", "Baner Ward", "Municipal Corporation"),
    ("Aadesh More", "Independent", "Baner Ward", "Municipal Corporation"),
    ("Sneha Jadhav", "BJP", "Aundh Ward", "Municipal Corporation"),
    ("Amit Patwardhan", "INC", "Aundh Ward", "Municipal Corporation"),
    ("Pranav Deshmukh", "AAP", "Aundh Ward", "Municipal Corporation"),
]

DEMO_DISTRIBUTION = {
    ("Pune Lok Sabha", "Rajesh Patil"): 41,
    ("Pune Lok Sabha", "Sneha Kulkarni"): 36,
    ("Pune Lok Sabha", "Akash Joshi"): 14,
    ("Pune Lok Sabha", "Pratik Deshmukh"): 9,
}


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(conn: sqlite3.Connection, table_name: str, column_name: str, definition: str) -> None:
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})")}
    if column_name not in columns:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")
        conn.commit()


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS Voters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            voter_id TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            aadhaar TEXT NOT NULL UNIQUE,
            dob TEXT NOT NULL,
            state TEXT,
            city TEXT,
            constituency TEXT,
            password_hash TEXT NOT NULL,
            has_voted INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS Parties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            party_name TEXT NOT NULL UNIQUE,
            symbol TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS Elections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            state TEXT NOT NULL,
            city TEXT NOT NULL,
            constituency TEXT NOT NULL,
            post TEXT NOT NULL,
            election_type TEXT NOT NULL,
            UNIQUE(state, city, constituency, post, election_type)
        );

        CREATE TABLE IF NOT EXISTS Candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            party_id INTEGER NOT NULL,
            election_id INTEGER,
            constituency TEXT,
            FOREIGN KEY (party_id) REFERENCES Parties(id),
            FOREIGN KEY (election_id) REFERENCES Elections(id)
        );

        CREATE TABLE IF NOT EXISTS Votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_id INTEGER NOT NULL,
            vote_hash TEXT NOT NULL UNIQUE,
            timestamp TEXT NOT NULL,
            FOREIGN KEY (candidate_id) REFERENCES Candidates(id)
        );

        CREATE TABLE IF NOT EXISTS VoterElectionStatus (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            voter_id INTEGER NOT NULL,
            election_id INTEGER NOT NULL,
            voted_at TEXT NOT NULL,
            UNIQUE(voter_id, election_id),
            FOREIGN KEY (voter_id) REFERENCES Voters(id),
            FOREIGN KEY (election_id) REFERENCES Elections(id)
        );
        """
    )
    conn.commit()

    ensure_column(conn, "Voters", "state", "TEXT")
    ensure_column(conn, "Voters", "city", "TEXT")
    ensure_column(conn, "Voters", "constituency", "TEXT")
    ensure_column(conn, "Candidates", "election_id", "INTEGER")


def migrate_existing_voters(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE Voters
        SET state = COALESCE(NULLIF(state, ''), 'Maharashtra'),
            city = COALESCE(NULLIF(city, ''),
                CASE
                    WHEN constituency LIKE '%Mumbai%' THEN 'Mumbai'
                    WHEN constituency LIKE '%Delhi%' THEN 'New Delhi'
                    ELSE 'Pune'
                END
            ),
            constituency = COALESCE(NULLIF(constituency, ''),
                CASE
                    WHEN city = 'Mumbai' THEN 'Mumbai South'
                    WHEN city = 'New Delhi' THEN 'Delhi Central'
                    ELSE 'Shivajinagar'
                END
            )
        """
    )
    conn.commit()


def migrate_aadhaar_hashes(conn: sqlite3.Connection) -> None:
    """Upgrade Voters.aadhaar to a hashed form.

    Rows that still contain a raw 12-digit Aadhaar are rewritten to the
    (HMAC) hashed form produced by :func:`utils.security.hash_identifier`.

    Rows that already contain a hash digest (unpeppered SHA-256 legacy or
    current HMAC-SHA256) are left intact — we do not have the plaintext to
    re-hash them with the new pepper. The registration path in ``app.py``
    checks duplicate Aadhaar against BOTH the new and legacy digest so
    legacy rows still block re-registration.
    """
    rows = conn.execute("SELECT id, aadhaar FROM Voters").fetchall()
    updates: list[tuple[str, int]] = []

    for row in rows:
        stored_value = (row["aadhaar"] or "").strip()
        if re.fullmatch(r"[0-9]{12}", stored_value):
            updates.append((hash_identifier(stored_value), row["id"]))

    if updates:
        conn.executemany("UPDATE Voters SET aadhaar = ? WHERE id = ?", updates)
        conn.commit()


def seed_parties(conn: sqlite3.Connection) -> None:
    conn.executemany("INSERT OR IGNORE INTO Parties (party_name, symbol) VALUES (?, ?)", PARTIES)
    conn.executemany("UPDATE Parties SET symbol = ? WHERE party_name = ?", [(symbol, name) for name, symbol in PARTIES])
    conn.commit()


def seed_elections(conn: sqlite3.Connection) -> None:
    conn.executemany(
        """
        INSERT OR IGNORE INTO Elections (state, city, constituency, post, election_type)
        VALUES (?, ?, ?, ?, ?)
        """,
        ELECTIONS,
    )
    conn.commit()


def seed_candidates(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM Candidates").fetchone()[0]
    valid_count = conn.execute("SELECT COUNT(*) FROM Candidates WHERE election_id IS NOT NULL").fetchone()[0]

    if count > 0 and valid_count > 0:
        return

    if count > 0 and valid_count == 0:
        conn.execute("DELETE FROM Votes")
        conn.execute("DELETE FROM VoterElectionStatus")
        conn.execute("DELETE FROM Candidates")
        conn.commit()

    party_lookup = {
        row["party_name"]: row["id"]
        for row in conn.execute("SELECT id, party_name FROM Parties").fetchall()
    }
    election_lookup = {
        (row["constituency"], row["election_type"]): row["id"]
        for row in conn.execute("SELECT id, constituency, election_type FROM Elections").fetchall()
    }

    rows_to_insert = []
    for name, party_name, constituency, election_type in CANDIDATES:
        party_id = party_lookup[party_name]
        election_id = election_lookup[(constituency, election_type)]
        rows_to_insert.append((name, party_id, election_id, constituency))

    conn.executemany(
        "INSERT INTO Candidates (name, party_id, election_id, constituency) VALUES (?, ?, ?, ?)",
        rows_to_insert,
    )
    conn.commit()


def seed_voters(conn: sqlite3.Connection, seed_demo_voters_enabled: bool = True) -> None:
    count = conn.execute("SELECT COUNT(*) FROM Voters").fetchone()[0]
    if count > 0:
        migrate_existing_voters(conn)
        return

    if not seed_demo_voters_enabled:
        return

    default_password_hash = hash_password("password123")
    voters = generate_demo_voters(100)
    voter_rows = [
        (
            voter["voter_id"],
            voter["name"],
            hash_identifier(voter["aadhaar"]),
            voter["dob"],
            voter["state"],
            voter["city"],
            voter["constituency"],
            default_password_hash,
            0,
        )
        for voter in voters
    ]

    conn.executemany(
        """
        INSERT INTO Voters (voter_id, name, aadhaar, dob, state, city, constituency, password_hash, has_voted)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        voter_rows,
    )
    conn.commit()


def seed_demo_votes(conn: sqlite3.Connection) -> None:
    count = conn.execute("SELECT COUNT(*) FROM Votes").fetchone()[0]
    if count > 0:
        return

    candidate_rows = conn.execute(
        """
        SELECT c.id, c.name, e.constituency
        FROM Candidates c
        JOIN Elections e ON e.id = c.election_id
        ORDER BY e.constituency, c.name
        """
    ).fetchall()

    if not candidate_rows:
        return

    rnd = random.Random(20260308)
    vote_records: list[tuple[int, str, str]] = []

    cursor_time = datetime.now(timezone.utc) - timedelta(hours=2)
    for row in candidate_rows:
        key = (row["constituency"], row["name"])
        vote_count = DEMO_DISTRIBUTION.get(key)
        if vote_count is None:
            vote_count = rnd.randint(8, 35)

        for _ in range(vote_count):
            cursor_time += timedelta(seconds=7)
            timestamp = cursor_time.isoformat(timespec="seconds")
            vote_hash, _ = generate_vote_hash(row["id"], row["constituency"], timestamp=timestamp)
            vote_records.append((row["id"], vote_hash, timestamp))

    conn.executemany(
        "INSERT INTO Votes (candidate_id, vote_hash, timestamp) VALUES (?, ?, ?)",
        vote_records,
    )
    conn.commit()


def init_database(
    reset: bool = False,
    seed_demo_votes_enabled: bool = True,
    seed_demo_voters_enabled: bool = True,
) -> None:
    if reset and DB_PATH.exists():
        DB_PATH.unlink()

    conn = get_connection()
    try:
        create_tables(conn)
        migrate_existing_voters(conn)
        migrate_aadhaar_hashes(conn)
        seed_parties(conn)
        seed_elections(conn)
        seed_candidates(conn)
        seed_voters(conn, seed_demo_voters_enabled=seed_demo_voters_enabled)
        if seed_demo_votes_enabled:
            seed_demo_votes(conn)
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize SQLite database for EVM system")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing DB and recreate tables + seed data",
    )
    parser.add_argument(
        "--no-demo-votes",
        action="store_true",
        help="Initialize schema/data without prefilled demo votes",
    )
    parser.add_argument(
        "--no-demo-voters",
        action="store_true",
        help="Initialize schema/data without preloaded demo voter accounts",
    )
    args = parser.parse_args()

    init_database(
        reset=args.reset,
        seed_demo_votes_enabled=not args.no_demo_votes,
        seed_demo_voters_enabled=not args.no_demo_voters,
    )
    print(f"Database initialized at: {DB_PATH}")


if __name__ == "__main__":
    main()
