import os
import stat
from pathlib import Path

from rollcall.cli import main
from rollcall.dashboard import collect_dashboard, render_dashboard, write_dashboard
from rollcall.storage import Store


SECRET_MARKERS = (
    "bot_token_hash",
    "claim_secret",
    "rc_bot_",
    "rc_admin_",
    "rc_claim_",
    "key_hash",
)


def add(store, aid, **kwargs):
    fields = dict(
        name=aid.replace("-", " ").title(),
        purpose="Monitor the swimming pool and report chemistry.",
        owner="Carlos Gomez",
        section="Home",
        connectors=["iAquaLink"],
        accounts=["pool-account"],
    )
    fields.update(kwargs)
    return store.register(aid, fields)


def test_dashboard_groups_agents_and_token_state(store):
    created = add(store, "pool-one")
    token = created["bot_token"]
    add(
        store, "pool-two",
        name="Pool Helper",
        purpose="Monitor the swimming pool chemistry and pumps.",
        owner="Alex Rivera",
        section="Home",
        connectors=["iAquaLink", "gmail"],
    )
    add(
        store, "mail-one",
        name="Inbox Bot",
        purpose="Sort family mail.",
        owner="Carlos Gomez",
        section="Family",
        connectors=["gmail"],
    )
    store.set_status("pool-one", "active")
    store.report_usage("pool-one", "gmail", "list")
    html = render_dashboard(collect_dashboard(store))
    assert "Agents by section and owner" in html
    assert "Overlap clusters" in html
    assert "Blast radius per connector" in html
    assert "Access vs use" in html
    assert "Pool-One" in html or "pool-one" in html
    assert "has token" in html
    assert "Carlos Gomez" in html
    assert "Alex Rivera" in html
    assert "Family" in html
    assert "iAquaLink" in html
    assert token not in html
    for marker in SECRET_MARKERS:
        assert marker not in html
    digest = store._connect().execute(
        "SELECT bot_token_hash FROM agents WHERE agent_id = 'pool-one'"
    ).fetchone()[0]
    assert digest
    assert digest not in html


def test_dashboard_cli_writes_private_html(store, db_path, tmp_path, capsys):
    created = add(store, "pool-one")
    key = store.create_admin_key("reader", "read")
    out = tmp_path / "dash.html"
    assert main(["dashboard", "--out", str(out)]) == 0
    captured = capsys.readouterr()
    html = out.read_text(encoding="utf-8")
    assert "Wrote dashboard" in captured.out
    assert created["bot_token"] not in html
    assert created["bot_token"] not in captured.out
    assert key not in html
    assert key not in captured.out
    assert "has token" in html
    assert "Content-Security-Policy" in html
    assert "default-src" in html
    assert "none" in html
    assert "script-src" not in html
    assert "unsafe-inline" not in html
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    for marker in SECRET_MARKERS:
        assert marker not in html


def test_token_states_never_return_hashes(store):
    created = add(store, "pool-one")
    store.revoke_bot_token("pool-one")
    add(store, "pool-two")
    states = store.token_states()
    assert states["pool-one"] == "revoked"
    assert states["pool-two"] == "issued"
    dumped = str(states)
    assert created["bot_token"] not in dumped
    row = store._connect().execute(
        "SELECT bot_token_hash FROM agents WHERE agent_id = 'pool-two'"
    ).fetchone()[0]
    assert row not in dumped


def test_write_dashboard_escapes_html(store, tmp_path):
    add(store, "pool-one", name='Pool <script>alert(1)</script>')
    html = write_dashboard(store, str(tmp_path / "dash.html"))
    assert "<script>alert(1)</script>" not in html
    assert "Pool &lt;script&gt;alert(1)&lt;/script&gt;" in html
