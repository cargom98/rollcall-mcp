import pytest

from rollcall import validation as v
from rollcall.similarity import blast, cosine, jaccard, overlaps, route
from rollcall.validation import RollcallError


@pytest.mark.parametrize("secret", [
    "sk-proj-abc123",
    "sk-ant-example123",
    "ghp_example123",
    "github_pat_example123",
    "xoxb-123-456",
    "xoxp-123-456",
    "AKIAIOSFODNN7EXAMPLE",
    "password=hunter2",
    '{"api_key": "abc"}',
    "token: abc",
    "a8F3kL9qZ2mX7pR4tW6yB1nC5vD0sH8j",
    "0123456789abcdef0123456789abcdef",
    "https://user:pass@example.com/path",
    "Bearer abcdefghijklmnop",
    "-----BEGIN PRIVATE KEY-----",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature",
])
def test_rejects_secrets_without_echo(store, secret):
    with pytest.raises(RollcallError) as exc:
        store.register("bot", dict(name="Bot", purpose="Test bot.", owner="Owner", section="GM", accounts=[secret]))
    assert secret not in str(exc.value)
    assert store.list_agents() == []


@pytest.mark.parametrize("field", ["password", "apiKey", "client_secret", "access_token", "credentials", "private-key"])
def test_rejects_secret_field_names(field):
    with pytest.raises(RollcallError, match="secrets"):
        v.profile_fields({field: "x"})
    with pytest.raises(RollcallError, match="secrets"):
        v.profile_fields({"routines": [{"name": "daily", "schedule": "daily", field: "x"}]})


def test_normal_values_and_uuid():
    uid = "00000000-1111-2222-3333-444444444444"
    assert v.agent_id("d7ab2acd-67e3-4c6a-b12e-0b1f8afa2f89")
    assert v.agent_id(uid)
    v.screen({"agent_id": uid, "caller_agent_id": uid, "change_id": 1})
    v.screen({"caller_agent_id": uid})
    data = v.profile_fields({
        "name": "Home · Pool",
        "purpose": "Monitor the pool, e.g. check temperature. Report risk-based problems.",
        "connectors": ["user-google-search-console"],
        "accounts": ["Personal Gmail", "Personal Gmail"],
        "data_classes": ["credentials_access", "family"],
        "routines": [{"name": "Morning check", "schedule": "0 9 * * 1-5"}],
    })
    assert data["accounts"] == ["Personal Gmail"]
    assert data["data_classes"] == ["credentials_access", "family"]


@pytest.mark.parametrize("data", [
    {"unknown": "x"},
    {"status": "active"},
    {"agent_id": "other"},
    {"name": "x" * 121},
    {"purpose": "one two " * 100},
    {"purpose": "First sentence. Second sentence. Third sentence."},
    {"name": ""},
    {"owner": 12},
    {"section": None},
    {"connectors": "gmail"},
    {"connectors": ["gmail"] * 51},
    {"accounts": ["label" + chr(10) + "second"]},
    {"data_classes": ["secret-data"]},
    {"routines": [{"name": "daily"}]},
    {"routines": [{"name": "daily", "schedule": "daily", "section": "GM"}]},
    {"can_spend": "false"},
    {"can_send_external": 1},
    {"review_by": "2027-02-30"},
    {"review_by": "20270101"},
    {"name": "ghp" + "_embedded​value"},
])
def test_invalid_profiles(data):
    with pytest.raises(RollcallError):
        v.profile_fields(data)


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "2", 1_000_001])
def test_invalid_usage_counts(store, count):
    with pytest.raises(RollcallError):
        store.report_usage("bot", "gmail", "search", count)


@pytest.mark.parametrize("bad", ["", "x" * 129, "has space", "-leading"])
def test_invalid_agent_ids(bad):
    with pytest.raises(RollcallError):
        v.agent_id(bad)


def agent(aid, name, purpose, section="GM", status="active", connectors=(), accounts=()):
    return dict(
        agent_id=aid, name=name, purpose=purpose, section=section, status=status,
        connectors=list(connectors), accounts=list(accounts),
    )


def test_routing_returns_top_three_active_minimal_results():
    agents = [
        agent("pool", "Pool", "Monitor swimming pool temperature.", "Home", connectors=["iAquaLink"], accounts=["Private pool account"]),
        agent("blog1", "Blog writer", "Write technical blog articles."),
        agent("blog2", "Blog editor", "Edit technical blog articles."),
        agent("blog3", "Articles", "Publish technical blog articles."),
        agent("blog4", "Drafts", "Draft blog articles."),
        agent("pending", "Blog", "Write technical blog articles.", status="pending"),
        agent("retired", "Blog", "Write technical blog articles.", status="retired"),
    ]
    result = route(agents, "Write technical blog articles")
    assert len(result) == 3
    assert result[0]["agent_id"] == "blog1"
    assert result == sorted(result, key=lambda x: -x["score"])
    for item in result:
        assert set(item) == {"agent_id", "name", "purpose", "score"}
        assert item["agent_id"] not in {"pending", "retired", "pool"}
    assert route(agents, "astronomy") == []
    assert route([], "blog") == []
    assert route(agents, "the and") == []


def test_similarity_primitives():
    assert cosine({}, {"a": 1}) == 0
    assert cosine({"a": 1}, {"a": 1}) == 1
    assert jaccard(set(), set()) == 0
    assert jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)


def test_overlaps():
    agents = [
        agent("a", "Hotel A", "Find hotel rooms.", connectors=["Marriott"], accounts=["Personal Marriott"]),
        agent("b", "Hotel B", "Find hotel rooms.", connectors=["marriott"], accounts=["personal marriott"]),
        agent("c", "Pool", "Check swimming pool.", connectors=["iAquaLink"]),
        agent("d", "Old hotel", "Find hotel rooms.", status="retired", connectors=["Marriott"]),
    ]
    result = overlaps(agents, 0.5)
    assert len(result) == 1
    pair = result[0]
    assert {pair["agent_a"]["agent_id"], pair["agent_b"]["agent_id"]} == {"a", "b"}
    assert pair["score"] == 1
    assert pair["purpose_similarity"] == 1
    assert pair["access_jaccard"] == 1
    assert pair["shared_connectors"] == ["marriott"]
    assert pair["shared_accounts"] == ["personal marriott"]


def test_overlap_distinguishes_connector_and_account_names(store):
    agents = [
        agent("a", "A", "Write articles.", connectors=["shared"]),
        agent("b", "B", "Write articles.", accounts=["shared"]),
    ]
    pair = overlaps(agents, 0)[0]
    assert pair["access_jaccard"] == 0
    assert pair["score"] == pytest.approx(0.7)


@pytest.mark.parametrize("threshold", [-0.1, 1.1, float("nan"), float("inf"), True, "0.5"])
def test_invalid_thresholds(store, threshold):
    with pytest.raises(RollcallError):
        store.find_overlaps(threshold)


def test_blast_radius():
    a = agent("a", "A", "Test.", connectors=["x"])
    a.update(data_classes=["public"], can_send_external=False, can_spend=False)
    assert blast(a)["score"] == 3
    a.update(
        data_classes=["credentials_access", "financial", "health"],
        can_send_external=True, can_spend=True,
        connectors=[f"connector-{i}" for i in range(20)],
    )
    result = blast(a)
    assert result["score"] == 100
    assert result["level"] == "high"
    assert result["breakdown"] == {
        "data": 30, "can_send_external": 15, "can_spend": 25, "connectors": 30
    }


def test_markdown_export_escapes_content(store):
    store.register('bot', dict(name='Bot | name', purpose='Write <b>posts</b>.', owner='Owner', section='GM'))
    output = store.export('md')
    assert 'Bot ' + chr(92) + '| name' in output
    assert '<b>' not in output
