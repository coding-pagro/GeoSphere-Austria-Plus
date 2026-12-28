"""Regeln des Regen-Nowcasts (#131): Raster, Beginn, Ende, Menge, „Regen erwartet“."""
from __future__ import annotations

import tracemalloc
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.geosphere_austria_plus.rain_nowcast import (
    RainOutlook,
    RainStep,
    floor_to_step,
    rain_outlook,
)

# Mitten im Schritt 14:00–14:15; der laufende Schritt ist mit 14:15 gestempelt.
NOW = datetime(2026, 12, 28, 14, 7, 30, tzinfo=timezone.utc)
T0 = datetime(2026, 12, 28, 14, 15, tzinfo=timezone.utc)


def at(hour, minute):
    return datetime(2026, 12, 28, hour, minute, tzinfo=timezone.utc)


def steps(*values, first=T0):
    return [RainStep(first + timedelta(minutes=15 * i), v) for i, v in enumerate(values)]


def outlook(*values, now=NOW, first=T0):
    return rain_outlook(steps(*values, first=first), now)


def test_dry():
    assert outlook(0.0, 0.0, 0.0, 0.0, 0.0) == RainOutlook(None, None, 0.0, False)


def test_rain_starts_later():
    """Dritter Schritt (14:30–14:45) ist der erste nasse, der fünfte wieder trocken."""
    assert outlook(0.0, 0.01, 0.3, 0.2, 0.0) == RainOutlook(at(14, 30), at(15, 0), 0.51, True)


def test_already_raining():
    assert outlook(0.4, 0.2, 0.0, 0.0) == RainOutlook(None, at(14, 30), 0.6, True)


def test_rain_lasts_beyond_the_horizon():
    assert outlook(0.0, 0.2, 0.2, 0.2) == RainOutlook(at(14, 15), None, 0.6, True)
    assert outlook(0.2, 0.2, 0.2, 0.2).end is None


def test_single_dry_step_ends_the_first_of_two_phases():
    result = outlook(0.0, 0.2, 0.0, 0.5, 0.5, 0.0)
    assert (result.start, result.end) == (at(14, 15), at(14, 30))


def test_start_stays_unknown_while_raining():
    """Auch wenn nach einer Pause eine zweite Phase folgt."""
    result = outlook(0.2, 0.0, 0.5, 0.0)
    assert (result.start, result.end) == (None, at(14, 15))


@pytest.mark.parametrize(("rr", "wet"), [(0.02, True), (0.0199, False), (0.01, False)])
def test_threshold(rr, wet):
    result = outlook(0.0, rr, 0.0, 0.0)
    assert result.expected is wet
    assert result.start == (at(14, 15) if wet else None)


def test_amount_includes_traces_and_only_four_steps():
    assert outlook(0.01, 0.01, 0.01, 0.01, 9.0) == RainOutlook(at(15, 0), None, 0.04, False)


def test_light_rain_announced_as_traces():
    """So kündigt der Nowcast Regen meist an: lauter kleine Werte."""
    result = outlook(0.0, 0.02, 0.04, 0.05, 0.0)
    assert (result.start, result.amount, result.expected) == (at(14, 15), 0.11, True)


@pytest.mark.parametrize(("rr", "ends"), [(0.1, False), (0.0999, True), (0.02, True), (0.0, True)])
def test_rain_ends_below_the_end_threshold(rr, ends):
    """Das Ende hat eine eigene, höhere Schwelle als der Beginn."""
    assert outlook(0.5, rr, rr, rr).end == (at(14, 15) if ends else None)


def test_rain_after_the_window_is_not_expected():
    result = outlook(0.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    assert (result.start, result.end, result.expected) == (at(15, 0), at(15, 15), False)


def test_past_steps_are_ignored():
    past = steps(5.0, 5.0, first=at(13, 45))
    assert rain_outlook(past + steps(0.0, 0.0, 0.0, 0.0), NOW) == RainOutlook(None, None, 0.0, False)
    assert rain_outlook(past, NOW) == RainOutlook(None, None, None, None)


def test_step_ending_now_is_over():
    """t == jetzt: Der Schritt ist vorbei, der nächste läuft."""
    result = rain_outlook(steps(5.0, 0.0, 0.0, 0.0, 0.0), T0)
    assert result == RainOutlook(None, None, 0.0, False)


def test_last_microsecond_of_a_step():
    result = rain_outlook(steps(5.0, 0.0, 0.0, 0.0), T0 - timedelta(microseconds=1))
    assert result == RainOutlook(None, at(14, 15), 5.0, True)


def test_empty():
    assert rain_outlook([], NOW) == RainOutlook(None, None, None, None)


class TestGaps:
    """Fehlende Werte sind nicht trocken."""

    def test_gap_before_the_rain(self):
        assert outlook(0.0, None, 0.5, 0.0) == RainOutlook(None, None, None, True)

    def test_gap_during_the_rain_hides_only_the_end(self):
        assert outlook(0.0, 0.5, None, 0.0) == RainOutlook(at(14, 15), None, None, True)

    def test_gap_after_the_rain(self):
        assert outlook(0.0, 0.5, 0.0, None) == RainOutlook(at(14, 15), at(14, 30), None, True)

    def test_gap_in_a_dry_window(self):
        assert outlook(0.0, 0.0, None, 0.0) == RainOutlook(None, None, None, None)

    def test_gap_behind_the_window(self):
        assert outlook(0.0, 0.0, 0.0, 0.0, None, 1.0) == RainOutlook(None, None, 0.0, False)

    def test_missing_first_timestamp(self):
        """Der nasse zweite Schritt wird nicht zum laufenden."""
        assert rain_outlook(steps(0.0, 0.5, 0.0, 0.0)[1:], NOW) == RainOutlook(
            None, None, None, True
        )

    def test_missing_middle_timestamp(self):
        series = steps(0.0, 0.0, 0.5, 0.0, 0.0)
        del series[1]
        assert rain_outlook(series, NOW) == RainOutlook(None, None, None, True)

    def test_step_behind_the_window_does_not_move_up(self):
        """Drei trockene Schritte und eine Lücke im Fenster, nass erst danach."""
        series = steps(0.0, 0.0, 0.0, 0.0, 0.5)
        del series[1]
        assert rain_outlook(series, NOW) == RainOutlook(None, None, None, None)

    @pytest.mark.parametrize(("values", "expected"), [
        ((0.0, 0.0, 0.0), None), ((0.0, 0.5, 0.0), True), ((0.0,), None),
    ])
    def test_fewer_than_four_steps(self, values, expected):
        result = outlook(*values)
        assert (result.amount, result.expected) == (None, expected)


class TestTimestamps:
    def test_order_does_not_matter(self):
        series = steps(0.0, 0.0, 0.5, 0.0, 0.0)
        assert rain_outlook(series[::-1], NOW) == rain_outlook(series, NOW)

    def test_equal_duplicates(self):
        series = steps(0.0, 0.5, 0.0, 0.0)
        assert rain_outlook(series + series, NOW) == rain_outlook(series, NOW)

    @pytest.mark.parametrize("other", [0.0, None])
    def test_contradicting_duplicates_count_as_missing(self, other):
        series = steps(0.0, 0.5, 0.0, 0.0)
        contradicted = [*series, RainStep(series[1].timestamp, other)]
        assert rain_outlook(contradicted, NOW) == RainOutlook(None, None, None, None)

    def test_contradiction_is_not_healed_by_a_third_value(self):
        series = steps(0.0, 0.5, 0.0, 0.0)
        extra = [RainStep(series[1].timestamp, v) for v in (0.0, 0.5)]
        assert rain_outlook(series + extra, NOW).expected is None

    def test_off_grid_timestamps_are_ignored(self):
        """Auch als letzter Zeitstempel verlängert er das Raster nicht."""
        series = steps(0.0, 0.0, 0.0, 0.0)
        extra = [RainStep(at(14, 20), 9.0), RainStep(at(15, 7), 9.0)]
        assert rain_outlook(series + extra, NOW) == RainOutlook(None, None, 0.0, False)
        assert rain_outlook(extra, NOW) == RainOutlook(None, None, None, None)

    def test_single_timestamp_in_the_far_future(self):
        """Er kostet weder Zeit noch Speicher und ändert nichts."""
        series = [*steps(0.0, 0.5, 0.0, 0.0), RainStep(at(14, 0).replace(year=2031), 9.0)]
        tracemalloc.start()
        try:
            result = rain_outlook(series, NOW)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert result == rain_outlook(series[:-1], NOW)
        assert peak < 100_000

    def test_other_time_zone(self):
        """Raster in UTC, auch wenn `jetzt` und die Schritte eine andere Zone haben."""
        zone = timezone(timedelta(hours=5, minutes=30))
        series = [RainStep(s.timestamp.astimezone(zone), s.rr) for s in steps(0.0, 0.5, 0.0, 0.0)]
        result = rain_outlook(series, NOW.astimezone(zone))
        assert result == RainOutlook(at(14, 15), at(14, 30), 0.5, True)
        assert result.start.utcoffset() == timedelta(0)


@pytest.mark.parametrize(("moment", "floor"), [
    (at(14, 15), at(14, 15)), (NOW, at(14, 0)), (T0 - timedelta(microseconds=1), at(14, 0)),
])
def test_floor_to_step(moment, floor):
    assert floor_to_step(moment) == floor
