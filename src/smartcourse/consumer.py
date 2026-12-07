"""The notification consumer. Part A sections 3 and 4.

Runs beside uvicorn, the Temporal worker and the dispatcher, in its own
process:

    uv run python -m smartcourse.consumer

The fourth process, and the first one that *reads* from Kafka. Everything
built before this was the producing half: events are written in the
enrollment's transaction, the dispatcher sends them, and until now nothing
on the other side ever opened them.

One process per consumer group, and that is the design decision in this
file.

Kafka hands each message to exactly one member of a group, and a separate
copy to every *other* group. So two notification consumers share the work -
that is how this scales - while the analytics consumer of Area D must be in
a different group or it would eat half the notifications and see half the
enrollments. Neither failure raises anything. Half the welcome messages
simply never send.

Making the group a property of the *process* rather than a parameter inside
a shared one keeps that impossible to get wrong by accident: Area D adds a
second entry point and a second container, with its own restart, its own
logs and its own consumer lag to watch, and does not touch this file.
"""

import asyncio
import logging
import signal

from smartcourse import events
from smartcourse.config import get_settings
from smartcourse.infra.kafka import KafkaEventConsumer
from smartcourse.services import notifications

logger = logging.getLogger(__name__)

logging.basicConfig(level=logging.INFO)


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """Ask the consumer to finish its current message and exit.

    The same handler the dispatcher installs, for the same reasons: SIGTERM
    is what Docker sends, SIGINT is Ctrl-C, and `add_signal_handler` is the
    correct API and is not implemented on Windows.

    What it buys here is slightly different. The loop checks the flag
    between messages, so a shutdown lands after a commit rather than between
    a handler and its commit - which is the window that produces a duplicate
    on the next start. It cannot remove that window, only make it unlikely.
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            signal.signal(sig, lambda *_: stop.set())


async def main() -> None:
    settings = get_settings()

    consumer = KafkaEventConsumer(
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=settings.kafka_notifications_group,
        # Only the enrollments topic. A notification is about something that
        # happened to a student, and `smartcourse.users` and
        # `smartcourse.courses` carry neither. Subscribing to all three and
        # discarding two would cost a network round trip per published
        # course to decide we had nothing to say.
        topics=[events.TOPIC_ENROLLMENTS],
        auto_offset_reset=settings.kafka_auto_offset_reset,
        poll_timeout_seconds=settings.kafka_poll_timeout_seconds,
    )

    stop = asyncio.Event()
    _install_signal_handlers(stop)

    try:
        await consumer.run(notifications.handle, stop=stop)
    finally:
        # Leaves the group, so the other members rebalance in seconds
        # instead of waiting out the session timeout.
        consumer.close()


if __name__ == "__main__":
    asyncio.run(main())
