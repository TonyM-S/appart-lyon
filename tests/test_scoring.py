from datetime import UTC, datetime
from pathlib import Path

import pytest

from appart_lyon.config import AppConfig, load_config
from appart_lyon.models import (
    Commute,
    Extra,
    ListingDetails,
    ParkingStatus,
    RawListing,
    Site,
)
from appart_lyon.scoring import (
    ALERT_PARKING_EVIDENCE,
    RejectReason,
    Score,
    ScoreComponent,
    reject_reasons,
    score_listing,
    should_notify,
    with_alert_parking,
)

CONFIG: AppConfig = load_config(
    Path(__file__).resolve().parents[1] / "config.example.yaml"
)


def _raw(**overrides: object) -> RawListing:
    fields: dict[str, object] = {
        "site": "leboncoin",
        "url": "https://www.leboncoin.fr/ad/locations/123",
        "title": "Studio meublé",
        "rent_cc": 650,
        "surface_m2": 45,
        "city": "Bron",
        "received_at": datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    }
    fields.update(overrides)
    return RawListing.model_validate(fields)


def _details(**overrides: object) -> ListingDetails:
    fields: dict[str, object] = {
        "parking": ParkingStatus.YES,
        "furnished": True,
        "dpe": "C",
        "floor": 1,
        "extras": frozenset({Extra.BALCONY, Extra.QUIET, Extra.BRIGHT}),
    }
    fields.update(overrides)
    return ListingDetails.model_validate(fields)


def _commute(**overrides: float | None) -> Commute:
    fields: dict[str, float | None] = {
        "car_to_work_peak_min": 15,
        "transit_to_centre_min": 20,
        "transit_to_work_min": 35,
    }
    fields.update(overrides)
    return Commute.model_validate(fields)


def _reasons(raw: RawListing, details: ListingDetails) -> list[RejectReason]:
    return reject_reasons(raw, details, CONFIG.criteria)


# --- Hard filters ---------------------------------------------------------


def test_good_listing_passes_every_filter() -> None:
    assert _reasons(_raw(), _details()) == []


@pytest.mark.parametrize(
    ("raw", "details", "reason"),
    [
        (_raw(rent_cc=801), _details(), RejectReason.RENT_TOO_HIGH),
        (_raw(), _details(rent_cc=850), RejectReason.RENT_TOO_HIGH),
        (_raw(surface_m2=29.5), _details(), RejectReason.SURFACE_TOO_SMALL),
        (_raw(), _details(surface_m2=25), RejectReason.SURFACE_TOO_SMALL),
        (_raw(), _details(furnished=False), RejectReason.NOT_FURNISHED),
        (_raw(), _details(parking=ParkingStatus.NO), RejectReason.NO_PARKING),
        (_raw(), _details(parking=ParkingStatus.UNKNOWN), RejectReason.PARKING_UNKNOWN),
        (_raw(), _details(dpe="G"), RejectReason.DPE_G),
    ],
)
def test_each_hard_filter(
    raw: RawListing, details: ListingDetails, reason: RejectReason
) -> None:
    assert _reasons(raw, details) == [reason]


def test_limits_are_inclusive() -> None:
    assert _reasons(_raw(rent_cc=800, surface_m2=30), _details()) == []


def test_text_rent_overrides_email_rent() -> None:
    assert _reasons(_raw(rent_cc=780), _details(rent_cc=810)) == [
        RejectReason.RENT_TOO_HIGH
    ]


def test_unknown_rent_surface_and_furnished_do_not_reject() -> None:
    raw = _raw(rent_cc=None, surface_m2=None)

    assert _reasons(raw, _details(furnished=None)) == []


@pytest.mark.parametrize(
    "title",
    [
        "Chambre en colocation appartement meublé",
        "Colocation - Appartement 6 pièces",
        "Chambre meublée chez l'habitant",
        "Appartement en coloc 4 pièces",
    ],
)
def test_room_in_a_shared_home_is_rejected(title: str) -> None:
    # The surface and rent of a room in a shared flat say nothing about a home
    # of one's own: these listings scored highest before this filter.
    assert _reasons(_raw(title=title), _details()) == [RejectReason.SHARED_HOME]


@pytest.mark.parametrize(
    "title", ["Appartement 2 pièces 1 chambre meublé", "Studio meublé"]
)
def test_flat_with_a_bedroom_is_not_shared(title: str) -> None:
    assert _reasons(_raw(title=title), _details()) == []


def test_several_reasons_are_all_reported() -> None:
    reasons = _reasons(_raw(rent_cc=900), _details(parking=ParkingStatus.NO))

    assert reasons == [RejectReason.RENT_TOO_HIGH, RejectReason.NO_PARKING]


# --- Score ----------------------------------------------------------------


def _score(raw: RawListing, details: ListingDetails, commute: Commute | None) -> Score:
    return score_listing(raw, details, commute, CONFIG)


def test_ideal_listing_scores_100() -> None:
    # Balcony, quiet, bright and floor 1 (no lift needed) = 4 of 4 extras.
    score = _score(_raw(), _details(), _commute())

    assert score.total == 100
    assert score.missing == ()


@pytest.mark.parametrize(
    ("rent", "points"),
    # Full points at the ideal rent, zero at `rent_zero_cc` (900): the 800 limit
    # still earns some points, so a listing at the limit is not sunk by rent alone.
    [(600, 25.0), (650, 25.0), (775, 12.5), (800, 10.0)],
)
def test_rent_points(rent: int, points: float) -> None:
    score = _score(_raw(rent_cc=rent), _details(), _commute())

    assert score.components[ScoreComponent.RENT] == pytest.approx(points)


@pytest.mark.parametrize(
    ("minutes", "points"),
    [(10, 35.0), (20, 35.0), (32.5, 17.5), (45, 0.0), (60, 0.0)],
)
def test_car_peak_points(minutes: float, points: float) -> None:
    score = _score(_raw(), _details(), _commute(car_to_work_peak_min=minutes))

    assert score.components[ScoreComponent.CAR_TO_WORK_PEAK] == pytest.approx(points)


@pytest.mark.parametrize(
    ("surface", "points"),
    [(25, 0.0), (30, 2.5), (35, 5.0), (45, 10.0), (60, 10.0)],
)
def test_surface_points(surface: float, points: float) -> None:
    score = _score(_raw(surface_m2=surface), _details(), _commute())

    assert score.components[ScoreComponent.SURFACE] == pytest.approx(points)


@pytest.mark.parametrize(
    ("dpe", "points"),
    [("A", 5.0), ("C", 5.0), ("D", 3.0), ("E", 1.0), ("F", 0.0)],
)
def test_dpe_points(dpe: str, points: float) -> None:
    score = _score(_raw(), _details(dpe=dpe), _commute())

    assert score.components[ScoreComponent.DPE] == pytest.approx(points)


@pytest.mark.parametrize(
    ("details", "points"),
    [
        pytest.param(_details(), 5.0, id="all four"),
        pytest.param(_details(extras=frozenset()), 1.25, id="only easy access"),
        pytest.param(
            _details(extras=frozenset(), floor=4, lift=False), 0.0, id="4th no lift"
        ),
        pytest.param(
            _details(extras=frozenset(), floor=4, lift=True), 1.25, id="4th with lift"
        ),
        pytest.param(
            _details(extras=frozenset({Extra.BALCONY, Extra.TERRACE}), floor=None),
            1.25,
            id="balcony and terrace count once, unknown floor",
        ),
    ],
)
def test_extras_points(details: ListingDetails, points: float) -> None:
    score = _score(_raw(), details, _commute())

    assert score.components[ScoreComponent.EXTRAS] == pytest.approx(points)


def test_missing_data_gives_half_points_and_is_reported() -> None:
    score = _score(_raw(rent_cc=None, surface_m2=None), _details(dpe=None), None)

    assert score.components[ScoreComponent.RENT] == pytest.approx(12.5)
    assert score.components[ScoreComponent.CAR_TO_WORK_PEAK] == pytest.approx(17.5)
    assert score.components[ScoreComponent.TRANSIT_TO_CENTRE] == pytest.approx(7.5)
    assert score.components[ScoreComponent.TRANSIT_TO_WORK] == pytest.approx(2.5)
    assert score.components[ScoreComponent.SURFACE] == pytest.approx(5.0)
    assert score.components[ScoreComponent.DPE] == pytest.approx(2.5)
    assert set(score.missing) == {
        ScoreComponent.RENT,
        ScoreComponent.CAR_TO_WORK_PEAK,
        ScoreComponent.TRANSIT_TO_CENTRE,
        ScoreComponent.TRANSIT_TO_WORK,
        ScoreComponent.SURFACE,
        ScoreComponent.DPE,
    }


def test_total_is_rounded_sum_of_components() -> None:
    score = _score(_raw(rent_cc=700), _details(dpe="D"), _commute())

    assert score.total == round(sum(score.components.values()))


def test_studio_at_the_rent_limit_half_an_hour_from_work_is_sent() -> None:
    # Real listing (Lyon 7e, 2026-11-30): it scored 29 with the first settings.
    raw = _raw(rent_cc=798, surface_m2=33.5)
    details = _details(dpe=None, floor=None, extras=frozenset())
    commute = _commute(
        car_to_work_peak_min=33.9, transit_to_centre_min=24, transit_to_work_min=70
    )

    assert should_notify(_score(raw, details, commute).total, CONFIG.scoring)


def test_far_from_both_work_and_centre_is_not_sent() -> None:
    raw = _raw(rent_cc=780, surface_m2=31)
    details = _details(dpe=None, floor=None, extras=frozenset())
    commute = _commute(
        car_to_work_peak_min=40, transit_to_centre_min=40, transit_to_work_min=80
    )

    assert not should_notify(_score(raw, details, commute).total, CONFIG.scoring)


def test_rent_reaches_zero_at_the_hard_limit_when_not_set(tmp_path: Path) -> None:
    text = (Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(
        "utf-8"
    )
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            line for line in text.splitlines() if not line.startswith("  rent_zero_cc:")
        ),
        "utf-8",
    )
    config = load_config(path)

    score = score_listing(_raw(rent_cc=800), _details(), _commute(), config)

    assert score.components[ScoreComponent.RENT] == pytest.approx(0.0)


@pytest.mark.parametrize(("total", "expected"), [(44, False), (45, True), (46, True)])
def test_notify_threshold(total: int, expected: bool) -> None:
    assert should_notify(total, CONFIG.scoring) is expected


# --- Parking trusted from the alert's search filter ------------------------


def test_example_config_trusts_the_seloger_and_leboncoin_alert_filter() -> None:
    assert CONFIG.criteria.parking_from_alert_filter == frozenset(
        {Site.SELOGER, Site.LEBONCOIN}
    )


def test_unknown_parking_on_a_trusted_site_becomes_yes_with_evidence() -> None:
    details = with_alert_parking(ListingDetails(), Site.SELOGER, CONFIG.criteria)

    assert details.parking is ParkingStatus.YES
    assert details.parking_evidence == ALERT_PARKING_EVIDENCE
    assert reject_reasons(_raw(site="seloger"), details, CONFIG.criteria) == []


def test_parking_explicitly_absent_is_never_overridden() -> None:
    details = ListingDetails(parking=ParkingStatus.NO, parking_evidence="sans parking")

    assert with_alert_parking(details, Site.SELOGER, CONFIG.criteria) == details


def test_parking_found_in_the_text_keeps_its_own_evidence() -> None:
    details = ListingDetails(parking=ParkingStatus.YES, parking_evidence="box fermé")

    assert with_alert_parking(details, Site.LEBONCOIN, CONFIG.criteria) == details


def test_untrusted_site_keeps_unknown_parking() -> None:
    details = with_alert_parking(ListingDetails(), Site.PAP, CONFIG.criteria)

    assert details.parking is ParkingStatus.UNKNOWN


def test_config_without_the_setting_trusts_no_site(tmp_path: Path) -> None:
    text = (Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(
        "utf-8"
    )
    trimmed = "\n".join(
        line for line in text.splitlines() if "parking_from_alert_filter" not in line
    )
    path = tmp_path / "config.yaml"
    path.write_text(trimmed, "utf-8")

    assert load_config(path).criteria.parking_from_alert_filter == frozenset()
