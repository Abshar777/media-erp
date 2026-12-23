"""The demo's made-up company: ids are the same at every start, so a sign-in outlives a rebuild of the data."""
from datetime import datetime, timedelta, timezone

from bson import ObjectId

from app.models.role import (
    admin_permissions, all_permissions, coordinator_permissions, employee_permissions, team_leader_permissions,
)

ADMIN_ID, SUPER_ROLE_ID = "6a0000000000000000000a01", "6a0000000000000000000b01"
DOMAIN = "brightlane.example"
_BORN = datetime.now(timezone.utc) - timedelta(days=420)


def oid(kind: str, n: int) -> str:
    return f"6a{kind:0>4}{n:018x}"


ROLES = [
    (SUPER_ROLE_ID, "Super Admin", "Everything, everywhere", all_permissions),
    (oid("b", 2), "Admin", "Runs the company's work; cannot change roles", admin_permissions),
    (oid("b", 3), "Coordinator", "Keeps teams, projects and reports moving", coordinator_permissions),
    (oid("b", 4), "Team Leader", "Leads a team: assigns, reviews and approves", team_leader_permissions),
    (oid("b", 5), "Employee", "Works on the tasks given to them", employee_permissions),
]
ROLE = {name: rid for rid, name, *_ in ROLES}

# (name, role, designation)
STAFF = [
    ("Rosalind Keene", "Admin", "Operations Manager"),
    ("Tobias Fennimore", "Coordinator", "Project Coordinator"),
    ("Devika Ranmoor", "Team Leader", "Performance Lead"),
    ("Anselm Whitlock", "Team Leader", "Content Lead"),
    ("Marisol Tenby", "Team Leader", "Video Lead"),
    ("Kofi Adderley", "Team Leader", "Design Lead"),
    ("Linnea Carrow", "Team Leader", "Social Media Lead"),
    ("Joran Pellam", "Employee", "Media Buyer"),
    ("Sunniva Drake", "Employee", "Media Buyer"),
    ("Imran Coldwell", "Employee", "Ads Analyst"),
    ("Petra Longmead", "Employee", "Copywriter"),
    ("Callum Ives", "Employee", "Copywriter"),
    ("Yasmin Orford", "Employee", "SEO Writer"),
    ("Mateo Brandreth", "Employee", "Video Editor"),
    ("Freya Stanmore", "Employee", "Motion Designer"),
    ("Hollis Quayle", "Employee", "Videographer"),
    ("Nerissa Tolland", "Employee", "Graphic Designer"),
    ("Bastian Creed", "Employee", "Graphic Designer"),
    ("Odette Farrow", "Employee", "UI Designer"),
    ("Priyanka Selwood", "Employee", "Community Manager"),
    ("Lucan Merrow", "Employee", "Social Media Executive"),
    ("Thea Winslade", "Employee", "Social Media Executive"),
]
PEOPLE = [(oid("c", i + 1), name, role, job) for i, (name, role, job) in enumerate(STAFF)]
ID = {name.split()[0]: pid for pid, name, *_ in PEOPLE}
NAME = {pid: name for pid, name, *_ in PEOPLE} | {ADMIN_ID: "Demo Admin"}

# (id, name, what it does, colour, leaders, members)
TEAMS = [
    (oid("d", 1), "Performance Marketing", "Paid campaigns on Meta and Google", "#6366f1", ["Devika"], ["Joran", "Sunniva", "Imran"]),
    (oid("d", 2), "Content Studio", "Copy, blogs and scripts", "#10b981", ["Anselm"], ["Petra", "Callum", "Yasmin"]),
    (oid("d", 3), "Video Production", "Shoots, reels and edits", "#f59e0b", ["Marisol"], ["Mateo", "Freya", "Hollis"]),
    (oid("d", 4), "Design", "Creatives, landing pages and brand work", "#ec4899", ["Kofi"], ["Nerissa", "Bastian", "Odette"]),
    (oid("d", 5), "Social Media", "Calendars, posting and community", "#0ea5e9", ["Linnea"], ["Priyanka", "Lucan", "Thea"]),
]


def role_doc(rid: str, name: str, about: str, perms) -> dict:
    return {"_id": ObjectId(rid), "role_name": name, "description": about, "is_system_role": True,
            "permissions": perms(), "created_at": _BORN, "updated_at": _BORN}


def user_doc(uid: str, name: str, role: str, job: str, secret: str, joined: datetime) -> dict:
    return {"_id": ObjectId(uid), "email": f"{name.lower().replace(' ', '.')}@{DOMAIN}", "hashed_password": secret,
            "name": name, "role": "user", "role_id": ROLE[role], "designation": job, "status": "active", "plan": "enterprise",
            "is_active": True, "onboarding_complete": True, "created_at": joined, "updated_at": joined}


_secret = ""


def no_password() -> str:
    """A password nobody knows: the demo is opened from Root, never by typing one."""
    global _secret
    if not _secret:
        import secrets
        from passlib.context import CryptContext
        _secret = CryptContext(schemes=["bcrypt"]).hash(secrets.token_urlsafe(32))
    return _secret


def admin_docs() -> tuple[dict, dict]:
    return user_doc(ADMIN_ID, "Demo Admin", "Super Admin", "Managing Director", no_password(), _BORN), role_doc(*ROLES[0])
