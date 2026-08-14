"""In-memory fixture data for the mock back-office app.

Nothing here is real: names, addresses, and balances are all fabricated. Data lives
only in process memory and resets on restart — there is no persistence layer, so
there is nothing to leak between runs beyond what a given process instance holds.
"""

from __future__ import annotations

import random
import string
from dataclasses import dataclass, field


@dataclass
class Account:
    account_number: str
    account_type: str
    balance: float


@dataclass
class Member:
    member_id: str
    first_name: str
    last_name: str
    address: str
    accounts: list[Account] = field(default_factory=list)

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    def account(self, account_type: str) -> Account | None:
        return next((a for a in self.accounts if a.account_type == account_type), None)


def _seed() -> dict[str, Member]:
    members = [
        Member(
            member_id="10234",
            first_name="Jane",
            last_name="Alvarez",
            address="481 Larkspur Ave, Boise, ID",
            accounts=[
                Account("CHK-10234-01", "Checking", 812.10),
                Account("SAV-10234-01", "Savings", 4210.55),
            ],
        ),
        Member(
            member_id="10777",
            first_name="Wendell",
            last_name="Ozorio",
            address="19 Birchwood Ct, Reno, NV",
            accounts=[
                Account("SAV-10777-01", "Savings", 150.00),
            ],
        ),
        Member(
            member_id="20001",
            first_name="Priya",
            last_name="Natarajan",
            address="732 Ferncliff Rd, Madison, WI",
            accounts=[
                Account("CHK-20001-01", "Checking", 2310.40),
                Account("SAV-20001-01", "Savings", 9899.12),
            ],
        ),
    ]
    return {m.member_id: m for m in members}


MEMBERS: dict[str, Member] = _seed()


def search_members(query: str) -> list[Member]:
    q = query.strip().lower()
    if not q:
        return []
    results = []
    for m in MEMBERS.values():
        if q == m.member_id or q in m.member_id or q in m.full_name.lower():
            results.append(m)
    return results


def get_member(member_id: str) -> Member | None:
    return MEMBERS.get(member_id)


def open_sub_account(member_id: str, account_type: str, initial_deposit: float) -> Account:
    suffix = "".join(random.choices(string.digits, k=2))
    account = Account(
        account_number=f"{account_type[:3].upper()}-{member_id}-{suffix}",
        account_type=account_type,
        balance=initial_deposit,
    )
    MEMBERS[member_id].accounts.append(account)
    return account
