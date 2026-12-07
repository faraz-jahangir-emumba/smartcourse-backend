"""What to tell a student when something happens to their enrollment.

Part A section 3: *"Notifications may need to be triggered (e.g. 'Welcome to
the course')"*, and section 4 lists sending them among the behaviours that
*"should run independently from the main user flows"*. Independently is the
requirement. Enrollment returns 201 as soon as the row and its event commit;
everything in this file happens afterwards, in another process, and a
notification that fails cannot fail the enrollment that caused it.

Nothing here imports Kafka. This module receives an `Envelope` and decides
what, if anything, to say about it - which is also why it is trivial to test:
build an envelope, call the function, read the log.

Right now the notification *is* a log line. That is the whole delivery
mechanism, deliberately: the hard parts of a consumer are the offsets, the
duplicates and the failures, and none of them change shape when the last
line becomes an email. Swapping in a real sender is the `Notifier` seam and
its own commit.
"""

import logging

from smartcourse import events
from smartcourse.events import Envelope

logger = logging.getLogger(__name__)


async def handle(envelope: Envelope) -> None:
    """Notify about one enrollment event, if it is one we speak about.

    Routing on `event_type` with an explicit "nothing to say" branch, rather
    than a dict of handlers. Three cases do not need a registry, and the
    `else` is doing real work: `smartcourse.enrollments` carries every
    enrollment event, so this consumer *will* see types it does not care
    about today and *will* see types that do not exist yet.

    Silently ignoring those is the right behaviour and the dangerous one -
    it is indistinguishable from a handler that was never wired up. Hence
    the debug line: invisible in normal running, there the moment somebody
    asks why no email arrived.
    """
    match envelope.event_type:
        case events.STUDENT_ENROLLED:
            _welcome(envelope)
        case events.COURSE_COMPLETED:
            _congratulate(envelope)
        case _:
            logger.debug(
                "no notification for %s %s", envelope.event_type, envelope.event_id
            )


def _welcome(envelope: Envelope) -> None:
    """Part A section 3's "Welcome to the course".

    `data["student_id"]`, not `data.get("student_id")`. The envelope's four
    header fields were checked by the parser; what is inside `data` is only
    meaningful to the consumer that wants it, so this is the right place to
    insist on it. A `.get` would notify nobody about nothing and log the word
    None, and whoever read that line a week later would have no idea which
    event it came from.

    So a missing field raises, and for now that stops the consumer - which is
    exactly the hole FR-18 fills. See KafkaEventConsumer.run.
    """
    logger.info(
        "notify student %s: welcome to course %s (event %s)",
        envelope.data["student_id"],
        envelope.data["course_id"],
        envelope.event_id,
    )


def _congratulate(envelope: Envelope) -> None:
    """FR-15's completion, told to the person who did it."""
    logger.info(
        "notify student %s: you finished course %s (event %s)",
        envelope.data["student_id"],
        envelope.data["course_id"],
        envelope.event_id,
    )
