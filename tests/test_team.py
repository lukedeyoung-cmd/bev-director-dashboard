"""Team hierarchy tests: tree builder edge cases and both view states."""

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.analytics.org_tree import portfolio_org_trees, venue_org_tree
from app.extensions import db
from app.models import StaffMember, Venue


def _venue(name: str = "Harborline Public House") -> Venue:
    # Mint the id up front: the column default applies at INSERT, but staff
    # rows reference venue.id before any flush.
    return Venue(id=uuid.uuid4(), name=name, code=f"t-{uuid.uuid4().hex[:8]}")


def _staff(venue: Venue, name: str, position: str, reports_to: StaffMember | None = None):
    member = StaffMember(venue_id=venue.id, name=name, position=position, reports_to=reports_to)
    db.session.add(member)
    return member


def _login(client, user):
    return client.post(
        "/login",
        data={"email": user.email, "password": "test-password-123"},
        follow_redirects=False,
    )


# --- Tree builder -----------------------------------------------------------


def test_tree_nests_three_levels(app):
    venue = _venue()
    db.session.add(venue)
    manager = _staff(venue, "Jordan Blake", "Beverage Manager")
    lead = _staff(venue, "Riley Fox", "Bar Lead", reports_to=manager)
    _staff(venue, "Casey Quinn", "Bartender", reports_to=lead)
    db.session.commit()

    tree = venue_org_tree(db.session, venue.id, venue.name)

    assert tree.roster_count == 3
    assert tree.depth == 3
    assert len(tree.roots) == 1
    root = tree.roots[0]
    assert root.name == "Jordan Blake"
    assert [child.name for child in root.children] == ["Riley Fox"]
    assert [leaf.name for leaf in root.children[0].children] == ["Casey Quinn"]


def test_member_reporting_to_nobody_renders_as_its_own_root(app):
    venue = _venue()
    db.session.add(venue)
    _staff(venue, "Jordan Blake", "Beverage Manager")
    _staff(venue, "Sasha Lane", "Sommelier")  # no manager named yet
    db.session.commit()

    tree = venue_org_tree(db.session, venue.id, venue.name)

    assert {node.name for node in tree.roots} == {"Jordan Blake", "Sasha Lane"}
    assert tree.roster_count == 2


def test_dangling_parent_reference_renders_as_root_not_error(app):
    venue = _venue()
    db.session.add(venue)
    casey = _staff(venue, "Casey Quinn", "Bartender")
    # Seed at the column level: setting the relationship would pull the
    # placeholder manager into the session and flush it as an all-NULL row.
    casey.reports_to_id = uuid.uuid4()
    db.session.commit()

    tree = venue_org_tree(db.session, venue.id, venue.name)

    assert len(tree.roots) == 1
    assert tree.roots[0].name == "Casey Quinn"


def test_reporting_cycle_renders_both_members_as_roots(app):
    venue = _venue()
    db.session.add(venue)
    first = StaffMember(venue_id=venue.id, name="Avery Cole", position="Bar Lead")
    second = StaffMember(venue_id=venue.id, name="Morgan Vale", position="Bar Lead")
    db.session.add_all([first, second])
    db.session.commit()
    # Close the loop at the column level: the ORM's unit of work cannot
    # order a mutual self-reference insert (CircularDependencyError), and
    # the views must survive exactly this malformed data.
    db.session.execute(
        sa.update(StaffMember)
        .where(StaffMember.id == first.id)
        .values(reports_to_id=second.id)
    )
    db.session.execute(
        sa.update(StaffMember)
        .where(StaffMember.id == second.id)
        .values(reports_to_id=first.id)
    )
    db.session.commit()

    tree = venue_org_tree(db.session, venue.id, venue.name)

    assert {node.name for node in tree.roots} == {"Avery Cole", "Morgan Vale"}


def test_portfolio_trees_order_venues_by_name_and_skip_empty(app):
    zulu = _venue("Zulu Room")
    alpha = _venue("Alpha Bar")
    quiet = _venue("Empty Lounge")
    db.session.add_all([zulu, alpha, quiet])
    db.session.flush()
    _staff(zulu, "Jordan Blake", "Beverage Manager")
    _staff(alpha, "Riley Fox", "Bar Lead")
    db.session.commit()

    trees = portfolio_org_trees(db.session)

    assert [tree.venue_name for tree in trees] == ["Alpha Bar", "Zulu Room"]
    # The venue with no roster is omitted here — callers surface it as pending.


# --- Views ------------------------------------------------------------------


def test_portfolio_view_renders_trees_per_venue(app, client, user):
    _login(client, user)
    venue = _venue("Harborline Public House")
    db.session.add(venue)
    db.session.flush()
    manager = _staff(venue, "Jordan Blake", "Beverage Manager")
    lead = _staff(venue, "Riley Fox", "Bar Lead", reports_to=manager)
    _staff(venue, "Casey Quinn", "Bartender", reports_to=lead)
    db.session.commit()

    response = client.get("/team")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Harborline Public House" in html
    assert "Jordan Blake" in html and "Riley Fox" in html and "Casey Quinn" in html
    # Three nesting levels: the leaf lives inside two nested .org-tree lists.
    assert html.count("org-tree") >= 3


def test_portfolio_view_empty_state_names_pending(app, client, user):
    _login(client, user)
    db.session.add(_venue("Harborline Public House"))
    db.session.commit()

    response = client.get("/team")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "No team data yet" in html
    assert "pending from Luke" in html


def test_portfolio_view_lists_rosterless_venues_as_pending(app, client, user):
    _login(client, user)
    staffed = _venue("Alpha Bar")
    quiet = _venue("Empty Lounge")
    db.session.add_all([staffed, quiet])
    db.session.flush()
    _staff(staffed, "Riley Fox", "Bar Lead")
    db.session.commit()

    response = client.get("/team")

    html = response.get_data(as_text=True)
    assert "Riley Fox" in html
    assert "Empty Lounge" in html
    assert "pending from Luke" in html


def test_venue_view_renders_tree_and_roster_count(app, client, user):
    _login(client, user)
    venue = _venue("Harborline Public House")
    db.session.add(venue)
    db.session.flush()
    manager = _staff(venue, "Jordan Blake", "Beverage Manager")
    lead = _staff(venue, "Riley Fox", "Bar Lead", reports_to=manager)
    _staff(venue, "Casey Quinn", "Bartender", reports_to=lead)
    db.session.commit()

    response = client.get(f"/venues/{venue.id}/team")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Jordan Blake" in html
    assert "3 people on the roster" in html


def test_venue_view_empty_state_states_pending_from_luke(app, client, user):
    _login(client, user)
    venue = _venue("Harborline Public House")
    db.session.add(venue)
    db.session.commit()

    response = client.get(f"/venues/{venue.id}/team")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "No team data yet for Harborline Public House" in html
    assert "pending from Luke" in html


def test_venue_view_unknown_venue_404s(app, client, user):
    _login(client, user)

    response = client.get(f"/venues/{uuid.uuid4()}/team")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "url", ["/team", f"/venues/{uuid.uuid4()}/team"]
)
def test_team_views_require_login(client, url):
    response = client.get(url, follow_redirects=False)

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_staff_member_persists_reporting_chain(app):
    venue = _venue()
    db.session.add(venue)
    manager = _staff(venue, "Jordan Blake", "Beverage Manager")
    lead = _staff(venue, "Riley Fox", "Bar Lead", reports_to=manager)
    db.session.commit()

    fetched = db.session.scalar(select(StaffMember).where(StaffMember.name == "Riley Fox"))

    assert fetched.reports_to_id == manager.id
    assert [person.name for person in manager.direct_reports] == ["Riley Fox"]
    assert lead.reports_to.name == "Jordan Blake"
