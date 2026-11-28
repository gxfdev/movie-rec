from common.text import parse_duration, parse_year, safe_float, safe_int, to_list


def test_to_list_variants():
    assert to_list("剧情|犯罪") == ["剧情", "犯罪"]
    assert to_list("['剧情', '犯罪']") == ["剧情", "犯罪"]
    assert to_list(["剧情", "犯罪"]) == ["剧情", "犯罪"]
    assert to_list("") == []
    assert to_list(None) == []


def test_numbers():
    assert safe_int("1,234") == 1234
    assert safe_int("abc", 7) == 7
    assert safe_float("9.6") == 9.6
    assert safe_float("", 1.0) == 1.0


def test_duration_and_year():
    assert parse_duration("142分钟") == 142
    assert parse_duration("2小时3分钟") == 123
    assert parse_year("1994") == 1994
    assert parse_year("无", fallback=2020) == 2020
