package se.citerus.dddsample.domain.model.cargo;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;
import se.citerus.dddsample.domain.model.handling.HandlingEvent;
import se.citerus.dddsample.domain.model.handling.HandlingHistory;
import se.citerus.dddsample.domain.model.location.Location;
import se.citerus.dddsample.domain.model.location.UnLocode;
import se.citerus.dddsample.domain.model.voyage.Voyage;
import se.citerus.dddsample.domain.model.voyage.VoyageNumber;

import java.lang.reflect.Field;
import java.time.Instant;
import java.util.Arrays;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class DeliveryTest {

  private static final Instant LEG1_LOAD = Instant.parse("2025-01-02T08:00:00Z");
  private static final Instant LEG1_UNLOAD = Instant.parse("2025-01-03T12:00:00Z");
  private static final Instant LEG2_LOAD = Instant.parse("2025-01-04T08:00:00Z");
  private static final Instant LEG2_UNLOAD = Instant.parse("2025-01-05T12:00:00Z");
  private static final Instant LEG3_LOAD = Instant.parse("2025-01-06T08:00:00Z");
  private static final Instant ARRIVAL = Instant.parse("2025-01-07T12:00:00Z");
  private static final Instant DEADLINE = Instant.parse("2025-01-10T00:00:00Z");
  private static final Instant EARLY_DEADLINE = Instant.parse("2025-01-06T00:00:00Z");
  private static final Instant FIXED_CALCULATED_AT = Instant.parse("2025-01-05T00:00:00Z");

  private static final Location SESTO = new Location(new UnLocode("SESTO"), "Stockholm");
  private static final Location FIHEL = new Location(new UnLocode("FIHEL"), "Helsinki");
  private static final Location NLRTM = new Location(new UnLocode("NLRTM"), "Rotterdam");
  private static final Location DEHAM = new Location(new UnLocode("DEHAM"), "Hamburg");
  private static final Location USNYC = new Location(new UnLocode("USNYC"), "New York");

  private static final Voyage V100 = voyage("V100", SESTO, FIHEL, LEG1_LOAD, LEG1_UNLOAD);
  private static final Voyage V200 = voyage("V200", FIHEL, NLRTM, LEG2_LOAD, LEG2_UNLOAD);
  private static final Voyage V300 = voyage("V300", NLRTM, DEHAM, LEG3_LOAD, ARRIVAL);
  private static final Voyage V999 = voyage("V999", USNYC, DEHAM, LEG1_LOAD, ARRIVAL);

  private static final Leg LEG1 = new Leg(V100, SESTO, FIHEL, LEG1_LOAD, LEG1_UNLOAD);
  private static final Leg LEG2 = new Leg(V200, FIHEL, NLRTM, LEG2_LOAD, LEG2_UNLOAD);
  private static final Leg LEG3 = new Leg(V300, NLRTM, DEHAM, LEG3_LOAD, ARRIVAL);
  private static final Leg LEG2_ON_OTHER_VOYAGE = new Leg(V999, FIHEL, NLRTM, LEG2_LOAD, LEG2_UNLOAD);

  // 行程：SESTO -> FIHEL (V100) -> NLRTM (V200) -> DEHAM (V300)，最後抵達 2025-01-07T12:00Z
  private static final Itinerary ITINERARY = new Itinerary(Arrays.asList(LEG1, LEG2, LEG3));
  private static final Itinerary ITINERARY_WITH_OTHER_LEG2_VOYAGE =
    new Itinerary(Arrays.asList(LEG1, LEG2_ON_OTHER_VOYAGE, LEG3));

  private static final RouteSpecification ROUTE = new RouteSpecification(SESTO, DEHAM, DEADLINE);
  private static final RouteSpecification ROUTE_ARRIVAL_EQUALS_DEADLINE =
    new RouteSpecification(SESTO, DEHAM, ARRIVAL);
  private static final RouteSpecification ROUTE_DEADLINE_BEFORE_ARRIVAL =
    new RouteSpecification(SESTO, DEHAM, EARLY_DEADLINE);

  private static final Cargo CARGO = new Cargo(new TrackingId("ABC123"), ROUTE);

  private static final HandlingEvent RECEIVED_SESTO =
    noVoyageEvent(HandlingEvent.Type.RECEIVE, SESTO, "2025-01-01T10:00:00Z");
  private static final HandlingEvent LOADED_SESTO_V100 =
    voyageEvent(HandlingEvent.Type.LOAD, SESTO, V100, "2025-01-02T08:30:00Z");
  private static final HandlingEvent LOADED_SESTO_V999 =
    voyageEvent(HandlingEvent.Type.LOAD, SESTO, V999, "2025-01-02T08:30:00Z");
  private static final HandlingEvent UNLOADED_FIHEL_V100 =
    voyageEvent(HandlingEvent.Type.UNLOAD, FIHEL, V100, "2025-01-03T12:30:00Z");
  private static final HandlingEvent UNLOADED_FIHEL_V999 =
    voyageEvent(HandlingEvent.Type.UNLOAD, FIHEL, V999, "2025-01-03T12:30:00Z");
  private static final HandlingEvent UNLOADED_FIHEL_V200 =
    voyageEvent(HandlingEvent.Type.UNLOAD, FIHEL, V200, "2025-01-03T12:30:00Z");
  private static final HandlingEvent LOADED_FIHEL_V100 =
    voyageEvent(HandlingEvent.Type.LOAD, FIHEL, V100, "2025-01-04T08:30:00Z");
  private static final HandlingEvent LOADED_FIHEL_V200 =
    voyageEvent(HandlingEvent.Type.LOAD, FIHEL, V200, "2025-01-04T08:30:00Z");
  private static final HandlingEvent UNLOADED_NLRTM_V200 =
    voyageEvent(HandlingEvent.Type.UNLOAD, NLRTM, V200, "2025-01-05T12:30:00Z");
  private static final HandlingEvent UNLOADED_DEHAM_V300 =
    voyageEvent(HandlingEvent.Type.UNLOAD, DEHAM, V300, "2025-01-07T12:30:00Z");
  private static final HandlingEvent LOADED_DEHAM_V300 =
    voyageEvent(HandlingEvent.Type.LOAD, DEHAM, V300, "2025-01-07T08:30:00Z");
  private static final HandlingEvent RECEIVED_DEHAM =
    noVoyageEvent(HandlingEvent.Type.RECEIVE, DEHAM, "2025-01-07T09:30:00Z");
  private static final HandlingEvent CLAIMED_DEHAM =
    noVoyageEvent(HandlingEvent.Type.CLAIM, DEHAM, "2025-01-08T09:00:00Z");
  private static final HandlingEvent CUSTOMS_SESTO =
    noVoyageEvent(HandlingEvent.Type.CUSTOMS, SESTO, "2025-01-01T11:00:00Z");
  private static final HandlingEvent CUSTOMS_FIHEL =
    noVoyageEvent(HandlingEvent.Type.CUSTOMS, FIHEL, "2025-01-03T09:00:00Z");
  private static final HandlingEvent CUSTOMS_DEHAM =
    noVoyageEvent(HandlingEvent.Type.CUSTOMS, DEHAM, "2025-01-07T10:00:00Z");
  private static final HandlingEvent CUSTOMS_USNYC =
    noVoyageEvent(HandlingEvent.Type.CUSTOMS, USNYC, "2025-01-02T09:00:00Z");
  private static final HandlingEvent RECEIVED_USNYC =
    noVoyageEvent(HandlingEvent.Type.RECEIVE, USNYC, "2025-01-02T09:00:00Z");
  private static final HandlingEvent CLAIMED_USNYC =
    noVoyageEvent(HandlingEvent.Type.CLAIM, USNYC, "2025-01-02T09:00:00Z");
  private static final HandlingEvent LOADED_USNYC_V100 =
    voyageEvent(HandlingEvent.Type.LOAD, USNYC, V100, "2025-01-02T09:00:00Z");
  private static final HandlingEvent UNLOADED_USNYC_V100 =
    voyageEvent(HandlingEvent.Type.UNLOAD, USNYC, V100, "2025-01-02T09:00:00Z");

  private static final Instant BASE_CALCULATED_AT = FIXED_CALCULATED_AT;

  // 各物件狀態下的預期快照（以手算值表示）
  private static final Snapshot SNAPSHOT_NO_EVENT = new Snapshot(
    TransportStatus.NOT_RECEIVED, Location.UNKNOWN, Voyage.NONE, false,
    ARRIVAL, new HandlingActivity(HandlingEvent.Type.RECEIVE, SESTO), false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_NO_ITINERARY = new Snapshot(
    TransportStatus.NOT_RECEIVED, Location.UNKNOWN, Voyage.NONE, false,
    null, null, false, RoutingStatus.NOT_ROUTED);
  private static final Snapshot SNAPSHOT_MISDIRECTED_LOAD = new Snapshot(
    TransportStatus.ONBOARD_CARRIER, USNYC, V100, true,
    null, null, false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_UNLOADED_AT_DESTINATION = new Snapshot(
    TransportStatus.IN_PORT, DEHAM, Voyage.NONE, false,
    ARRIVAL, new HandlingActivity(HandlingEvent.Type.CLAIM, DEHAM), true, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_UNLOADED_MISROUTED = new Snapshot(
    TransportStatus.IN_PORT, DEHAM, Voyage.NONE, false,
    null, null, true, RoutingStatus.MISROUTED);
  private static final Snapshot SNAPSHOT_CLAIMED = new Snapshot(
    TransportStatus.CLAIMED, DEHAM, Voyage.NONE, false,
    ARRIVAL, null, false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_CUSTOMS = new Snapshot(
    TransportStatus.IN_PORT, FIHEL, Voyage.NONE, false,
    ARRIVAL, null, false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_RECEIVED_MISROUTED = new Snapshot(
    TransportStatus.IN_PORT, SESTO, Voyage.NONE, false,
    null, null, false, RoutingStatus.MISROUTED);
  private static final Snapshot SNAPSHOT_RECEIVED_ROUTED = new Snapshot(
    TransportStatus.IN_PORT, SESTO, Voyage.NONE, false,
    ARRIVAL, new HandlingActivity(HandlingEvent.Type.LOAD, SESTO, V100), false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_CLAIMED_MISROUTED = new Snapshot(
    TransportStatus.CLAIMED, DEHAM, Voyage.NONE, false,
    null, null, false, RoutingStatus.MISROUTED);
  private static final Snapshot SNAPSHOT_CUSTOMS_MISROUTED = new Snapshot(
    TransportStatus.IN_PORT, FIHEL, Voyage.NONE, false,
    null, null, false, RoutingStatus.MISROUTED);
  private static final Snapshot SNAPSHOT_LOADED_V200 = new Snapshot(
    TransportStatus.ONBOARD_CARRIER, FIHEL, V200, false,
    ARRIVAL, new HandlingActivity(HandlingEvent.Type.UNLOAD, NLRTM, V200), false, RoutingStatus.ROUTED);
  private static final Snapshot SNAPSHOT_UNLOADED_MID_ROUTE = new Snapshot(
    TransportStatus.IN_PORT, FIHEL, Voyage.NONE, false,
    ARRIVAL, new HandlingActivity(HandlingEvent.Type.LOAD, FIHEL, V200), false, RoutingStatus.ROUTED);

  // ---------- derivedFrom ----------

  @Test
  @DisplayName("UT-001 derivedFrom 的行程規格為 null 時拋出 NPE，訊息為 Route specification is required")
  void derivedFromRejectsNullRouteSpecification() {
    assertThatThrownBy(() -> Delivery.derivedFrom(null, ITINERARY, HandlingHistory.EMPTY))
      .isInstanceOf(NullPointerException.class)
      .hasMessage("Route specification is required");
  }

  @Test
  @DisplayName("UT-002 derivedFrom 的處理歷史為 null 時拋出 NPE，訊息為 Delivery history is required")
  void derivedFromRejectsNullHandlingHistory() {
    assertThatThrownBy(() -> Delivery.derivedFrom(ROUTE, ITINERARY, null))
      .isInstanceOf(NullPointerException.class)
      .hasMessage("Delivery history is required");
  }

  @Test
  @DisplayName("UT-003 處理歷史中較晚完成的 LOAD 放在列表前面時，仍以 LOAD 計算狀態與位置")
  void derivedFromUsesLatestCompletedEventWhenItIsListedFirst() {
    HandlingHistory history = new HandlingHistory(Arrays.asList(LOADED_FIHEL_V200, RECEIVED_SESTO));

    Delivery delivery = Delivery.derivedFrom(ROUTE, ITINERARY, history);

    assertThat(delivery.transportStatus()).isEqualTo(TransportStatus.ONBOARD_CARRIER);
    assertThat(delivery.lastKnownLocation()).isSameAs(FIHEL);
  }

  @Test
  @DisplayName("UT-004 處理歷史中較晚完成的 LOAD 放在列表後面時，仍以 LOAD 計算狀態與位置")
  void derivedFromUsesLatestCompletedEventWhenItIsListedLast() {
    HandlingHistory history = new HandlingHistory(Arrays.asList(RECEIVED_SESTO, LOADED_FIHEL_V200));

    Delivery delivery = Delivery.derivedFrom(ROUTE, ITINERARY, history);

    assertThat(delivery.transportStatus()).isEqualTo(TransportStatus.ONBOARD_CARRIER);
    assertThat(delivery.lastKnownLocation()).isSameAs(FIHEL);
  }

  // ---------- updateOnRouting ----------

  @Test
  @DisplayName("UT-005 updateOnRouting 的行程規格為 null 時拋出 NPE，訊息為 Route specification is required")
  void updateOnRoutingRejectsNullRouteSpecification() {
    Delivery delivery = new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE);

    assertThatThrownBy(() -> delivery.updateOnRouting(null, ITINERARY))
      .isInstanceOf(NullPointerException.class)
      .hasMessage("Route specification is required");
  }

  @Test
  @DisplayName("UT-006 updateOnRouting 換成較早期限的路線時，新快照為 MISROUTED，原本的 Delivery 不變")
  void updateOnRoutingReturnsNewSnapshotAndLeavesOriginalUnchanged() {
    Delivery original = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);

    Delivery updated = original.updateOnRouting(ROUTE_DEADLINE_BEFORE_ARRIVAL, ITINERARY);

    assertThat(updated).isNotSameAs(original);
    assertThat(updated.routingStatus()).isEqualTo(RoutingStatus.MISROUTED);
    assertThat(updated.estimatedTimeOfArrival()).isNull();
    assertThat(updated.nextExpectedActivity()).isNull();
    assertThat(updated.isMisdirected()).isFalse();
    assertThat(updated.transportStatus()).isEqualTo(TransportStatus.ONBOARD_CARRIER);
    assertThat(updated.lastKnownLocation()).isSameAs(FIHEL);
    assertThat(updated.currentVoyage()).isSameAs(V200);
    assertThat(updated.isUnloadedAtDestination()).isFalse();
    assertThat(original.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
    assertThat(original.estimatedTimeOfArrival()).isEqualTo(ARRIVAL);
    assertThat(original.nextExpectedActivity())
      .isEqualTo(new HandlingActivity(HandlingEvent.Type.UNLOAD, NLRTM, V200));
  }

  @Test
  @DisplayName("UT-007 updateOnRouting 換成新行程後，沿用原本最後事件重算偏離，ETA 與下一步為 null")
  void updateOnRoutingRecalculatesMisdirectionWithNewItinerary() {
    Delivery original = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);

    Delivery updated = original.updateOnRouting(ROUTE, ITINERARY_WITH_OTHER_LEG2_VOYAGE);

    assertThat(updated.isMisdirected()).isTrue();
    assertThat(updated.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
    assertThat(updated.estimatedTimeOfArrival()).isNull();
    assertThat(updated.nextExpectedActivity()).isNull();
    assertThat(updated.transportStatus()).isEqualTo(TransportStatus.ONBOARD_CARRIER);
    assertThat(updated.lastKnownLocation()).isSameAs(FIHEL);
    assertThat(updated.currentVoyage()).isSameAs(V200);
  }

  @Test
  @DisplayName("UT-008 updateOnRouting 換成符合的路線後，MISROUTED 變為 ROUTED 並算出 ETA 與下一步")
  void updateOnRoutingTurnsMisroutedIntoRoutedWithNewRoute() {
    Delivery original = new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE_DEADLINE_BEFORE_ARRIVAL);

    Delivery updated = original.updateOnRouting(ROUTE, ITINERARY);

    assertThat(updated.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
    assertThat(updated.estimatedTimeOfArrival()).isEqualTo(ARRIVAL);
    assertThat(updated.nextExpectedActivity())
      .isEqualTo(new HandlingActivity(HandlingEvent.Type.LOAD, SESTO, V100));
    assertThat(updated.transportStatus()).isEqualTo(TransportStatus.IN_PORT);
    assertThat(updated.lastKnownLocation()).isSameAs(SESTO);
    assertThat(original.routingStatus()).isEqualTo(RoutingStatus.MISROUTED);
  }

  // ---------- transportStatus / lastKnownLocation / currentVoyage ----------

  @Test
  @DisplayName("UT-009 沒有任何處理事件時，運輸狀態為 NOT_RECEIVED")
  void transportStatusIsNotReceivedWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.transportStatus()).isEqualTo(TransportStatus.NOT_RECEIVED);
  }

  @ParameterizedTest(name = "最後事件為 {0} 時運輸狀態為 {2}")
  @MethodSource("lastEventTransportStatuses")
  @DisplayName("UT-010 依最後事件類型決定運輸狀態，LOAD、UNLOAD、RECEIVE、CUSTOMS、CLAIM 五種各測一次")
  void transportStatusFollowsLastEventType(String eventName, HandlingEvent lastEvent, TransportStatus expected) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.transportStatus()).as(eventName).isEqualTo(expected);
  }

  @Test
  @DisplayName("UT-011 有最後事件時，lastKnownLocation 為該事件的地點")
  void lastKnownLocationIsLocationOfLastEvent() {
    Delivery delivery = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);

    assertThat(delivery.lastKnownLocation()).isSameAs(FIHEL);
  }

  @Test
  @DisplayName("UT-012 沒有處理事件時，lastKnownLocation 為 Location.UNKNOWN 而不是 null")
  void lastKnownLocationIsUnknownLocationWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.lastKnownLocation()).isNotNull().isSameAs(Location.UNKNOWN);
  }

  @Test
  @DisplayName("UT-013 最後事件為 LOAD 時，currentVoyage 為該事件的航次 V200")
  void currentVoyageIsVoyageOfLoadEvent() {
    Delivery delivery = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);

    assertThat(delivery.currentVoyage()).isSameAs(V200);
  }

  @Test
  @DisplayName("UT-014 沒有處理事件時，currentVoyage 為 Voyage.NONE")
  void currentVoyageIsNoneWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.currentVoyage()).isSameAs(Voyage.NONE);
  }

  @ParameterizedTest(name = "最後事件為 {0} 時 currentVoyage 為 Voyage.NONE")
  @MethodSource("nonLoadLastEvents")
  @DisplayName("UT-015 最後事件不是 LOAD 時，currentVoyage 為 Voyage.NONE，即使事件本身帶有航次")
  void currentVoyageIsNoneWhenLastEventIsNotLoad(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.currentVoyage()).as(eventName).isSameAs(Voyage.NONE);
  }

  // ---------- misdirection ----------

  @Test
  @DisplayName("UT-016 沒有處理事件時，isMisdirected 為 false")
  void notMisdirectedWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.isMisdirected()).isFalse();
  }

  @Test
  @DisplayName("UT-017 沒有處理事件且行程為 null 時，isMisdirected 為 false")
  void notMisdirectedWithoutEventAndWithoutItinerary() {
    Delivery delivery = new Delivery(null, null, ROUTE);

    assertThat(delivery.isMisdirected()).isFalse();
  }

  @ParameterizedTest(name = "{0} 時 isMisdirected 為 true")
  @MethodSource("eventsOutsideItinerary")
  @DisplayName("UT-018 最後事件的地點不在行程中時，isMisdirected 為 true")
  void misdirectedWhenEventLocationIsNotOnItinerary(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.isMisdirected()).as(eventName).isTrue();
  }

  @ParameterizedTest(name = "{0} 時 isMisdirected 為 false")
  @MethodSource("eventsOnItinerary")
  @DisplayName("UT-019 最後事件符合行程時，isMisdirected 為 false")
  void notMisdirectedWhenEventMatchesItinerary(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.isMisdirected()).as(eventName).isFalse();
  }

  @ParameterizedTest(name = "{0} 時 isMisdirected 為 true")
  @MethodSource("eventsWithWrongVoyage")
  @DisplayName("UT-020 LOAD 或 UNLOAD 的地點符合行程但航次不同時，isMisdirected 為 true")
  void misdirectedWhenLoadOrUnloadHasWrongVoyage(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.isMisdirected()).as(eventName).isTrue();
  }

  @ParameterizedTest(name = "{0} 時 isMisdirected 為 false")
  @MethodSource("customsEventsAnywhere")
  @DisplayName("UT-021 CUSTOMS 事件不論地點在哪裡，isMisdirected 都為 false")
  void customsEventIsNeverMisdirected(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.isMisdirected()).as(eventName).isFalse();
  }

  // ---------- routing status ----------

  @Test
  @DisplayName("UT-022 行程為 null 且沒有處理事件時，routingStatus 為 NOT_ROUTED，ETA 與下一步為 null")
  void routingStatusIsNotRoutedWithoutItinerary() {
    Delivery delivery = new Delivery(null, null, ROUTE);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.NOT_ROUTED);
    assertThat(delivery.estimatedTimeOfArrival()).isNull();
    assertThat(delivery.nextExpectedActivity()).isNull();
  }

  @Test
  @DisplayName("UT-023 行程的起點、終點符合路線且在期限前抵達時，routingStatus 為 ROUTED")
  void routingStatusIsRoutedWhenItinerarySatisfiesRoute() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
  }

  @ParameterizedTest(name = "{0} 時 routingStatus 為 MISROUTED")
  @MethodSource("routesWithSingleEndpointMismatch")
  @DisplayName("UT-024 行程的起點或終點其中一項不符時，routingStatus 為 MISROUTED")
  void routingStatusIsMisroutedWhenOneEndpointDiffers(String mismatch, RouteSpecification route) {
    Delivery delivery = new Delivery(null, ITINERARY, route);

    assertThat(delivery.routingStatus()).as(mismatch).isEqualTo(RoutingStatus.MISROUTED);
  }

  @Test
  @DisplayName("UT-025 最後抵達時間剛好等於期限時，routingStatus 為 MISROUTED")
  void routingStatusIsMisroutedWhenArrivalEqualsDeadline() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.MISROUTED);
  }

  @Test
  @DisplayName("UT-026 最後抵達時間早於期限 1 奈秒時，routingStatus 為 ROUTED")
  void routingStatusIsRoutedWhenArrivalIsOneNanoBeforeDeadline() {
    RouteSpecification route = new RouteSpecification(SESTO, DEHAM, ARRIVAL.plusNanos(1));

    Delivery delivery = new Delivery(null, ITINERARY, route);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
  }

  @Test
  @DisplayName("UT-027 最後抵達時間晚於期限 1 奈秒時，routingStatus 為 MISROUTED")
  void routingStatusIsMisroutedWhenArrivalIsOneNanoAfterDeadline() {
    RouteSpecification route = new RouteSpecification(SESTO, DEHAM, ARRIVAL.minusNanos(1));

    Delivery delivery = new Delivery(null, ITINERARY, route);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.MISROUTED);
  }

  // ---------- ETA ----------

  @Test
  @DisplayName("UT-028 ROUTED 且未偏離時，ETA 為行程最後一段的卸貨時間 2025-01-07T12:00:00Z")
  void estimatedArrivalIsUnloadTimeOfLastLegWhenOnTrack() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.estimatedTimeOfArrival()).isEqualTo(ARRIVAL);
  }

  @ParameterizedTest(name = "{0} 時 ETA 與下一步為 null")
  @MethodSource("misroutedNotMisdirectedEvents")
  @DisplayName("UT-029 MISROUTED 但未偏離時，ETA 與 nextExpectedActivity 都為 null")
  void etaAndNextActivityAreNullWhenMisroutedButNotMisdirected(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE);

    assertThat(delivery.estimatedTimeOfArrival()).as(eventName).isNull();
    assertThat(delivery.nextExpectedActivity()).as(eventName).isNull();
  }

  @Test
  @DisplayName("UT-030 ROUTED 但已偏離時，ETA 與 nextExpectedActivity 為 null，且 routingStatus 仍為 ROUTED")
  void etaAndNextActivityAreNullWhenRoutedButMisdirected() {
    Delivery delivery = new Delivery(LOADED_USNYC_V100, ITINERARY, ROUTE);

    assertThat(delivery.routingStatus()).isEqualTo(RoutingStatus.ROUTED);
    assertThat(delivery.isMisdirected()).isTrue();
    assertThat(delivery.estimatedTimeOfArrival()).isNull();
    assertThat(delivery.nextExpectedActivity()).isNull();
  }

  // ---------- next expected activity ----------

  @Test
  @DisplayName("UT-031 在正軌且沒有處理事件時，下一步為在路線起點 SESTO 的 RECEIVE，航次為 null")
  void nextActivityIsReceiveAtOriginWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity())
      .isEqualTo(new HandlingActivity(HandlingEvent.Type.RECEIVE, SESTO));
  }

  @Test
  @DisplayName("UT-032 在正軌且最後事件為 RECEIVE 時，下一步為第一段的裝貨地點 SESTO 上 LOAD，航次為 V100")
  void nextActivityIsLoadOfFirstLegAfterReceive() {
    Delivery delivery = new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity())
      .isEqualTo(new HandlingActivity(HandlingEvent.Type.LOAD, SESTO, V100));
  }

  @ParameterizedTest(name = "{0} 之後的下一步符合預期")
  @MethodSource("loadEventsAndNextUnloads")
  @DisplayName("UT-033 在正軌且最後事件為 LOAD 時，下一步為同一段的卸貨地點 UNLOAD，航次為該段航次")
  void nextActivityIsUnloadOfSameLegAfterLoad(String eventName, HandlingActivity expected, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity()).as(eventName).isEqualTo(expected);
  }

  @ParameterizedTest(name = "{0} 之後的下一步符合預期")
  @MethodSource("midRouteUnloadsAndNextLoads")
  @DisplayName("UT-034 在正軌且最後事件為中途段的 UNLOAD 時，下一步為下一段的裝貨地點 LOAD，航次為下一段的航次")
  void nextActivityIsLoadOfNextLegAfterMidRouteUnload(String eventName, HandlingActivity expected, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity()).as(eventName).isEqualTo(expected);
  }

  @Test
  @DisplayName("UT-035 在正軌且最後事件為最後一段的 UNLOAD 時，下一步為在 DEHAM 的 CLAIM，航次為 null")
  void nextActivityIsClaimAfterUnloadOfLastLeg() {
    Delivery delivery = new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity())
      .isEqualTo(new HandlingActivity(HandlingEvent.Type.CLAIM, DEHAM));
  }

  @ParameterizedTest(name = "最後事件為 {0} 時下一步為 null，ETA 仍為 2025-01-07T12:00:00Z")
  @MethodSource("claimOrCustomsEvents")
  @DisplayName("UT-036 在正軌且最後事件為 CLAIM 或 CUSTOMS 時，下一步為 null，ETA 仍為最後一段的卸貨時間")
  void nextActivityIsNullAfterClaimOrCustomsButEtaRemains(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.nextExpectedActivity()).as(eventName).isNull();
    assertThat(delivery.estimatedTimeOfArrival()).as(eventName).isEqualTo(ARRIVAL);
  }

  // ---------- isUnloadedAtDestination ----------

  @Test
  @DisplayName("UT-037 最後事件為在路線目的地 DEHAM 的 UNLOAD 時，isUnloadedAtDestination 為 true")
  void unloadedAtDestinationWhenLastEventIsUnloadAtDestination() {
    Delivery delivery = new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE);

    assertThat(delivery.isUnloadedAtDestination()).isTrue();
  }

  @Test
  @DisplayName("UT-038 沒有處理事件時，isUnloadedAtDestination 為 false")
  void notUnloadedAtDestinationWithoutAnyEvent() {
    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    assertThat(delivery.isUnloadedAtDestination()).isFalse();
  }

  @Test
  @DisplayName("UT-039 最後事件為非目的地 FIHEL 的 UNLOAD 時，isUnloadedAtDestination 為 false")
  void notUnloadedAtDestinationWhenUnloadedAtIntermediateLocation() {
    Delivery delivery = new Delivery(UNLOADED_FIHEL_V100, ITINERARY, ROUTE);

    assertThat(delivery.isUnloadedAtDestination()).isFalse();
  }

  @ParameterizedTest(name = "在目的地發生 {0} 時 isUnloadedAtDestination 為 false")
  @MethodSource("nonUnloadEventsAtDestination")
  @DisplayName("UT-040 在目的地發生的事件不是 UNLOAD 時，isUnloadedAtDestination 為 false")
  void notUnloadedAtDestinationForNonUnloadEventAtDestination(String eventName, HandlingEvent lastEvent) {
    Delivery delivery = new Delivery(lastEvent, ITINERARY, ROUTE);

    assertThat(delivery.isUnloadedAtDestination()).as(eventName).isFalse();
  }

  // ---------- calculatedAt ----------

  @Test
  @DisplayName("UT-041 calculatedAt 為建立當下的時間，介於建立前後取得的 Instant.now() 之間")
  void calculatedAtIsWithinConstructionWindow() {
    Instant before = Instant.now();

    Delivery delivery = new Delivery(null, ITINERARY, ROUTE);

    Instant after = Instant.now();
    assertThat(delivery.calculatedAt()).isAfterOrEqualTo(before).isBeforeOrEqualTo(after);
  }

  // ---------- equality and hashCode ----------

  @Test
  @DisplayName("UT-042 欄位完全相同（含 calculatedAt）的兩個 Delivery，sameValueAs、equals 為 true 且 hashCode 相同")
  void deliveriesWithSameFieldsAreEqual() {
    Delivery first = baseDelivery();
    Delivery second = baseDelivery();

    assertThat(first.sameValueAs(second)).isTrue();
    assertThat(first.equals(second)).isTrue();
    assertThat(first.hashCode()).isEqualTo(second.hashCode());
  }

  @Test
  @DisplayName("UT-049 currentVoyage 有值時參與比較：相同航次的兩個 Delivery 相等，改成不同航次後不相等")
  void currentVoyageParticipatesInEqualityWhenPresent() {
    Delivery first = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);
    Delivery second = new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE);
    setField(first, "calculatedAt", BASE_CALCULATED_AT);
    setField(second, "calculatedAt", BASE_CALCULATED_AT);

    assertThat(first.sameValueAs(second)).isTrue();
    assertThat(first.equals(second)).isTrue();

    setField(second, "currentVoyage", V999);

    assertThat(first.sameValueAs(second)).isFalse();
    assertThat(first.equals(second)).isFalse();
  }

  @ParameterizedTest(name = "只改 {0} 時 sameValueAs 與 equals 為 false")
  @ValueSource(strings = {
    "transportStatus", "lastKnownLocation", "currentVoyage", "misdirected", "eta",
    "nextExpectedActivity", "isUnloadedAtDestination", "routingStatus", "calculatedAt", "lastEvent"
  })
  @DisplayName("UT-043 十個欄位中任一欄位不同時，sameValueAs 與 equals 為 false")
  void deliveriesDifferingInAnySingleFieldAreNotEqual(String fieldName) {
    Delivery base = baseDelivery();
    Delivery variant = variantChanging(fieldName);

    assertThat(base.sameValueAs(variant)).as(fieldName).isFalse();
    assertThat(base.equals(variant)).as(fieldName).isFalse();
  }

  @Test
  @DisplayName("UT-044 equals 對自己為 true，對 null 與其他型別為 false，sameValueAs(null) 為 false")
  void equalsAndSameValueAsRejectNullAndOtherTypes() {
    Delivery delivery = baseDelivery();

    assertThat(delivery.equals(delivery)).isTrue();
    assertThat(delivery.equals(null)).isFalse();
    assertThat(delivery.equals("not a delivery")).isFalse();
    assertThat(delivery.sameValueAs((Delivery) null)).isFalse();
  }

  @ParameterizedTest(name = "只改 {0} 時 hashCode 不同")
  @ValueSource(strings = {
    "transportStatus", "lastKnownLocation", "currentVoyage", "misdirected", "eta",
    "nextExpectedActivity", "isUnloadedAtDestination", "routingStatus", "calculatedAt", "lastEvent"
  })
  @DisplayName("UT-045 hashCode 納入十個欄位，只改其中一個欄位時 hashCode 不同")
  void hashCodeChangesWhenAnySingleFieldChanges(String fieldName) {
    Delivery base = baseDelivery();
    Delivery variant = variantChanging(fieldName);

    assertThat(variant.hashCode()).as(fieldName).isNotEqualTo(base.hashCode());
  }

  // ---------- 各種物件狀態的查詢與 updateOnRouting ----------

  @ParameterizedTest(name = "{0}")
  @MethodSource("receiverStates")
  @DisplayName("UT-046 不同物件狀態下，各查詢方法回傳手算的預期值")
  void queriesReturnExpectedValuesForEachReceiverState(String stateName, Delivery receiver, Snapshot expected) {
    expected.assertMatches(receiver);
  }

  @ParameterizedTest(name = "{0}")
  @MethodSource("receiverOnly")
  @DisplayName("UT-048 不同物件狀態下，路線為 null 時 updateOnRouting 拋出 NPE，訊息為 Route specification is required")
  void updateOnRoutingRejectsNullRouteForEachReceiverState(String stateName, Delivery receiver) {
    assertThatThrownBy(() -> receiver.updateOnRouting(null, ITINERARY))
      .isInstanceOf(NullPointerException.class)
      .hasMessage("Route specification is required");
  }

  @ParameterizedTest(name = "{0}")
  @MethodSource("receiverStatesAfterUpdate")
  @DisplayName("UT-047 不同物件狀態下，updateOnRouting 依新路線與行程回傳預期的快照")
  void updateOnRoutingReturnsExpectedSnapshotForEachReceiverState(String stateName, Delivery receiver, Snapshot expected) {
    Delivery updated = receiver.updateOnRouting(ROUTE, ITINERARY);

    expected.assertMatches(updated);
  }

  // ---------- helpers ----------

  private static final class Snapshot {
    private final TransportStatus transportStatus;
    private final Location lastKnownLocation;
    private final Voyage currentVoyage;
    private final boolean misdirected;
    private final Instant eta;
    private final HandlingActivity nextExpectedActivity;
    private final boolean unloadedAtDestination;
    private final RoutingStatus routingStatus;

    Snapshot(TransportStatus transportStatus,
             Location lastKnownLocation,
             Voyage currentVoyage,
             boolean misdirected,
             Instant eta,
             HandlingActivity nextExpectedActivity,
             boolean unloadedAtDestination,
             RoutingStatus routingStatus) {
      this.transportStatus = transportStatus;
      this.lastKnownLocation = lastKnownLocation;
      this.currentVoyage = currentVoyage;
      this.misdirected = misdirected;
      this.eta = eta;
      this.nextExpectedActivity = nextExpectedActivity;
      this.unloadedAtDestination = unloadedAtDestination;
      this.routingStatus = routingStatus;
    }

    void assertMatches(Delivery delivery) {
      assertThat(delivery.transportStatus()).isEqualTo(transportStatus);
      assertThat(delivery.lastKnownLocation()).isEqualTo(lastKnownLocation);
      assertThat(delivery.currentVoyage()).isEqualTo(currentVoyage);
      assertThat(delivery.isMisdirected()).isEqualTo(misdirected);
      assertThat(delivery.estimatedTimeOfArrival()).isEqualTo(eta);
      assertThat(delivery.nextExpectedActivity()).isEqualTo(nextExpectedActivity);
      assertThat(delivery.isUnloadedAtDestination()).isEqualTo(unloadedAtDestination);
      assertThat(delivery.routingStatus()).isEqualTo(routingStatus);
    }
  }

  private static Voyage voyage(String number, Location from, Location to, Instant departure, Instant arrival) {
    return new Voyage.Builder(new VoyageNumber(number), from).addMovement(to, departure, arrival).build();
  }

  private static HandlingEvent noVoyageEvent(HandlingEvent.Type type, Location location, String completion) {
    Instant completionTime = Instant.parse(completion);
    return new HandlingEvent(CARGO, completionTime, completionTime.plusSeconds(60), type, location);
  }

  private static HandlingEvent voyageEvent(HandlingEvent.Type type, Location location, Voyage voyage, String completion) {
    Instant completionTime = Instant.parse(completion);
    return new HandlingEvent(CARGO, completionTime, completionTime.plusSeconds(60), type, location, voyage);
  }

  private static Delivery baseDelivery() {
    Delivery delivery = new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE);
    setField(delivery, "calculatedAt", BASE_CALCULATED_AT);
    return delivery;
  }

  private static Delivery variantChanging(String fieldName) {
    Delivery variant = baseDelivery();
    setField(variant, fieldName, changedValue(fieldName));
    return variant;
  }

  private static Object changedValue(String fieldName) {
    switch (fieldName) {
      case "transportStatus":
        return TransportStatus.CLAIMED;
      case "lastKnownLocation":
        return USNYC;
      case "currentVoyage":
        return V999;
      case "misdirected":
        return Boolean.TRUE;
      case "eta":
        return DEADLINE;
      case "nextExpectedActivity":
        return new HandlingActivity(HandlingEvent.Type.CLAIM, DEHAM);
      case "isUnloadedAtDestination":
        return Boolean.TRUE;
      case "routingStatus":
        return RoutingStatus.MISROUTED;
      case "calculatedAt":
        return BASE_CALCULATED_AT.plusNanos(1);
      case "lastEvent":
        return CLAIMED_DEHAM;
      default:
        throw new IllegalArgumentException("Unknown field: " + fieldName);
    }
  }

  private static void setField(Object target, String fieldName, Object value) {
    try {
      Field field = Delivery.class.getDeclaredField(fieldName);
      field.setAccessible(true);
      field.set(target, value);
    } catch (ReflectiveOperationException e) {
      throw new IllegalStateException(e);
    }
  }

  // ---------- argument sources ----------

  static Stream<Arguments> lastEventTransportStatuses() {
    return Stream.of(
      Arguments.of("LOAD", LOADED_FIHEL_V200, TransportStatus.ONBOARD_CARRIER),
      Arguments.of("UNLOAD", UNLOADED_FIHEL_V100, TransportStatus.IN_PORT),
      Arguments.of("RECEIVE", RECEIVED_SESTO, TransportStatus.IN_PORT),
      Arguments.of("CUSTOMS", CUSTOMS_FIHEL, TransportStatus.IN_PORT),
      Arguments.of("CLAIM", CLAIMED_DEHAM, TransportStatus.CLAIMED));
  }

  static Stream<Arguments> nonLoadLastEvents() {
    return Stream.of(
      Arguments.of("UNLOAD（事件帶有航次）", UNLOADED_FIHEL_V100),
      Arguments.of("RECEIVE", RECEIVED_SESTO),
      Arguments.of("CUSTOMS", CUSTOMS_FIHEL),
      Arguments.of("CLAIM", CLAIMED_DEHAM));
  }

  static Stream<Arguments> eventsOutsideItinerary() {
    return Stream.of(
      Arguments.of("RECEIVE 在 USNYC", RECEIVED_USNYC),
      Arguments.of("LOAD 在 USNYC 搭 V100", LOADED_USNYC_V100),
      Arguments.of("UNLOAD 在 USNYC 搭 V100", UNLOADED_USNYC_V100),
      Arguments.of("CLAIM 在 USNYC", CLAIMED_USNYC));
  }

  static Stream<Arguments> eventsOnItinerary() {
    return Stream.of(
      Arguments.of("RECEIVE 在 SESTO", RECEIVED_SESTO),
      Arguments.of("LOAD 在 SESTO 搭 V100", LOADED_SESTO_V100),
      Arguments.of("UNLOAD 在 DEHAM 搭 V300", UNLOADED_DEHAM_V300),
      Arguments.of("CLAIM 在 DEHAM", CLAIMED_DEHAM));
  }

  static Stream<Arguments> eventsWithWrongVoyage() {
    return Stream.of(
      Arguments.of("LOAD 在 SESTO 搭 V999", LOADED_SESTO_V999),
      Arguments.of("UNLOAD 在 FIHEL 搭 V999", UNLOADED_FIHEL_V999),
      Arguments.of("LOAD 在 FIHEL 搭 V100", LOADED_FIHEL_V100),
      Arguments.of("UNLOAD 在 FIHEL 搭 V200", UNLOADED_FIHEL_V200));
  }

  static Stream<Arguments> customsEventsAnywhere() {
    return Stream.of(
      Arguments.of("CUSTOMS 在 USNYC", CUSTOMS_USNYC),
      Arguments.of("CUSTOMS 在 SESTO", CUSTOMS_SESTO),
      Arguments.of("CUSTOMS 在 DEHAM", CUSTOMS_DEHAM));
  }

  static Stream<Arguments> routesWithSingleEndpointMismatch() {
    return Stream.of(
      Arguments.of("起點不符（FIHEL 對 SESTO）", new RouteSpecification(FIHEL, DEHAM, DEADLINE)),
      Arguments.of("終點不符（NLRTM 對 DEHAM）", new RouteSpecification(SESTO, NLRTM, DEADLINE)));
  }

  static Stream<Arguments> misroutedNotMisdirectedEvents() {
    return Stream.of(
      Arguments.of("沒有處理事件", null),
      Arguments.of("RECEIVE 在 SESTO", RECEIVED_SESTO));
  }

  static Stream<Arguments> loadEventsAndNextUnloads() {
    return Stream.of(
      Arguments.of("LOAD 在 SESTO 搭 V100（第一段）", new HandlingActivity(HandlingEvent.Type.UNLOAD, FIHEL, V100), LOADED_SESTO_V100),
      Arguments.of("LOAD 在 FIHEL 搭 V200（第二段）", new HandlingActivity(HandlingEvent.Type.UNLOAD, NLRTM, V200), LOADED_FIHEL_V200));
  }

  static Stream<Arguments> midRouteUnloadsAndNextLoads() {
    return Stream.of(
      Arguments.of("UNLOAD 在 FIHEL 搭 V100", new HandlingActivity(HandlingEvent.Type.LOAD, FIHEL, V200), UNLOADED_FIHEL_V100),
      Arguments.of("UNLOAD 在 NLRTM 搭 V200", new HandlingActivity(HandlingEvent.Type.LOAD, NLRTM, V300), UNLOADED_NLRTM_V200));
  }

  static Stream<Arguments> claimOrCustomsEvents() {
    return Stream.of(
      Arguments.of("CLAIM 在 DEHAM", CLAIMED_DEHAM),
      Arguments.of("CUSTOMS 在 FIHEL", CUSTOMS_FIHEL));
  }

  static Stream<Arguments> nonUnloadEventsAtDestination() {
    return Stream.of(
      Arguments.of("CLAIM", CLAIMED_DEHAM),
      Arguments.of("CUSTOMS", CUSTOMS_DEHAM),
      Arguments.of("RECEIVE", RECEIVED_DEHAM),
      Arguments.of("LOAD 搭 V300", LOADED_DEHAM_V300));
  }

  static Stream<Arguments> receiverStates() {
    return Stream.of(
      Arguments.of("無事件、行程與路線正常", new Delivery(null, ITINERARY, ROUTE), SNAPSHOT_NO_EVENT),
      Arguments.of("無事件、行程為 null", new Delivery(null, null, ROUTE), SNAPSHOT_NO_ITINERARY),
      Arguments.of("LOAD 於 USNYC（偏離）", new Delivery(LOADED_USNYC_V100, ITINERARY, ROUTE), SNAPSHOT_MISDIRECTED_LOAD),
      Arguments.of("UNLOAD 於目的地 DEHAM", new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE), SNAPSHOT_UNLOADED_AT_DESTINATION),
      Arguments.of("CLAIM 於 DEHAM", new Delivery(CLAIMED_DEHAM, ITINERARY, ROUTE), SNAPSHOT_CLAIMED),
      Arguments.of("CUSTOMS 於 FIHEL", new Delivery(CUSTOMS_FIHEL, ITINERARY, ROUTE), SNAPSHOT_CUSTOMS),
      Arguments.of("UNLOAD 於目的地 DEHAM，路線不符", new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_UNLOADED_MISROUTED),
      Arguments.of("RECEIVE 於 SESTO，路線不符", new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_RECEIVED_MISROUTED),
      Arguments.of("CLAIM 於 DEHAM，路線不符", new Delivery(CLAIMED_DEHAM, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_CLAIMED_MISROUTED),
      Arguments.of("CUSTOMS 於 FIHEL，路線不符", new Delivery(CUSTOMS_FIHEL, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_CUSTOMS_MISROUTED),
      Arguments.of("LOAD 於 FIHEL 搭 V200", new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE), SNAPSHOT_LOADED_V200),
      Arguments.of("UNLOAD 於 FIHEL 搭 V100（中途）", new Delivery(UNLOADED_FIHEL_V100, ITINERARY, ROUTE), SNAPSHOT_UNLOADED_MID_ROUTE));
  }

  static Stream<Arguments> receiverOnly() {
    return receiverStates().map(args -> Arguments.of(args.get()[0], args.get()[1]));
  }

  static Stream<Arguments> receiverStatesAfterUpdate() {
    return Stream.of(
      Arguments.of("無事件、行程與路線正常", new Delivery(null, ITINERARY, ROUTE), SNAPSHOT_NO_EVENT),
      Arguments.of("無事件、行程為 null", new Delivery(null, null, ROUTE), SNAPSHOT_NO_EVENT),
      Arguments.of("LOAD 於 USNYC（偏離）", new Delivery(LOADED_USNYC_V100, ITINERARY, ROUTE), SNAPSHOT_MISDIRECTED_LOAD),
      Arguments.of("UNLOAD 於目的地 DEHAM", new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE), SNAPSHOT_UNLOADED_AT_DESTINATION),
      Arguments.of("CLAIM 於 DEHAM", new Delivery(CLAIMED_DEHAM, ITINERARY, ROUTE), SNAPSHOT_CLAIMED),
      Arguments.of("CUSTOMS 於 FIHEL", new Delivery(CUSTOMS_FIHEL, ITINERARY, ROUTE), SNAPSHOT_CUSTOMS),
      Arguments.of("UNLOAD 於目的地 DEHAM，路線不符", new Delivery(UNLOADED_DEHAM_V300, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_UNLOADED_AT_DESTINATION),
      Arguments.of("RECEIVE 於 SESTO，路線不符", new Delivery(RECEIVED_SESTO, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_RECEIVED_ROUTED),
      Arguments.of("CLAIM 於 DEHAM，路線不符", new Delivery(CLAIMED_DEHAM, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_CLAIMED),
      Arguments.of("CUSTOMS 於 FIHEL，路線不符", new Delivery(CUSTOMS_FIHEL, ITINERARY, ROUTE_ARRIVAL_EQUALS_DEADLINE), SNAPSHOT_CUSTOMS),
      Arguments.of("LOAD 於 FIHEL 搭 V200", new Delivery(LOADED_FIHEL_V200, ITINERARY, ROUTE), SNAPSHOT_LOADED_V200),
      Arguments.of("UNLOAD 於 FIHEL 搭 V100（中途）", new Delivery(UNLOADED_FIHEL_V100, ITINERARY, ROUTE), SNAPSHOT_UNLOADED_MID_ROUTE));
  }
}
