"""Fixture e2e tests for protect/events resolvers.

# tool: protect_list_events
# tool: protect_get_event
# tool: protect_get_event_thumbnail
# tool: protect_list_smart_detections
# tool: protect_alarm_get_status
# tool: protect_alarm_list_profiles
# tool: protect_alarm_list_rules
# tool: protect_alarm_get_rule
# tool: protect_alarm_get_catalog
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from uiprotect.exceptions import NvrError
from unifi_core.exceptions import UniFiNotFoundError
from unifi_core.protect.managers.event_manager import EventHistoryPage, EventManager, EventPosition

from tests.graphql.fixtures._helpers import bootstrap, graphql_query, stub_managers


@pytest.mark.asyncio
async def test_protect_events_list(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "events_history"): EventHistoryPage(
                [
                    {
                        "id": "evt1",
                        "type": "motion",
                        "camera_id": "cam1",
                        "start": 1000,
                        "recognized_person_name": "Assigned Person",
                    },
                    {"id": "evt2", "type": "person", "camera_id": "cam1", "start": 2000},
                ],
                None,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ events(controller: "{cid}", limit: 10) {{
            items {{ id type recognizedPersonName }}
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    items = body["data"]["protect"]["events"]["items"]
    assert len(items) == 2
    assert {it["id"] for it in items} == {"evt1", "evt2"}
    assert next(it for it in items if it["id"] == "evt1")["recognizedPersonName"] == "Assigned Person"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "history", "filters", "passed"),
    [
        (
            "events",
            "events_history",
            'eventType: "ring", cameraId: "cam1"',
            {"event_type": "ring", "camera_id": "cam1"},
        ),
        (
            "smartDetections",
            "smart_detections_history",
            'detectionType: "person", minConfidence: 80',
            {"detection_type": "person", "min_confidence": 80, "camera_id": None},
        ),
    ],
)
async def test_protect_event_lists_continue_from_the_cursor(tmp_path, monkeypatch, field, history, filters, passed):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(monkeypatch, {("protect", "event_manager", history): None})
    manager = await app.state.manager_factory.get_domain_manager(None, cid, "protect", "event_manager")
    read = AsyncMock(
        side_effect=[
            EventHistoryPage([{"id": "new", "start": 2000}], EventPosition(2000, "new")),
            EventHistoryPage([{"id": "old", "start": 1000}], None),
        ]
    )
    setattr(manager, history, read)

    async def page(cursor):
        arguments = f'controller: "{cid}", limit: 1, {filters}' + (f', cursor: "{cursor}"' if cursor else "")
        body = await graphql_query(
            app, key, f"{{ protect {{ {field}({arguments}) {{ items {{ id }} nextCursor }} }} }}"
        )
        assert body.get("errors") is None, body
        return body["data"]["protect"][field]

    first = await page(None)
    second = await page(first["nextCursor"])

    assert [first["items"], second["items"]] == [[{"id": "new"}], [{"id": "old"}]]
    assert second["nextCursor"] is None
    assert [call.kwargs for call in read.await_args_list] == [
        {"limit": 1, "before": None, **passed},
        {"limit": 1, "before": EventPosition(2000, "new"), **passed},
    ]


@pytest.mark.asyncio
async def test_protect_event_detail_reports_a_failed_read(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    client = MagicMock()
    client.get_event = AsyncMock(side_effect=NvrError("Request failed - Status: 503 - Reason: restarting"))
    manager = EventManager(MagicMock(client=client))
    stub_managers(monkeypatch, {("protect", "event_manager", "get_event"): None})
    stub = await app.state.manager_factory.get_domain_manager(None, cid, "protect", "event_manager")
    stub.get_event = manager.get_event

    body = await graphql_query(app, key, f'{{ protect {{ event(controller: "{cid}", id: "evt1") {{ id }} }} }}')

    assert "Protect event read failed" in body["errors"][0]["message"]
    assert "restarting" not in str(body)


@pytest.mark.asyncio
async def test_protect_event_detail_is_null_when_the_event_does_not_exist(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(monkeypatch, {("protect", "event_manager", "get_event"): None})
    manager = await app.state.manager_factory.get_domain_manager(None, cid, "protect", "event_manager")
    manager.get_event = AsyncMock(side_effect=UniFiNotFoundError("event", "gone"))

    body = await graphql_query(app, key, f'{{ protect {{ event(controller: "{cid}", id: "gone") {{ id }} }} }}')

    assert body == {"data": {"protect": {"event": None}}}


@pytest.mark.asyncio
async def test_protect_event_detail(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "get_event"): {
                "id": "evt1",
                "type": "motion",
                "camera_id": "cam1",
                "start": 1000,
                "recognized_person_id": "face-group-1",
                "recognized_person_name": "Assigned Person",
            },
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ event(controller: "{cid}", id: "evt1") {{
            id type recognizedPersonId recognizedPersonName
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["protect"]["event"]["id"] == "evt1"
    assert body["data"]["protect"]["event"]["type"] == "motion"
    assert body["data"]["protect"]["event"]["recognizedPersonId"] == "face-group-1"
    assert body["data"]["protect"]["event"]["recognizedPersonName"] == "Assigned Person"


@pytest.mark.asyncio
async def test_protect_event_thumbnail(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "get_event_thumbnail"): {
                "event_id": "evt1",
                "thumbnail_id": "thumb1",
                "thumbnail_available": True,
                "content_type": "image/jpeg",
            },
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ eventThumbnail(controller: "{cid}", eventId: "evt1") {{
            eventId thumbnailAvailable contentType
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["protect"]["eventThumbnail"]["eventId"] == "evt1"
    assert body["data"]["protect"]["eventThumbnail"]["thumbnailAvailable"] is True


@pytest.mark.asyncio
async def test_protect_smart_detections_list(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "smart_detections_history"): EventHistoryPage(
                [
                    {
                        "id": "sd1",
                        "type": "face",
                        "camera_id": "cam1",
                        "start": 1000,
                        "score": 90,
                        "recognized_person_name": "Assigned Person",
                    },
                    {"id": "sd2", "type": "vehicle", "camera_id": "cam1", "start": 2000, "score": 75},
                ],
                None,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ smartDetections(controller: "{cid}", limit: 10) {{
            items {{ id type score recognizedPersonName }}
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    items = body["data"]["protect"]["smartDetections"]["items"]
    assert len(items) == 2
    assert {it["id"] for it in items} == {"sd1", "sd2"}
    assert next(it for it in items if it["id"] == "sd1")["recognizedPersonName"] == "Assigned Person"


@pytest.mark.asyncio
async def test_protect_event_detail_surfaces_plate_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "get_event"): {
                "id": "evt1",
                "type": "smartDetectZone",
                "camera_id": "cam1",
                "start": 1000,
                "recognized_plate_text": "ABC123",
                "recognized_plate_group_id": "plate-group-1",
                "recognized_plate_confidence": 88,
            },
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ event(controller: "{cid}", id: "evt1") {{
            id recognizedPlateText recognizedPlateGroupId recognizedPlateConfidence
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    event = body["data"]["protect"]["event"]
    assert event["recognizedPlateText"] == "ABC123"
    assert event["recognizedPlateGroupId"] == "plate-group-1"
    assert event["recognizedPlateConfidence"] == 88


@pytest.mark.asyncio
async def test_protect_smart_detections_surface_plate_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "event_manager", "smart_detections_history"): EventHistoryPage(
                [
                    {
                        "id": "sd1",
                        "type": "vehicle",
                        "camera_id": "cam1",
                        "start": 1000,
                        "score": 90,
                        "recognized_plate_text": "ABC123",
                        "recognized_plate_group_id": "plate-group-1",
                        "recognized_plate_confidence": 88,
                    },
                ],
                None,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ smartDetections(controller: "{cid}", limit: 10) {{
            items {{ id recognizedPlateText recognizedPlateGroupId recognizedPlateConfidence }}
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    item = body["data"]["protect"]["smartDetections"]["items"][0]
    assert item["recognizedPlateText"] == "ABC123"
    assert item["recognizedPlateGroupId"] == "plate-group-1"
    assert item["recognizedPlateConfidence"] == 88


@pytest.mark.asyncio
async def test_protect_alarm_status(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "alarm_facade", "get_arm_state"): {
                "armed": True,
                "status": "armed_away",
                "active_profile_id": "prof1",
                "active_profile_name": "Away",
                "profile_count": 2,
            },
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmStatus(controller: "{cid}") {{
            armed status activeProfileName
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmStatus"]
    assert result["armed"] is True
    assert result["status"] == "armed_away"
    assert result["activeProfileName"] == "Away"


@pytest.mark.asyncio
async def test_protect_alarm_list_profiles(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "alarm_facade", "list_profiles"): (
                [
                    {
                        "id": "prof1",
                        "name": "Away",
                        "state": "armed",
                        "state_set_at": "2026-09-04T12:00:00Z",
                        "id_family": "alarm_manager_v2",
                        "arm_compatible": False,
                    },
                    {
                        "id": "prof2",
                        "name": "Home",
                        "state": "disarmed",
                        "state_set_at": "2026-09-04T13:00:00Z",
                        "id_family": "alarm_manager_v2",
                        "arm_compatible": False,
                    },
                ],
                True,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmProfiles(controller: "{cid}") {{
            count
            profiles
            complete
            coverageNotice
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmProfiles"]
    assert result["count"] == 2
    assert result["complete"] is True
    assert result["coverageNotice"] is None
    assert {p["id"] for p in result["profiles"]} == {"prof1", "prof2"}
    away = next(p for p in result["profiles"] if p["id"] == "prof1")
    assert away["state"] == "armed"
    assert away["state_set_at"] == "2026-09-04T12:00:00Z"
    assert away["id_family"] == "alarm_manager_v2"
    assert away["arm_compatible"] is False


@pytest.mark.asyncio
async def test_protect_alarm_list_profiles_marks_incomplete_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {("protect", "alarm_facade", "list_profiles"): ([], False)},
    )

    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmProfiles(controller: "{cid}") {{
            count profiles complete coverageNotice
        }} }}
    }}''',
    )

    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmProfiles"]
    assert result["count"] == 0
    assert result["profiles"] == []
    assert result["complete"] is False
    assert "v2-only profile fields" in result["coverageNotice"]


@pytest.mark.asyncio
async def test_protect_alarm_list_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            # facade returns (canonical_rules, complete)
            ("protect", "alarm_facade", "list_rules"): (
                [
                    {"id": "rule1", "title": "Arrival", "enabled": True},
                    {"id": "rule2", "title": "Departure", "enabled": True},
                ],
                True,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmRules(controller: "{cid}") {{
            count
            rules
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmRules"]
    assert result["count"] == 2
    assert {r["id"] for r in result["rules"]} == {"rule1", "rule2"}


@pytest.mark.asyncio
async def test_protect_alarm_get_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            # facade returns (canonical_rule, complete)
            ("protect", "alarm_facade", "get_rule"): (
                {
                    "id": "rule1",
                    "title": "Test Camera Vehicle Arrival",
                    "enabled": True,
                    "scope": {"sources": [{"device": "AABBCCDDEEFF", "type": "include"}]},
                },
                True,
            ),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmRule(controller: "{cid}", id: "rule1") {{
            id
            title
            enabled
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmRule"]
    assert result["id"] == "rule1"
    assert result["title"] == "Test Camera Vehicle Arrival"
    assert result["enabled"] is True


_WEBHOOK_ACTION = {
    "type": "HTTP_REQUEST",
    "metadata": {
        "url": "https://hooks.example.test/api/webhook/abc123secret",
        "method": "POST",
        "headers": [{"name": "Authorization", "value": "Bearer s3cr3t"}],
    },
}


@pytest.mark.asyncio
async def test_protect_alarm_rules_redact_webhook_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    rule = {"id": "rule1", "title": "Webhook", "enabled": True, "actions": [_WEBHOOK_ACTION]}
    stub_managers(
        monkeypatch,
        {
            ("protect", "alarm_facade", "get_rule"): (rule, True),
            ("protect", "alarm_facade", "list_rules"): ([rule], True),
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{
            alarmRule(controller: "{cid}", id: "rule1") {{ actions }}
            alarmRules(controller: "{cid}") {{ rules }}
        }}
    }}''',
    )
    assert body.get("errors") is None, body
    text = str(body)
    assert "abc123secret" not in text
    assert "s3cr3t" not in text
    metadata = body["data"]["protect"]["alarmRule"]["actions"][0]["metadata"]
    assert metadata["url"] == "***REDACTED***"
    assert metadata["headers"] == [{"name": "Authorization", "value": "***REDACTED***"}]
    assert metadata["method"] == "POST"
    listed = body["data"]["protect"]["alarmRules"]["rules"][0]["actions"][0]["metadata"]
    assert listed["url"] == "***REDACTED***"


@pytest.mark.asyncio
async def test_protect_alarm_get_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(
        monkeypatch,
        {
            ("protect", "alarm_facade", "list_catalog"): {
                "triggers": [{"trigger_id": "protect:incoming.webhook", "title": "Webhook"}],
                "actions": [{"action_id": "protect:notify", "title": "Notify"}],
                "scope": {"mode": "include"},
            },
        },
    )
    body = await graphql_query(
        app,
        key,
        f'''{{
        protect {{ alarmCatalog(controller: "{cid}") {{
            triggers
            actions
            scope
        }} }}
    }}''',
    )
    assert body.get("errors") is None, body
    result = body["data"]["protect"]["alarmCatalog"]
    assert result["triggers"] == [{"trigger_id": "protect:incoming.webhook", "title": "Webhook"}]
    assert result["actions"] == [{"action_id": "protect:notify", "title": "Notify"}]
    assert result["scope"] == {"mode": "include"}


@pytest.mark.asyncio
async def test_protect_alarm_get_catalog_none_is_null(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(monkeypatch, {("protect", "alarm_facade", "list_catalog"): None})
    body = await graphql_query(
        app,
        key,
        f'''{{ protect {{ alarmCatalog(controller: "{cid}") {{ triggers }} }} }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["protect"]["alarmCatalog"] is None


@pytest.mark.asyncio
async def test_protect_alarm_get_catalog_passes_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    app, key, cid = await bootstrap(tmp_path, product="protect")
    stub_managers(monkeypatch, {})
    facade = MagicMock()
    facade.list_catalog = AsyncMock(return_value={"triggers": [], "actions": [], "scope": {}})

    async def _get_domain_manager(self, session, controller_id, product, attr_name, *, site=None):
        return facade

    monkeypatch.setattr("unifi_api.services.managers.ManagerFactory.get_domain_manager", _get_domain_manager)
    body = await graphql_query(
        app,
        key,
        f'''{{ protect {{ alarmCatalog(controller: "{cid}", search: "webhook", includeSchemas: true) {{
            triggers
        }} }} }}''',
    )
    assert body.get("errors") is None, body
    assert body["data"]["protect"]["alarmCatalog"]["triggers"] == []
    facade.list_catalog.assert_awaited_once_with(search="webhook", include_schemas=True)
