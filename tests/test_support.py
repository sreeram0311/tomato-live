"""The AI flow with a fake model, so it runs without a key or internet."""
import asyncio
import os

from app import support

FACTS = {"order_id": 7, "status": "READY", "delay_reason": "NO_RIDER_AVAILABLE",
         "eta_minutes": None}


async def main() -> None:
    os.environ["GEMINI_API_KEY"] = "fake"
    sent = []

    async def fake(model, payload):
        sent.append(payload)
        part = ({"functionCall": {"name": "get_order_facts", "args": {}, "id": "a"}}
                if len(sent) == 1 else {"text": "Your food is ready."})
        return {"candidates": [{"content": {"role": "model", "parts": [part]}}]}

    support.gemini_post = fake
    assert await support.ask_model("where is it?", FACTS) == "Your food is ready."
    assert sent[1]["contents"][-1]["parts"][0]["functionResponse"]["response"] == FACTS

    async def broken(model, payload):
        raise RuntimeError("quota exceeded")

    async def main_busy(model, payload):
        if model == "gemini-3.8-flash":
            raise RuntimeError("503")
        return await fake(model, payload)

    sent.clear()
    support.gemini_post = main_busy
    assert await support.ask_model("where is it?", FACTS) == "Your food is ready."

    support.gemini_post = broken
    assert await support.ask_model("where is it?", FACTS) is None
    assert "no rider has accepted" in support.template_answer(FACTS)
    assert support.delay_reason("PLACED", False, False, 600) == "PAYMENT_PENDING"
    assert support.delay_reason("ACCEPTED", True, False, 60) is None
    from app import support_routes

    async def here(redis, rider_id):
        return (13.01, 80.23)

    support_routes.get_location = here
    order = {"id": 7, "status": "PICKED_UP", "paid": True, "rider_id": 3, "in_stage": 60.0,
             "r_lat": 13.0, "r_lng": 80.2, "c_lat": 13.05, "c_lng": 80.25}
    facts = await support_routes.order_facts(order, None)
    assert facts["eta_minutes"] > 0 and facts["delay_reason"] is None
    print("support tests passed")


if __name__ == "__main__":
    asyncio.run(main())
