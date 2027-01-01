package com.example.legacypricing.order;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.stream.Stream;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.EnumSource;
import org.junit.jupiter.params.provider.MethodSource;

class OrderLifecyclePolicyTest {

    private static final Instant DEADLINE = Instant.parse("2050-06-01T00:00:00Z");
    private static final Instant BEFORE_DEADLINE = DEADLINE.minusNanos(1);
    private static final Instant AFTER_DEADLINE = DEADLINE.plusNanos(1);

    /** 手寫的 5 組合法轉移，鍵為 "狀態/事件"，來源 docs/order-lifecycle-rules.md 的轉移表。 */
    private static final Set<String> LEGAL_PAIRS = Set.of(
            "DRAFT/SUBMIT",
            "PAYMENT_PENDING/AUTHORIZE_PAYMENT",
            "PAYMENT_PENDING/CANCEL",
            "CONFIRMED/START_FULFILLMENT",
            "FULFILLING/SHIP");

    private static OrderLifecyclePolicy policyAt(Instant now) {
        return new OrderLifecyclePolicy(Clock.fixed(now, ZoneOffset.UTC));
    }

    @Test
    @DisplayName("UT-001 DRAFT 收到 SUBMIT 轉為 PAYMENT_PENDING")
    void draftSubmitMovesToPaymentPending() {
        OrderStatus next = policyAt(BEFORE_DEADLINE)
                .transition(OrderStatus.DRAFT, OrderEvent.SUBMIT, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.PAYMENT_PENDING);
    }

    @Test
    @DisplayName("UT-002 PAYMENT_PENDING 在期限前 1 奈秒收到 AUTHORIZE_PAYMENT 轉為 CONFIRMED")
    void authorizeBeforeDeadlineConfirms() {
        OrderStatus next = policyAt(BEFORE_DEADLINE)
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.CONFIRMED);
    }

    @Test
    @DisplayName("UT-003 PAYMENT_PENDING 在期限前 1 奈秒收到 CANCEL 轉為 CANCELLED")
    void cancelBeforeDeadlineCancels() {
        OrderStatus next = policyAt(BEFORE_DEADLINE)
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.CANCELLED);
    }

    @Test
    @DisplayName("UT-004 CONFIRMED 收到 START_FULFILLMENT 轉為 FULFILLING")
    void startFulfillmentMovesToFulfilling() {
        OrderStatus next = policyAt(BEFORE_DEADLINE)
                .transition(OrderStatus.CONFIRMED, OrderEvent.START_FULFILLMENT, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.FULFILLING);
    }

    @Test
    @DisplayName("UT-005 FULFILLING 收到 SHIP 轉為 SHIPPED")
    void shipMovesToShipped() {
        OrderStatus next = policyAt(BEFORE_DEADLINE)
                .transition(OrderStatus.FULFILLING, OrderEvent.SHIP, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.SHIPPED);
    }

    @ParameterizedTest(name = "{0} 在期限後 1 奈秒收到 PAYMENT_PENDING 的付款或取消事件轉為 EXPIRED")
    @EnumSource(value = OrderEvent.class, names = {"AUTHORIZE_PAYMENT", "CANCEL"})
    @DisplayName("UT-006 PAYMENT_PENDING 在期限後 1 奈秒收到 AUTHORIZE_PAYMENT 或 CANCEL 都轉為 EXPIRED，不拋例外")
    void lateAuthorizeOrCancelExpires(OrderEvent event) {
        OrderStatus next = policyAt(AFTER_DEADLINE)
                .transition(OrderStatus.PAYMENT_PENDING, event, DEADLINE);

        assertThat(next).isEqualTo(OrderStatus.EXPIRED);
    }

    @Test
    @DisplayName("UT-007 時間剛好等於期限仍有效：AUTHORIZE_PAYMENT 轉為 CONFIRMED，CANCEL 轉為 CANCELLED")
    void eventExactlyAtDeadlineIsOnTime() {
        OrderLifecyclePolicy policy = policyAt(DEADLINE);

        assertThat(policy.transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, DEADLINE))
                .isEqualTo(OrderStatus.CONFIRMED);
        assertThat(policy.transition(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, DEADLINE))
                .isEqualTo(OrderStatus.CANCELLED);
    }

    @ParameterizedTest(name = "{0} / {1} 拋出 IllegalStateException")
    @MethodSource("terminalStatusAndEvent")
    @DisplayName("UT-008 SHIPPED、CANCELLED、EXPIRED 收到任何事件都拋出 IllegalStateException，3 種狀態 × 5 種事件共 15 組")
    void terminalStatesRejectEveryEvent(OrderStatus status, OrderEvent event) {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(status, event, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    static Stream<Arguments> terminalStatusAndEvent() {
        List<Arguments> rows = new ArrayList<>();
        for (OrderStatus status : List.of(OrderStatus.SHIPPED, OrderStatus.CANCELLED, OrderStatus.EXPIRED)) {
            for (OrderEvent event : OrderEvent.values()) {
                rows.add(Arguments.of(status, event));
            }
        }
        return rows.stream();
    }

    @ParameterizedTest(name = "{0} / {1} 在期限前拋出 IllegalStateException")
    @MethodSource("illegalPairs")
    @DisplayName("UT-009 期限前：7 種狀態 × 5 種事件中，表格未列出的 30 組都拋出 IllegalStateException")
    void onTimeUnlistedPairsThrow(OrderStatus status, OrderEvent event) {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(status, event, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    @ParameterizedTest(name = "{0} / {1} 在期限前轉為 {2}")
    @MethodSource("legalOnTimeRows")
    @DisplayName("UT-010 期限前：表格列出的 5 組合法轉移，逐組手寫預期結果")
    void onTimeListedPairsMoveToExpectedStatus(OrderStatus status, OrderEvent event, OrderStatus expected) {
        OrderStatus next = policyAt(BEFORE_DEADLINE).transition(status, event, DEADLINE);

        assertThat(next).isEqualTo(expected);
    }

    @ParameterizedTest(name = "{0} / {1} 在期限後 1 奈秒轉為 {2}")
    @MethodSource("legalLateRows")
    @DisplayName("UT-011 期限後 1 奈秒：5 組合法轉移，PAYMENT_PENDING 的付款或取消改為 EXPIRED，其他不受期限影響")
    void lateListedPairsMoveToExpectedStatus(OrderStatus status, OrderEvent event, OrderStatus expected) {
        OrderStatus next = policyAt(AFTER_DEADLINE).transition(status, event, DEADLINE);

        assertThat(next).isEqualTo(expected);
    }

    @ParameterizedTest(name = "{0} / {1} 在期限後 1 奈秒拋出 IllegalStateException")
    @MethodSource("illegalPairs")
    @DisplayName("UT-012 期限後 1 奈秒：表格未列出的 30 組都拋出 IllegalStateException，PAYMENT_PENDING 不可變成 EXPIRED")
    void lateUnlistedPairsThrow(OrderStatus status, OrderEvent event) {
        OrderLifecyclePolicy policy = policyAt(AFTER_DEADLINE);

        assertThatThrownBy(() -> policy.transition(status, event, DEADLINE))
                .isInstanceOf(IllegalStateException.class);
    }

    @Test
    @DisplayName("UT-013 判斷時間使用注入的 Clock：同一期限、時間 2000 年早於期限，AUTHORIZE_PAYMENT 轉為 CONFIRMED；2100 年晚於期限，轉為 EXPIRED")
    void outcomeFollowsInjectedClock() {
        Instant deadline2050 = Instant.parse("2050-06-01T00:00:00Z");

        OrderStatus early = policyAt(Instant.parse("2000-01-01T00:00:00Z"))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, deadline2050);
        OrderStatus late = policyAt(Instant.parse("2100-01-01T00:00:00Z"))
                .transition(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, deadline2050);

        assertThat(early).isEqualTo(OrderStatus.CONFIRMED);
        assertThat(late).isEqualTo(OrderStatus.EXPIRED);
    }

    @ParameterizedTest(name = "{0} / {1} 傳入 null 期限仍轉為 {2}")
    @MethodSource("legalNonPendingRowsWithNullDeadline")
    @DisplayName("UT-014 只有 PAYMENT_PENDING 需要期限：DRAFT、CONFIRMED、FULFILLING 的合法轉移傳入 null 期限仍成功")
    void nonPendingLegalTransitionsIgnoreNullDeadline(OrderStatus status, OrderEvent event, OrderStatus expected) {
        OrderStatus next = policyAt(BEFORE_DEADLINE).transition(status, event, null);

        assertThat(next).isEqualTo(expected);
    }

    @ParameterizedTest(name = "{0} / {1} 傳入 null 期限仍拋出 IllegalStateException")
    @MethodSource("illegalNonPendingRowsWithNullDeadline")
    @DisplayName("UT-015 只有 PAYMENT_PENDING 需要期限：其他狀態的不合法轉移傳入 null 期限仍拋出 IllegalStateException")
    void nonPendingIllegalTransitionsStillThrowWithNullDeadline(OrderStatus status, OrderEvent event) {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(status, event, null))
                .isInstanceOf(IllegalStateException.class);
    }

    @ParameterizedTest(name = "PAYMENT_PENDING / {0} 傳入 null 期限拋出 NullPointerException")
    @EnumSource(value = OrderEvent.class, names = {"AUTHORIZE_PAYMENT", "CANCEL"})
    @DisplayName("UT-016 PAYMENT_PENDING 傳入 null 期限拋出 NullPointerException，訊息為 paymentDeadline（目前實作：OrderLifecyclePolicy#transitionPending）")
    void pendingWithNullDeadlineThrowsNpe(OrderEvent event) {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(OrderStatus.PAYMENT_PENDING, event, null))
                .isInstanceOf(NullPointerException.class)
                .hasMessage("paymentDeadline");
    }

    @Test
    @DisplayName("UT-017 current 為 null 拋出 NullPointerException 訊息 current；event 為 null 拋出訊息 event（目前實作：OrderLifecyclePolicy#transition）")
    void nullCurrentOrEventThrowsNpe() {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(null, OrderEvent.SUBMIT, DEADLINE))
                .isInstanceOf(NullPointerException.class)
                .hasMessage("current");
        assertThatThrownBy(() -> policy.transition(OrderStatus.DRAFT, null, DEADLINE))
                .isInstanceOf(NullPointerException.class)
                .hasMessage("event");
    }

    @Test
    @DisplayName("UT-018 建構子傳入 null 的 Clock 拋出 NullPointerException，訊息為 clock（目前實作：OrderLifecyclePolicy#OrderLifecyclePolicy）")
    void nullClockInConstructorThrowsNpe() {
        assertThatThrownBy(() -> new OrderLifecyclePolicy(null))
                .isInstanceOf(NullPointerException.class)
                .hasMessage("clock");
    }

    @Test
    @DisplayName("UT-019 不合法轉移的例外訊息為 invalid transition: 狀態 / 事件（目前實作：OrderLifecyclePolicy#invalidTransition）")
    void invalidTransitionMessageNamesStatusAndEvent() {
        OrderLifecyclePolicy policy = policyAt(BEFORE_DEADLINE);

        assertThatThrownBy(() -> policy.transition(OrderStatus.DRAFT, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class)
                .hasMessage("invalid transition: DRAFT / SHIP");
        assertThatThrownBy(() -> policy.transition(OrderStatus.PAYMENT_PENDING, OrderEvent.SHIP, DEADLINE))
                .isInstanceOf(IllegalStateException.class)
                .hasMessage("invalid transition: PAYMENT_PENDING / SHIP");
    }

    static Stream<Arguments> legalOnTimeRows() {
        return Stream.of(
                Arguments.of(OrderStatus.DRAFT, OrderEvent.SUBMIT, OrderStatus.PAYMENT_PENDING),
                Arguments.of(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, OrderStatus.CONFIRMED),
                Arguments.of(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, OrderStatus.CANCELLED),
                Arguments.of(OrderStatus.CONFIRMED, OrderEvent.START_FULFILLMENT, OrderStatus.FULFILLING),
                Arguments.of(OrderStatus.FULFILLING, OrderEvent.SHIP, OrderStatus.SHIPPED));
    }

    static Stream<Arguments> legalLateRows() {
        return Stream.of(
                Arguments.of(OrderStatus.DRAFT, OrderEvent.SUBMIT, OrderStatus.PAYMENT_PENDING),
                Arguments.of(OrderStatus.PAYMENT_PENDING, OrderEvent.AUTHORIZE_PAYMENT, OrderStatus.EXPIRED),
                Arguments.of(OrderStatus.PAYMENT_PENDING, OrderEvent.CANCEL, OrderStatus.EXPIRED),
                Arguments.of(OrderStatus.CONFIRMED, OrderEvent.START_FULFILLMENT, OrderStatus.FULFILLING),
                Arguments.of(OrderStatus.FULFILLING, OrderEvent.SHIP, OrderStatus.SHIPPED));
    }

    static Stream<Arguments> legalNonPendingRowsWithNullDeadline() {
        return Stream.of(
                Arguments.of(OrderStatus.DRAFT, OrderEvent.SUBMIT, OrderStatus.PAYMENT_PENDING),
                Arguments.of(OrderStatus.CONFIRMED, OrderEvent.START_FULFILLMENT, OrderStatus.FULFILLING),
                Arguments.of(OrderStatus.FULFILLING, OrderEvent.SHIP, OrderStatus.SHIPPED));
    }

    static Stream<Arguments> illegalNonPendingRowsWithNullDeadline() {
        return Stream.of(
                Arguments.of(OrderStatus.DRAFT, OrderEvent.SHIP),
                Arguments.of(OrderStatus.CONFIRMED, OrderEvent.SHIP),
                Arguments.of(OrderStatus.FULFILLING, OrderEvent.SUBMIT),
                Arguments.of(OrderStatus.SHIPPED, OrderEvent.SHIP));
    }

    /** 全部 7 種狀態 × 5 種事件中，扣掉手寫的 5 組合法轉移後剩下的 30 組。 */
    static Stream<Arguments> illegalPairs() {
        List<Arguments> rows = new ArrayList<>();
        for (OrderStatus status : OrderStatus.values()) {
            for (OrderEvent event : OrderEvent.values()) {
                if (!LEGAL_PAIRS.contains(status + "/" + event)) {
                    rows.add(Arguments.of(status, event));
                }
            }
        }
        return rows.stream();
    }
}
