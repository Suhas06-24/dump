from __future__ import annotations

import random
from datetime import date

EPIC_PREFIXES = {
    "Maharashtra": "MH12AB",
    "Delhi": "DL08XY",
}

AREAS = [
    ("Maharashtra", "Pune", "Shivajinagar"),
    ("Maharashtra", "Pune", "Kothrud"),
    ("Maharashtra", "Pune", "Karvenagar"),
    ("Maharashtra", "Pune", "Baner"),
    ("Maharashtra", "Pune", "Aundh"),
    ("Maharashtra", "Mumbai", "Mumbai South"),
    ("Delhi", "New Delhi", "Delhi Central"),
]

FIRST_NAMES = [
    "Rahul", "Sneha", "Akash", "Nikhil", "Anjali", "Rohit", "Pooja", "Sagar", "Kavita", "Amit",
    "Rajesh", "Priya", "Vivek", "Ritu", "Manish", "Tanvi", "Nandini", "Kunal", "Meera", "Arjun",
    "Harsh", "Pratik", "Rohan", "Isha", "Aditya", "Aditi", "Swati", "Deepak", "Irfan", "Anita",
]

LAST_NAMES = [
    "Patil", "Kulkarni", "Deshmukh", "Shinde", "Pawar", "More", "Jadhav", "Patwardhan", "Kale", "Deshpande",
    "Joshi", "Shah", "Verma", "Nair", "Jain", "Trivedi", "Malhotra", "Vyas", "Bose", "Mishra",
]


def _build_name_pool() -> list[str]:
    return [f"{first} {last}" for first in FIRST_NAMES for last in LAST_NAMES]


def generate_demo_voters(count: int = 100) -> list[dict[str, str]]:
    """Generate deterministic demo voters with EPIC-style IDs and area fields."""
    if count < 10:
        raise ValueError("count must be at least 10")

    voters: list[dict[str, str]] = [
        {"voter_id": "MH12AB100001", "name": "Rahul Patil", "state": "Maharashtra", "city": "Pune", "constituency": "Shivajinagar", "aadhaar": "700000000001", "dob": "1995-02-14"},
        {"voter_id": "MH12AB100002", "name": "Sneha Kulkarni", "state": "Maharashtra", "city": "Pune", "constituency": "Kothrud", "aadhaar": "700000000002", "dob": "1996-04-09"},
        {"voter_id": "MH12AB100003", "name": "Akash Deshmukh", "state": "Maharashtra", "city": "Pune", "constituency": "Karvenagar", "aadhaar": "700000000003", "dob": "1994-06-22"},
        {"voter_id": "MH12AB100004", "name": "Nikhil Shinde", "state": "Maharashtra", "city": "Pune", "constituency": "Shivajinagar", "aadhaar": "700000000004", "dob": "1993-08-11"},
        {"voter_id": "MH12AB100005", "name": "Anjali Pawar", "state": "Maharashtra", "city": "Pune", "constituency": "Kothrud", "aadhaar": "700000000005", "dob": "1998-03-30"},
        {"voter_id": "MH12AB100006", "name": "Rohit More", "state": "Maharashtra", "city": "Pune", "constituency": "Karvenagar", "aadhaar": "700000000006", "dob": "1997-07-05"},
        {"voter_id": "MH12AB100007", "name": "Pooja Jadhav", "state": "Maharashtra", "city": "Pune", "constituency": "Shivajinagar", "aadhaar": "700000000007", "dob": "1999-01-16"},
        {"voter_id": "MH12AB100008", "name": "Sagar Patwardhan", "state": "Maharashtra", "city": "Pune", "constituency": "Kothrud", "aadhaar": "700000000008", "dob": "1992-12-12"},
        {"voter_id": "MH12AB100009", "name": "Kavita Kale", "state": "Maharashtra", "city": "Pune", "constituency": "Karvenagar", "aadhaar": "700000000009", "dob": "1990-09-19"},
        {"voter_id": "MH12AB100010", "name": "Amit Deshpande", "state": "Maharashtra", "city": "Pune", "constituency": "Shivajinagar", "aadhaar": "700000000010", "dob": "1991-11-08"},
    ]

    rnd = random.Random(20260308)
    name_pool = _build_name_pool()
    used_names = {v["name"] for v in voters}

    sequence = 100011
    aadhaar_counter = 700000000011

    while len(voters) < count:
        state, city, constituency = AREAS[(len(voters) - 10) % len(AREAS)]
        prefix = EPIC_PREFIXES[state]
        voter_id = f"{prefix}{sequence:06d}"

        name = rnd.choice(name_pool)
        if name in used_names:
            continue

        used_names.add(name)
        year = 1975 + (len(voters) % 25)
        month = (len(voters) % 12) + 1
        day = (len(voters) % 28) + 1

        voters.append(
            {
                "voter_id": voter_id,
                "name": name,
                "state": state,
                "city": city,
                "constituency": constituency,
                "aadhaar": f"{aadhaar_counter:012d}",
                "dob": date(year, month, day).isoformat(),
            }
        )
        sequence += 1
        aadhaar_counter += 1

    return voters