from collections.abc import Sequence

from alembic import op


def is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def create_postgresql_guard(
    name: str,
    table: str,
    event: str,
    checks: Sequence[tuple[str, str | None]],
) -> None:
    body = " ".join(
        f"IF {condition or 'TRUE'} THEN RAISE EXCEPTION '{message}' "
        "USING ERRCODE = 'integrity_constraint_violation'; END IF;"
        for message, condition in checks
    )
    op.execute(
        f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
        f"BEGIN {body} IF TG_OP = 'DELETE' THEN RETURN OLD; END IF; "
        "RETURN NEW; END $$"
    )
    op.execute(
        f"CREATE TRIGGER {name} {event} ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {name}()"
    )


def drop_guard(name: str, table: str) -> None:
    if not is_postgresql():
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        return
    op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    op.execute(f"DROP FUNCTION IF EXISTS {name}()")


ORDER_EVENT_GUARDS: tuple[tuple[str, str], ...] = (
    ("order_events_restrict_order_delete", "orders"),
    ("order_events_restrict_draft_delete", "order_drafts"),
    ("order_events_validate_refs", "order_events"),
    ("order_events_no_delete", "order_events"),
    ("order_events_no_update", "order_events"),
)


def create_postgresql_order_event_guards() -> None:
    create_postgresql_guard(
        "order_events_no_update",
        "order_events",
        "BEFORE UPDATE",
        [("order_events are append-only", None)],
    )
    create_postgresql_guard(
        "order_events_no_delete",
        "order_events",
        "BEFORE DELETE",
        [("order_events are append-only", None)],
    )
    create_postgresql_guard(
        "order_events_validate_refs",
        "order_events",
        "BEFORE INSERT",
        [
            (
                "invalid order event draft reference",
                "NEW.draft_id IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM order_drafts WHERE id = NEW.draft_id)",
            ),
            (
                "invalid order event account reference",
                "NEW.draft_id IS NOT NULL AND NEW.account_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM order_drafts "
                "WHERE id = NEW.draft_id AND account_id = NEW.account_id)",
            ),
            (
                "invalid order event order reference",
                "NEW.order_id IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM orders WHERE id = NEW.order_id "
                "AND (NEW.draft_id IS NULL OR draft_id = NEW.draft_id) "
                "AND (NEW.account_id IS NULL OR account_id = NEW.account_id))",
            ),
        ],
    )
    create_postgresql_guard(
        "order_events_restrict_draft_delete",
        "order_drafts",
        "BEFORE DELETE",
        [
            (
                "draft has append-only order events",
                "EXISTS (SELECT 1 FROM order_events WHERE draft_id = OLD.id)",
            )
        ],
    )
    create_postgresql_guard(
        "order_events_restrict_order_delete",
        "orders",
        "BEFORE DELETE",
        [
            (
                "order has append-only order events",
                "EXISTS (SELECT 1 FROM order_events WHERE order_id = OLD.id)",
            )
        ],
    )


def drop_order_event_guards() -> None:
    for name, table in ORDER_EVENT_GUARDS:
        drop_guard(name, table)
