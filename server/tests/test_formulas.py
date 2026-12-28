import pytest

from almanac.formulas import dewpoint_f, feels_like_f


def test_dewpoint_matches_the_published_value() -> None:
    # Published Magnus check value: 25 C at 60 % -> 16.7 C (62.1 F).
    assert dewpoint_f(77.0, 60) == pytest.approx(62.1, abs=0.2)
    assert dewpoint_f(50.0, 0) is None


def test_feels_like_picks_the_weather_service_branch() -> None:
    # Wind chill at or below 50 F with wind above 3 mph: NWS chart, 0 F at 15 mph -> -19 F.
    assert feels_like_f(0.0, 50, 15.0) == pytest.approx(-19, abs=0.5)
    # Cold but calm (3 mph is not above 3): the air temperature.
    assert feels_like_f(40.0, 50, 3.0) == 40.0
    # Cold with the wind missing: blank, not guessed.
    assert feels_like_f(40.0, 50, None) is None
    # Heat index at or above 80 F: NWS table, 90 F at 60 % -> 100 F.
    assert feels_like_f(90.0, 60, 10.0) == pytest.approx(100, abs=0.6)
    # Between the two: the air temperature, whatever the wind.
    assert feels_like_f(65.0, 90, 20.0) == 65.0
