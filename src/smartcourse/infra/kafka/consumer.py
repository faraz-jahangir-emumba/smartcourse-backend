"""Reading events back off Kafka.

The mirror of publisher.py, and the only other file that imports
`confluent_kafka`. It polls, hands each message to a handler, and commits the
offset once the handler has returned. Nothing above it knows what a partition
is, what a consumer group is, or that an offset exists.

Two settings in here decide the delivery guarantee for the whole system, and
both are turned off their defaults deliberately. See `KafkaEventConsumer`.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from confluent_kafka import Consumer, KafkaError, KafkaException

from smartcourse.events import Envelope, MalformedEvent, parse

logger = logging.getLogger(__name__)

# What this consumer does with one event. Anything matching this shape will
# do, which is how services/notifications.py stays free of Kafka and how a
# test drives the loop with a list and a lambda.
#
# Returning None means handled - commit it. Raising means not handled, and
# what happens next is the caller's decision, not this file's.
Handler = Callable[[Envelope], Awaitable[None]]


class KafkaEventConsumer:
    """A consumer group member that reads envelopes and commits what it handled.

    The two settings that matter:

    **`enable.auto.commit` is False.** On by default, Kafka commits your
    offset on a five-second timer, in the background, whether or not you have
    finished with the messages it covers. So the bookmark can move past a
    message still being handled, and a crash in that window loses it with
    nothing logged anywhere. Committing by hand after the handler returns is
    what turns that silent loss into a duplicate instead - and a duplicate is
    survivable, because every envelope carries an `event_id`.

    **`auto.offset.reset` is `earliest`.** This only applies to a group that
    has no committed offset yet, which means the first time it ever runs. The
    default, `latest`, would skip everything already on the topic - so a
    consumer added to a system that has been live for a week starts by
    ignoring that week. `earliest` makes a new group read the backlog, which
    is almost always what "I just added a consumer" is supposed to mean.

    There is no `Protocol` for this the way `services/publisher.py` has one,
    because nothing above holds a consumer and calls methods on it. The entry
    point builds one and hands it a handler; the handler is the seam.
    """

    def __init__(
        self,
        *,
        bootstrap_servers: str,
        group_id: str,
        topics: list[str],
        auto_offset_reset: str,
        poll_timeout_seconds: float,
    ) -> None:
        self._consumer = Consumer(
            {
                "bootstrap.servers": bootstrap_servers,
                # Who we are. Kafka divides the partitions of the subscribed
                # topics among the live members of this group, and remembers
                # this group's offsets. A second consumer with a *different*
                # group id gets its own copy of every message; a second one
                # with the same id splits them with us.
                "group.id": group_id,
                "enable.auto.commit": False,
                "auto.offset.reset": auto_offset_reset,
            }
        )
        self._consumer.subscribe(topics)
        self._poll_timeout_seconds = poll_timeout_seconds
        self._topics = topics
        self._group_id = group_id

    async def run(self, handler: Handler, *, stop: asyncio.Event) -> None:
        """Poll until asked to stop, handing each envelope to `handler`.

        The shutdown check is between messages, for the same reason the
        dispatcher's is between passes: a message that has been handled but
        not yet committed will arrive again, and the fewer of those a
        redeploy produces the better.

        A handler that raises is **not** caught here. That is deliberate and
        temporary: for now the exception leaves this loop, the offset is not
        committed, and the process exits non-zero so the failure is loud.
        The alternative a half-finished consumer usually reaches for - catch,
        log, commit, carry on - throws the message away. FR-18 replaces this
        with a `FailedEvent` row, which is the version that both keeps the
        evidence and lets the partition move.
        """
        logger.info(
            "consumer %s subscribed to %s", self._group_id, ", ".join(self._topics)
        )

        while not stop.is_set():
            # poll() blocks in C. On the event loop that would freeze
            # everything else in this process, including the signal handler
            # that sets `stop` - so a Ctrl-C would be ignored for up to the
            # poll timeout. A thread lets librdkafka wait with the GIL
            # released, exactly as the publisher's flush does.
            message = await asyncio.to_thread(
                self._consumer.poll, self._poll_timeout_seconds
            )

            # Not an error: the timeout expired with nothing on the topic.
            # This is the ordinary idle case and happens most of the time.
            if message is None:
                continue

            if message.error() is not None:
                self._log_consumer_error(message.error())
                continue

            try:
                envelope = parse(message.value())
            except MalformedEvent as err:
                # Nothing can be done with these bytes, by this consumer or
                # any future one. Committing past them is the only way the
                # partition moves; the alternative is an infinite loop on one
                # message with every event behind it stuck.
                #
                # This drops the message, which is a real loss and is why it
                # is logged at error. FR-18 is where it stops being a loss:
                # the row goes to `failed_events` first, and then the commit
                # is a record rather than a deletion.
                logger.error(
                    "dropping an unreadable message from %s[%d]@%d: %s",
                    message.topic(),
                    message.partition(),
                    message.offset(),
                    err,
                )
                self._consumer.commit(message=message, asynchronous=False)
                continue

            await handler(envelope)

            # After the handler, never before. This single line is where
            # at-least-once delivery actually lives: everything between the
            # poll and here can happen twice.
            #
            # Synchronous, so a commit that fails raises here rather than
            # being discovered later by a message arriving for the second
            # time. Committing one message at a time costs a round trip per
            # event and is the right trade at this volume - batching offsets
            # widens exactly the window this is closing.
            self._consumer.commit(message=message, asynchronous=False)

        logger.info("consumer %s stopping", self._group_id)

    @staticmethod
    def _log_consumer_error(error: KafkaError) -> None:
        """Report a poll-level error without killing the loop.

        These are about the *connection*, not about a message: a broker
        going away, a rebalance in progress, metadata going stale during a
        restart. librdkafka recovers from them by itself, and a consumer
        that exited on each one would crash-loop through every ordinary
        Kafka restart.

        `_PARTITION_EOF` is not an error at all - it means "you have caught
        up with this partition" - and is only ever delivered if someone
        turns on `enable.partition.eof`. Handled here so that turning it on
        to debug something does not fill the log with false alarms.
        """
        if error.code() == KafkaError._PARTITION_EOF:
            return
        if error.fatal():
            # Fatal means librdkafka has given up on this client entirely;
            # polling again returns the same error forever.
            raise KafkaException(error)
        logger.warning("kafka: %s", error.str())

    def close(self) -> None:
        """Leave the group politely.

        Not just tidiness. `close()` tells the broker we are going, so the
        remaining members rebalance within seconds. Skip it and the group
        waits out `session.timeout.ms` - tens of seconds during which nobody
        is consuming our partitions at all.

        Deliberately not on any protocol, and called by the entry point that
        built this, for the same reason `KafkaPublisher.close` is.
        """
        self._consumer.close()
