"""Application settings.

Everything configurable is declared here once and read from the environment.
No other module reaches for os.environ, so there is exactly one place to look
for what this application can be told.

Pydantic validates at startup. A missing or malformed setting fails when the
process boots, not at 2am on the first request that happens to need it.
"""

from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Declared once, so the validator below and the default can never drift apart.
DEV_JWT_SECRET = "dev-only-insecure-secret-do-not-use-in-any-real-deployment"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # Ignore variables we do not declare. Without this, any unrelated
        # environment variable would be an error.
        extra="ignore",
        case_sensitive=False,
    )

    # --- environment ------------------------------------------------------
    # Which kind of deployment this is. Only "local" is permitted to run with
    # insecure defaults - see the validator at the bottom of this class.
    #
    # Defaults to "local" so a fresh clone starts with no configuration. The
    # risk that creates is the reverse of the usual one: a real deployment
    # that forgets to set it gets the permissive mode. Accepted because the
    # alternative - defaulting to "production" - means the app refuses to
    # start on a laptop until somebody works out why.
    environment: Literal["local", "staging", "production"] = "local"

    # Log every SQL statement, with its bound parameters.
    #
    # Those parameters include email addresses and password hashes, which is
    # why this defaults to off rather than on. It was hardcoded to True while
    # learning - invaluable for seeing what your Python turns into, and not
    # something that should reach a shared environment.
    db_echo: bool = False

    # --- chunking ---------------------------------------------------------
    # How publishing cuts lesson content into retrievable pieces. FR-11.
    #
    # Settings rather than constants because every one of these is a guess
    # that cannot be checked until Module 4, when real questions can be run
    # against real retrieval. Hard-coded, changing the answer is a day's work;
    # here it is a line and a republish, and content_hash already makes a
    # republish cheap.
    #
    # A ceiling, not a target: content that already fits is left alone. 400
    # comes from what makes a chunk good - a few hundred tokens is a paragraph
    # or two, usually one idea - and not from how long a lesson is. Longer
    # lessons give more chunks, not bigger ones.
    chunk_max_tokens: int = 400

    # About 15%. Enough to carry two or three sentences across a cut, so an
    # idea split by a boundary survives whole in one piece. Much more and you
    # pay to embed the same text twice and get near-duplicate results.
    chunk_overlap_tokens: int = 60

    # --- the first admin --------------------------------------------------
    # Read by `python -m smartcourse.seed`, which is the only way an admin
    # account can come into existence - admin is not self-assignable and
    # there is no endpoint that grants it.
    #
    # Both default to None rather than to anything usable. A default admin
    # password is a published admin password, and this one would be in the
    # repository.
    admin_email: str | None = None
    admin_password: str | None = None

    # --- security ---------------------------------------------------------
    # The key every token is signed with. Anyone holding it can mint a token
    # for any user, so in a real deployment this comes from the environment and
    # never has a default. The default here is explicitly marked as unsafe so
    # it cannot be mistaken for a real one.
    # At least 32 bytes: HMAC-SHA256 is defined for keys of at least its own
    # output size, and PyJWT warns below that. This default is long enough to
    # be valid and obviously fake so it cannot be mistaken for a real key.
    jwt_secret: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"

    # PRD A-01: one hour, no refresh flow. Short because a token cannot be
    # revoked - it stays valid until it expires, even if the user is deleted.
    access_token_ttl_minutes: int = 60

    # --- postgres ---------------------------------------------------------
    # Defaults match compose.yml, so the app runs with no .env at all.
    # Real deployments override them; there are no secrets here to leak.
    postgres_user: str = "smartcourse"
    postgres_password: str = "smartcourse"
    postgres_db: str = "smartcourse"
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    @property
    def database_url(self) -> str:
        """Connection string for SQLAlchemy.

        Built from the parts rather than stored whole, because the parts get
        reused and only one of them changes between environments. Running the
        app inside Docker changes the host from localhost to postgres and
        nothing else.

        The `+asyncpg` suffix tells SQLAlchemy which driver to use. Same
        database, different driver, different prefix.
        """
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    # --- temporal ---------------------------------------------------------
    # Where the Temporal server is. Read by two processes that never meet:
    # the API, which *starts* workflows, and the worker, which runs them.
    #
    # It was a module-level constant in both files until the worker moved
    # into compose.yml, with a comment in each saying it belonged here "the
    # moment anything runs anywhere but a laptop". That moment is a service
    # definition: inside a container `localhost` is the container itself, so
    # a hardcoded localhost:7233 means the API cannot reach Temporal at all.
    #
    # Same shape as kafka_bootstrap_servers, and for exactly the same reason:
    # the default is the address from the host machine, and anything running
    # inside Docker overrides it with the service name.
    temporal_address: str = "localhost:7233"

    # --- kafka ------------------------------------------------------------
    # Where the dispatcher sends events. Defaults match compose.yml's
    # PLAINTEXT_HOST listener, so the app runs with no .env at all; a process
    # running *inside* Docker overrides this to kafka:29092, which is the
    # single most common Kafka setup mistake and is always this.
    kafka_bootstrap_servers: str = "localhost:9092"

    # How long librdkafka keeps trying one message before reporting it
    # failed. This is the clock behind every `_MSG_TIMED_OUT`, so it is also
    # what bounds how long one dispatcher pass can take - and the pass holds
    # a row lock throughout.
    #
    # 30s because it has to be comfortably longer than a leader election,
    # which is the common reason a send stalls and recovers on its own.
    # Shorter and we would convert ordinary Kafka housekeeping into
    # delivery failures; longer and a dead broker holds locks for no reason.
    kafka_message_timeout_ms: int = 30_000

    # --- consumers --------------------------------------------------------
    # Which consumer group the notification consumer joins.
    #
    # Kafka gives each message to exactly one member of a group, and a copy
    # to every other group. So this name is what keeps the notification
    # consumer and Area D's analytics consumer from stealing each other's
    # messages - and getting it wrong raises nothing at all. Half the
    # welcome notifications would simply never be sent.
    #
    # A setting rather than a constant because it is also the *reset*: an
    # offset belongs to a group id, so publishing a new name makes a
    # consumer re-read the topic from the beginning. That is the recovery
    # procedure when a consumer has been quietly committing past messages
    # it did not handle.
    kafka_notifications_group: str = "smartcourse.notifications"

    # What a consumer with no committed offset does on its first ever run.
    #
    # `earliest` reads everything still on the topic; `latest` skips
    # straight to messages that arrive from now on. Kafka's own default is
    # latest, which means a consumer added to a system that has been live
    # for a week begins by ignoring that week - almost never what adding a
    # consumer is meant to do.
    #
    # Only consulted when the group has no offset. Once it has committed
    # once, this value is never read again.
    kafka_auto_offset_reset: Literal["earliest", "latest"] = "earliest"

    # How long one poll waits for a message before returning empty-handed.
    #
    # Not a throughput setting - a waiting poll returns the instant a
    # message arrives. It is how often the loop gets the chance to notice
    # it has been asked to shut down, so it is also the worst-case delay on
    # a Ctrl-C or a `compose down`.
    kafka_poll_timeout_seconds: float = 1.0

    # --- the dispatcher ---------------------------------------------------
    # How many outbox rows one pass claims, sends and marks. The rows stay
    # locked for the whole pass, so this trades throughput against how long
    # a redeploying second instance would have to skip over them.
    dispatcher_batch_size: int = 100

    # How often the loop wakes on its own. This is a backstop, not the main
    # mechanism: a NOTIFY on insert sends a new event within milliseconds,
    # and this catches the two things NOTIFY cannot - a notification raised
    # while the dispatcher was restarting, and a row whose retry became due
    # while nothing new was arriving.
    #
    # Five minutes rather than thirty: the retry delay is now on the row, so
    # this interval no longer doubles as the backoff and can be short without
    # making anything retry harder.
    dispatcher_tick_seconds: float = 300.0

    # An event unsent for this long is a warning. Something is wrong that the
    # retry loop is not fixing by itself.
    dispatcher_warn_after_hours: int = 1

    # And at this age the dispatcher gives up: a FailedEvent is written and
    # the row stops being selected.
    #
    # A duration rather than a number of attempts, deliberately. A count
    # stops meaning anything the moment the spacing between attempts
    # changes - ten attempts is seventeen minutes early on and five hours
    # later - whereas "we try for a day" survives any retuning of the
    # backoff.
    dispatcher_abandon_after_hours: int = 24

    @model_validator(mode="after")
    def _refuse_the_dev_secret_outside_local(self) -> "Settings":
        """Fail to start rather than sign tokens with a published key.

        The default secret is in the git history, so anyone who can read the
        repository can mint a token for any user id. And user ids are not
        secret either - instructor_id is returned on every course - so there
        is nothing left to guess.

        Refusing at startup rather than warning, because a warning in a log
        nobody reads is the same as no warning. A deployment that cannot
        start gets noticed in minutes.
        """
        if self.environment != "local" and self.jwt_secret == DEV_JWT_SECRET:
            raise ValueError(
                "JWT_SECRET is still the development default while "
                f"ENVIRONMENT is {self.environment!r}. Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """The settings object. Use this rather than constructing Settings().

    lru_cache makes it a singleton: the environment is read and validated once,
    and every caller gets the same object. Without it, each call would re-read
    and re-validate for no reason.
    """
    return Settings()
