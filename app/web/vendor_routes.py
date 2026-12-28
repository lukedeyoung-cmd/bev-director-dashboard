"""Vendor directory UI: mirrored vendors with contact gaps flagged.

Same shape as the requisition list: a server-rendered table built from
pure analytics functions, login-protected, with the mandatory empty state.
"""

from flask import Blueprint, render_template
from flask_login import login_required

from app.analytics.vendor_directory import vendor_directory
from app.extensions import db

vendor_bp = Blueprint("vendor", __name__)


@vendor_bp.get("/vendors")
@login_required
def directory():
    """Vendor directory: every mirrored vendor, contact gaps flagged."""
    return render_template(
        "vendors.html",
        title="Vendors",
        vendors=vendor_directory(db.session),
    )
