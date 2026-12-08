from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier

import pytest
from app.models.customer import Customer
from app.models.invoice import Invoice
from app.models.invoice_item import InvoiceItem
from app.models.plan import Plan
from app.models.subscription import Subscription
from app.services import invoicing
from sqlalchemy import select


@pytest.mark.postgres
def test_concurrent_billing_runs_do_not_create_duplicate_charges(
    postgres_session_factory,
    monkeypatch,
):
    setup_session = postgres_session_factory()

    customer = Customer(
        name="Concurrent Billing Customer",
        email="concurrent-billing@example.com",
    )
    setup_session.add(customer)
    setup_session.flush()

    plan = Plan(
        name="Concurrent Monthly Plan",
        price=Decimal("99.00"),
        user_quota=10,
        overage_user_price=Decimal("9.00"),
        interval="monthly",
    )
    setup_session.add(plan)
    setup_session.flush()

    subscription = Subscription(
        customer_id=customer.id,
        plan_id=plan.id,
        price=Decimal("99.00"),
        status="active",
        start_date=date(2026, 5, 1),
        next_billing_date=date(2026, 6, 1),
        is_billable=True,
    )
    setup_session.add(subscription)
    setup_session.commit()

    customer_id = customer.id
    subscription_id = subscription.id
    setup_session.close()

    workers_ready = Barrier(2)
    original_group_due = invoicing.group_due_subscriptions_by_customer

    def synchronized_group_due(db, run_date):
        grouped = original_group_due(db, run_date)
        workers_ready.wait(timeout=10)
        return grouped

    monkeypatch.setattr(
        invoicing,
        "group_due_subscriptions_by_customer",
        synchronized_group_due,
    )

    def run_billing():
        session = postgres_session_factory()

        try:
            invoicing.autogenerate_invoices(session, date(2026, 6, 1))
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run_billing) for _ in range(2)]

        for future in futures:
            future.result(timeout=15)

    verification_session = postgres_session_factory()

    invoices = verification_session.scalars(
        select(Invoice).where(Invoice.customer_id == customer_id)
    ).all()
    items = verification_session.scalars(
        select(InvoiceItem).where(InvoiceItem.subscription_id == subscription_id)
    ).all()
    updated_subscription = verification_session.get(Subscription, subscription_id)

    assert len(invoices) == 1
    assert len(items) == 1
    assert items[0].item_type == "subscription_base"
    assert updated_subscription.next_billing_date == date(2026, 7, 1)

    verification_session.close()

@pytest.mark.postgres
def test_concurrent_invoice_number_allocation_is_unique(
    postgres_session_factory,
):
    workers_ready = Barrier(2)

    def allocate_invoice_number():
        session = postgres_session_factory()

        try:
            workers_ready.wait(timeout=10)
            invoice_number = invoicing.generate_invoice_number(
                session,
                date(2026, 6, 1),
            )
            session.commit()
            return invoice_number
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(allocate_invoice_number)
            for _ in range(2)
        ]
        invoice_numbers = [
            future.result(timeout=15)
            for future in futures
        ]

    assert sorted(invoice_numbers) == [
        "INV-202606-001",
        "INV-202606-002",
    ]