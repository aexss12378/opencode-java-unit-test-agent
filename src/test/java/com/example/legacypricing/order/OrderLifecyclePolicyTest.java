package com.example.legacypricing.order;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import org.junit.jupiter.api.Test;

class OrderLifecyclePolicyTest {

    private static final Instant DEADLINE = Instant.parse("2026-12-31T10:00:00Z");

    private static OrderLifecyclePolicy policyAt(Instant now) {
        return new OrderLifecyclePolicy(Clock.fixed(now, ZoneOffset.UTC));
    }

    // UT-001
    @Test
    void draftSubmitMovesToPaymentPending() {
        assertThat(policyAt(DEADLINE.minusNanos(1))
                .transition(OrderStatus.DRAFT, OrderEvent.SUBMIT, DEADLINE))
                .isEqualTo(OrderStatus.PAYMENT_PENDING);
    }

    // UT-002
    @Test
    void confirmedStartFulfillmentMovesToFulfilling() {
        assertThat(policyAt(DEADLINE.minusNanos(1))
                .transition(OrderStatus.CONFIRMED, OrderEvent.START_FULFILLMENT, DEADLINE))
                .isEqualTo(OrderStatus.FULFILLING);
    }

    // UT-003
    @Test
    void fulfillingShipMovesToShipped() {
        assertThat(policyAt(DEADLINE.minusNanos(1))
                .transition(OrderStatus.FULFILLING, OrderEvent.SHIP, DEADLINE))
                .isEqualTo(OrderStatus.SHIPPED);
    }

    // UT-004
    @Test
    void draftShipIsRejected() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(OrderStatus.DRAFT, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-005
    @Test
    void confirmedShipIsRejectedWhenSkippingFulfilling() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(OrderStatus.CONFIRMED, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-006
    @Test
    void shippedIsTerminalAndRejectsShip() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(OrderStatus.SHIPPED, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-007
    @Test
    void cancelledIsTerminalAndRejectsCancel() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(OrderStatus.CANCELLED, OrderEvent.CANCEL, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-008
    @Test
    void expiredIsTerminalAndRejectsAuthorizePayment() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(
                OrderStatus.EXPIRED, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-009
    @Test
    void paymentPendingShipIsRejectedBeforeDeadline() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE.minusNanos(1));
        assertThatThrownBy(() -> policy.transition(
                OrderStatus.PAYMENT_PENDING, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    // UT-010
    @Test
    void authorizePaymentOneNanosecondBeforeDeadlineConfirms() {
        assertThat(policyAt(DEADLINE.minusNanos(1))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE))
                .isEqualTo(OrderStatus.CONFIRMED);
    }

    // UT-011
    @Test
    void cancelOneNanosecondBeforeDeadlineCancels() {
        assertThat(policyAt(DEADLINE.minusNanos(1))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, DEADLINE))
                .isEqualTo(OrderStatus.CANCELLED);
    }

    // UT-012
    @Test
    void authorizePaymentExactlyAtDeadlineConfirms() {
        assertThat(policyAt(DEADLINE)
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE))
                .isEqualTo(OrderStatus.CONFIRMED);
    }

    // UT-013
    @Test
    void cancelExactlyAtDeadlineCancels() {
        assertThat(policyAt(DEADLINE)
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, DEADLINE))
                .isEqualTo(OrderStatus.CANCELLED);
    }

    // UT-014
    @Test
    void authorizePaymentOneNanosecondAfterDeadlineExpires() {
        assertThat(policyAt(DEADLINE.plusNanos(1))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE))
                .isEqualTo(OrderStatus.EXPIRED);
    }

    // UT-015
    @Test
    void cancelOneNanosecondAfterDeadlineExpires() {
        assertThat(policyAt(DEADLINE.plusNanos(1))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, DEADLINE))
                .isEqualTo(OrderStatus.EXPIRED);
    }

    // UT-016
    @Test
    void draftSubmitDoesNotRequireDeadline() {
        assertThat(policyAt(DEADLINE.plusNanos(1))
                .transition(OrderStatus.DRAFT, OrderEvent.SUBMIT, null))
                .isEqualTo(OrderStatus.PAYMENT_PENDING);
    }
}
