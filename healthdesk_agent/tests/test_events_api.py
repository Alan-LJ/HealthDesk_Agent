import asyncio

from healthdesk_agent.api import create_app
from healthdesk_agent.events import EventBroker


def test_event_broker_encodes_sse():
    async def scenario():
        broker = EventBroker()
        subscriber = broker.subscribe()
        broker.publish("pet_action", {"message": "起来活动一下"})
        event = await asyncio.wait_for(subscriber.queue.get(), timeout=1)
        encoded = broker.encode(event)
        assert "event: pet_action" in encoded
        assert "起来活动一下" in encoded
        broker.unsubscribe(subscriber)

    asyncio.run(scenario())


def test_api_factory_exposes_versioned_routes(tmp_path):
    app = create_app(tmp_path / "agent.db")
    paths = {route.path for route in app.routes}
    assert "/api/v1/ingestion/features" in paths
    assert "/api/v1/agent/run" in paths
    assert "/api/v1/events/stream" in paths
    assert "/api/v1/config/thresholds" in paths
    assert "/api/v1/agent/graph" in paths
    assert "/api/v1/reasoner/status" in paths
    assert "/api/v1/mcp/status" in paths
    app.state.healthdesk.repository.close()
