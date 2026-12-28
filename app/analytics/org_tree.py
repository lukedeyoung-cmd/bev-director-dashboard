"""Org-tree analytics: venue beverage rosters as renderable hierarchies.

Pure functions over the session, returning frozen dataclasses — templates
never query. Every member appears exactly once in the output:

- NULL `reports_to_id` is a root (the "reports to nobody" case).
- A parent id that does not resolve inside the roster (deleted manager,
  cross-venue reference the venue page can't see, bad import) is a root.
- A member inside a reporting cycle is a root, and the walk never recurses
  twice into the same member — malformed data renders, it never 500s.
"""

import uuid
from dataclasses import dataclass

import sqlalchemy as sa

from app.models.team import StaffMember
from app.models.venue import Venue


@dataclass(frozen=True)
class StaffNode:
    member_id: uuid.UUID
    name: str
    position: str
    children: tuple["StaffNode", ...] = ()


@dataclass(frozen=True)
class VenueOrgTree:
    venue_id: uuid.UUID
    venue_name: str
    roots: tuple[StaffNode, ...] = ()
    roster_count: int = 0

    @property
    def depth(self) -> int:
        return _node_depth(self.roots)


def _node_depth(nodes: tuple[StaffNode, ...]) -> int:
    if not nodes:
        return 0
    return 1 + max(_node_depth(node.children) for node in nodes)


def _cycle_members(members: list[StaffMember]) -> set[uuid.UUID]:
    """Ids of members whose manager chain never terminates."""
    by_id = {member.id: member for member in members}
    cycles: set[uuid.UUID] = set()
    for member in members:
        seen = {member.id}
        current = by_id.get(member.reports_to_id) if member.reports_to_id else None
        while current is not None:
            if current.id in seen:
                cycles.update(seen)
                break
            seen.add(current.id)
            current = by_id.get(current.reports_to_id) if current.reports_to_id else None
    return cycles


def _build_nodes(
    members: list[StaffMember],
    children_of: dict[uuid.UUID, list[StaffMember]],
    placed: set[uuid.UUID],
) -> tuple[StaffNode, ...]:
    nodes = []
    for member in members:
        if member.id in placed:
            continue
        placed.add(member.id)
        nodes.append(
            StaffNode(
                member_id=member.id,
                name=member.name,
                position=member.position,
                children=_build_nodes(
                    children_of.get(member.id, []), children_of, placed
                ),
            )
        )
    return tuple(nodes)


def venue_org_tree(session, venue_id: uuid.UUID, venue_name: str) -> VenueOrgTree:
    """One venue's roster as a nested tree; every member renders exactly once."""
    members = list(
        session.scalars(
            sa.select(StaffMember)
            .where(StaffMember.venue_id == venue_id, StaffMember.is_active)
            .order_by(StaffMember.name)
        ).all()
    )
    if not members:
        return VenueOrgTree(venue_id=venue_id, venue_name=venue_name)

    by_id = {member.id: member for member in members}
    cycles = _cycle_members(members)

    # Children grouped by resolvable parent; anyone whose parent is missing
    # from the roster (or who sits on a cycle) becomes a root.
    children_of: dict[uuid.UUID, list[StaffMember]] = {}
    roots: list[StaffMember] = []
    for member in members:
        parent = by_id.get(member.reports_to_id) if member.reports_to_id else None
        if parent is None or member.id in cycles:
            roots.append(member)
        else:
            children_of.setdefault(parent.id, []).append(member)

    placed: set[uuid.UUID] = set()
    root_nodes = _build_nodes(roots, children_of, placed)
    return VenueOrgTree(
        venue_id=venue_id,
        venue_name=venue_name,
        roots=root_nodes,
        roster_count=len(members),
    )


def portfolio_org_trees(session) -> list[VenueOrgTree]:
    """Trees for every active venue that has staff, ordered by venue name.

    Venues without staff are omitted here; callers surface them as pending
    rather than hiding them.
    """
    venues = list(
        session.scalars(
            sa.select(Venue).where(Venue.is_active).order_by(Venue.name)
        ).all()
    )
    trees = [
        venue_org_tree(session, venue.id, venue.name)
        for venue in venues
    ]
    return [tree for tree in trees if tree.roster_count]
