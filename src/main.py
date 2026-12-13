import asyncio

from apify import Actor

from .trials import search


async def publish(actor, records):
    if not actor.is_at_home() or actor.get_charging_manager().get_pricing_info().pricing_model != 'PAY_PER_EVENT':
        if records:
            await actor.push_data(records)
        return len(records)
    for index, row in enumerate(records):
        result = await actor.charge('study-found', count=1, idempotency_key='study-' + row['nctId'])
        if not result.charged_count:
            return index
        await actor.push_data(row)
        if result.event_charge_limit_reached:
            return index + 1
    return len(records)


async def main():
    async with Actor:
        rows = await search(await Actor.get_input())
        count = await publish(Actor, rows)
        Actor.log.info('Published %d studies', count)


if __name__ == '__main__':
    asyncio.run(main())
